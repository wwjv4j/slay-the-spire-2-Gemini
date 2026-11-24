"""Run a bounded MCP action against the controller's existing single-action ledger."""
import time

from combat_plan import bind_plays, change_reason
from scenes import room


WAIT_SECONDS = 20
POLL_SECONDS = .25
PENDING_POLL_SECONDS = .1
REWARD_SCENES = {"rewards", "treasure"}


def wait_for_result(controller, result, deadline, history=None):
    settlement = None
    while result["task_status"] in {"waiting", "offline"}:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if "action_status" in result:
            settlement = result if result["action_status"] == "settled" and result.get("scene") in REWARD_SCENES else None
        interval = PENDING_POLL_SECONDS if result.get("action_status") == "pending" else POLL_SECONDS
        time.sleep(min(interval, remaining))
        result = controller.view(history=history)
    # A reward animation can finish the action before the next buttons are enabled.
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


def reward_action(result):
    view = result["view"]
    options = result["choices"]
    scene = result["scene"]
    if scene == "rewards":
        gold = next((option for option in options if option["action"] == "claim_reward" and option.get("type") == "GoldReward"), None)
        if gold:
            return gold
        if view.get("unknown_rewards"):
            return None
        if (result.get("context") or {}).get("room") in {"CombatRoom", "TreasureRoom"}:
            relics = [o for o in options if o["action"] == "claim_reward" and o.get("type") == "RelicReward"]
            if len(relics) == 1:
                return relics[0]
        if view.get("unclaimed_rewards") or view.get("proceed_is_skip"):
            return None
    elif scene not in {"rest_site", "treasure", "shop"}:
        return None
    options = [option for option in options if option["action"] != "restart_room"]
    if scene == "treasure":
        chest_options = [option for option in options if option["action"] != "proceed"]
        if chest_options:
            candidate = chest_options[0]
            return candidate if len(chest_options) == 1 and candidate["action"] in {"open_chest", "take_chest_relic"} else None
    if len(options) == 1 and options[0]["action"] == "proceed" and options[0].get("name") == "继续":
        return options[0]
    return None


def play_option(result, instance, target):
    return next((o for o in result["choices"] if o["action"] == "play_card" and
                 o["instance"] == instance and o.get("target_id") == target), None)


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
    for index, (instance, target, expected) in enumerate(steps):
        if at_boundary(result, args):
            result, reason = stop(result), "requested_boundary"
            break
        if time.monotonic() >= deadline:
            reason = "wait_limit"
            break
        option = play_option(result, instance, target)
        if not option:
            reason = "choice_unavailable"
            break
        before = result
        played = next(card for card in before["view"]["hand"] if card["instance"] == instance)
        result = submit(controller, option["id"], deadline, track_combat=True)
        if result.get("action_status") != "settled":
            reason = result.get("action_status") or result["task_status"]
            break
        count += 1
        more_cards = index + 1 < len(steps)
        actual = change_reason(before, result, played, expected, initial_slots, more_cards or end_turn,
                               finish_turn=end_turn and not more_cards)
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
    else:
        result = submit(controller, args["choice_ids"][0], deadline, args.get("plan"))
    return finish_rewards(controller, result, args, deadline)


def finish_rewards(controller, result, args, deadline, *, from_reclaim=False):
    automatic = []
    batch = result.get("batch")
    primary_request = result.get("request_id")
    auto_rewards = args.get("auto_rewards")
    while True:
        if at_boundary(result, args):
            result = stop(result)
        settled = result.get("action_status") == "settled"
        ready_at_reclaim = from_reclaim and not automatic and result.get("action_status") is None
        if (auto_rewards is False or result["task_status"] != "running" or not (settled or ready_at_reclaim) or
                time.monotonic() >= deadline or (result["scene"] not in REWARD_SCENES and auto_rewards is not True)):
            break
        option = reward_action(result)
        if not option:
            break
        result = submit(controller, option["id"], deadline)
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
