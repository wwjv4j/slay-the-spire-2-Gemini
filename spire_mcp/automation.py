"""Run a bounded MCP action against the controller's existing single-action ledger."""
import time

from combat_plan import bind_plays, change_reason
from scenes import room


WAIT_SECONDS = 20
POLL_SECONDS = .25
PENDING_POLL_SECONDS = .1


def wait_for_result(controller, result, deadline, history=None):
    settlement = None
    while result["task_status"] in {"waiting", "offline"}:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if "action_status" in result:
            settlement = result if result["action_status"] == "settled" else None
        interval = PENDING_POLL_SECONDS if result.get("action_status") == "pending" else POLL_SECONDS
        time.sleep(min(interval, remaining))
        result = controller.view(history=history)
    # A transition animation can finish the action before the next buttons are enabled.
    if (settlement and result["task_status"] == "running" and "action_status" not in result and
            result.get("scene") == settlement["scene"] and room(result) == room(settlement)):
        result.update({key: settlement[key] for key in ("action_status", "request_id", "evidence") if key in settlement})
    return result


def submit(controller, choice, deadline, plan=None, *, track_combat=False):
    return wait_for_result(controller, controller.view(choice, plan, track_combat=track_combat), deadline)


def at_boundary(result, args):
    if result["task_status"] != "running":
        return False
    floor = (result.get("context") or {}).get("floor")
    return (result["scene"] in args.get("stop_at", []) or
            args.get("stop_floor") is not None and floor is not None and floor >= args["stop_floor"])


def stop(result):
    return dict(result, task_status="stopped", stop_reason="requested_boundary", choices=[])


def reward_action(result, last_action=None, *, card_skipped=False):
    view = result["view"]
    scene = result["scene"]
    options = [o for o in result["choices"] if o["action"] != "restart_room"]
    sole = options[0] if len(options) == 1 else None
    if scene == "rewards":
        claimable = [o for o in options if o["action"] == "claim_reward"]
        unlinked = [o for o in claimable if not o.get("linked")]
        gold = next((o for o in unlinked if o.get("type") == "GoldReward"), None)
        if gold:
            return gold
        if view.get("unknown_rewards"):
            return None
        if (result.get("context") or {}).get("room") in {"CombatRoom", "TreasureRoom"}:
            relics = [o for o in unlinked if o.get("type") == "RelicReward"]
            if len(relics) == 1:
                return relics[0]
        potions = [o for o in unlinked if o.get("type") == "PotionReward"]
        if potions:
            slots = (result.get("context") or {}).get("potions")
            if isinstance(slots, list) and slots.count(None) >= len(potions):
                return potions[0]
        skipped = card_skipped or last_action == "choose_alternative"
        only_card = len(claimable) == 1 and claimable[0].get("type") == "CardReward" and not claimable[0].get("linked")
        if only_card and not skipped:
            return claimable[0]
        skip_card = only_card and skipped
        if (claimable and not skip_card) or (view.get("proceed_is_skip") and not view.get("full_potions_only") and not skip_card):
            return None
        return next((o for o in options if o["action"] == "proceed"), None)
    if scene == "treasure":
        chest = [o for o in options if o["action"] != "proceed"]
        if chest:
            return chest[0] if len(chest) == 1 and chest[0]["action"] in {"open_chest", "take_chest_relic"} else None
    if scene == "card_selection":
        min_sel = view.get("min")
        if type(min_sel) is int and min_sel == view.get("max") == len(view.get("selected") or ()):
            return next((o for o in options if o["action"] == "confirm_selection"), None)
        return None
    if scene in {"rest_upgrade", "shop_removal"}:
        return sole if sole and sole["action"] in {"confirm_upgrade", "confirm_removal"} else None
    if scene == "map":
        return sole if sole and sole["action"] == "choose_map_node" else None
    if scene == "event_choice":
        return sole if sole and (sole["action"] == "advance_dialogue" or
                                 sole["action"] == "choose_event_option" and sole.get("is_proceed")) else None
    if scene == "shop":
        want = "proceed" if last_action == "close_shop" else "open_shop"
        return next((o for o in options if o["action"] == want), None)
    if scene == "shop_inventory":
        return sole if last_action != "open_shop" and sole and sole["action"] == "close_shop" else None
    if scene in {"rest_site", "treasure"}:
        return sole if sole and sole["action"] == "proceed" and sole.get("name") == "继续" else None
    return None


def play_option(result, instance, target):
    return next((o for o in result["choices"] if o["action"] == "play_card" and
                 o["instance"] == instance and o.get("target_id") == target), None)


def potion_option(result, ref, target):
    if isinstance(ref, int):
        matches = [o for o in result["choices"] if o["action"] == "use_potion" and o.get("potion_slot") == ref]
        exact = [o for o in matches if o.get("target_id") == target]
        if len(exact) == 1:
            return exact[0]
        if target is None and len(matches) == 1 and matches[0].get("target_id") in (None, 0):
            return matches[0]
        return None
    _, potion_id, target_name = ref
    matches = [o for o in result["choices"] if o["action"] == "use_potion" and
               o.get("potion_id") == potion_id and o.get("target") == target_name]
    return matches[0] if len(matches) == 1 else None


def resolve_selection(controller, result, selected, deadline):
    for instance in selected:
        if result.get("scene") != "card_selection" or result.get("task_status") != "running":
            return result
        if time.monotonic() >= deadline:
            return result
        option = next((o for o in result["choices"] if o["action"] == "select_card" and o.get("instance") == instance), None)
        if not option:
            return result
        result = submit(controller, option["id"], deadline)
    if result.get("scene") == "card_selection" and result.get("task_status") == "running" and time.monotonic() < deadline:
        view = result.get("view") or {}
        if len(view.get("selected") or ()) >= (view.get("min") or 0):
            confirm = next((o for o in result["choices"] if o["action"] == "confirm_selection"), None)
            if confirm:
                result = submit(controller, confirm["id"], deadline)
    return result


def play_batch(controller, result, args, deadline):
    if result["scene"] != "combat_hand":
        return dict(result, batch={"settled": 0, "reason": "combat_required"})
    steps, reason = bind_plays(result, args)
    if reason:
        if reason in {"stale_plan", "choice_unavailable"}:
            result["action_status"] = "stale"
        return dict(result, batch={"settled": 0, "reason": reason})
    initial_slots = {card["slot"]: card["instance"] for card in result["view"]["hand"]}
    end_turn = args.get("end_turn", False)
    count = 0
    reason = "completed"
    for index, (kind, ref, target, expected, selected) in enumerate(steps):
        if at_boundary(result, args):
            result, reason = stop(result), "requested_boundary"
            break
        if time.monotonic() >= deadline:
            reason = "wait_limit"
            break
        option = play_option(result, ref, target) if kind == "play_card" else potion_option(result, ref, target)
        if not option:
            reason = "choice_unavailable"
            break
        before = result
        played = next(card for card in before["view"]["hand"] if card["instance"] == ref) if kind == "play_card" else None
        result = submit(controller, option["id"], deadline, track_combat=True)
        if selected:
            if result.get("scene") == "card_selection" and result.get("action_status") == "needs_choice":
                result = resolve_selection(controller, result, selected, deadline)
            elif result.get("action_status") == "settled":
                count += 1
                reason = "selection_not_opened"
                break
        if result.get("action_status") != "settled":
            reason = result.get("action_status") or result["task_status"]
            break
        count += 1
        more_cards = index + 1 < len(steps)
        actual = change_reason(before, result, played, expected, initial_slots, more_cards or end_turn,
                               finish_turn=end_turn and not more_cards, selected=selected)
        if actual:
            reason = actual
            break
    batch = {"settled": count, "reason": reason}
    if reason == "completed" and end_turn:
        option = next((o for o in result["choices"] if o["action"] == "end_turn"), None)
        if at_boundary(result, args):
            return dict(stop(result), batch=dict(batch, reason="requested_boundary"))
        if not option or time.monotonic() >= deadline:
            return dict(result, batch=dict(batch, reason="wait_limit" if option else "end_turn_unavailable"))
        result = submit(controller, option["id"], deadline)
        batch["end_turn"] = result.get("action_status") or result["task_status"]
        if batch["end_turn"] != "settled":
            batch["reason"] = batch["end_turn"]
    return dict(result, batch=batch)


def run_act(controller, args, deadline):
    is_batch = len(args.get("choice_ids", ())) > 1 or "combat_plan" in args or args.get("end_turn", False)
    guarded = is_batch or args.get("stop_at") or args.get("stop_floor") is not None
    if guarded:
        initial = controller.view()
        if at_boundary(initial, args):
            return stop(initial)
        if initial["task_status"] != "running":
            return wait_for_result(controller, initial, deadline)
    if is_batch:
        result = play_batch(controller, initial, args, deadline)
        if result["batch"]["reason"] != "completed" and result.get("scene") != "rewards":
            return stop(result) if at_boundary(result, args) else result
        last_action = None
    else:
        offer = controller.offers.get(args["choice_ids"][0])
        last_action = offer[2]["action"] if offer else None
        result = submit(controller, args["choice_ids"][0], deadline, args.get("plan"))
    return finish_rewards(controller, result, args, deadline, last_action=last_action)


def finish_rewards(controller, result, args, deadline, *, last_action=None):
    automatic = []
    batch = result.get("batch")
    primary_request = result.get("request_id")
    auto_rewards = args.get("auto_rewards")
    card_skipped = last_action == "choose_alternative"
    while True:
        if at_boundary(result, args):
            result = stop(result)
        settled = result.get("action_status") == "settled"
        settled_selection = (result.get("scene") == "card_selection" and
                             result.get("action_status") == "needs_choice" and "request_id" in result)
        if (auto_rewards is False or result["task_status"] != "running" or
                not (settled or settled_selection) or time.monotonic() >= deadline):
            break
        option = reward_action(result, last_action, card_skipped=card_skipped)
        if not option:
            break
        result = submit(controller, option["id"], deadline)
        last_action = option["action"]
        if result.get("scene") != "rewards":
            card_skipped = False
        entry = {"action": option["action"], "status": result.get("action_status", result["task_status"]),
                 "request_id": result.get("request_id")}
        if option["action"] == "claim_reward":
            entry["type"] = option["type"]
        automatic.append(entry)
    if automatic:
        result["automatic"] = automatic
        if primary_request:
            result["primary_request_id"] = primary_request
    if batch:
        result["batch"] = batch
    return result
