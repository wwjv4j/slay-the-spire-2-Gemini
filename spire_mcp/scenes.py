"""Translate one immutable game snapshot into choices; reconcile a submitted choice."""
from collections import Counter


def choices(snapshot, task):
    state = snapshot["state"]
    scene = state["scene"]
    options = []
    target_counts = Counter()
    names = {}
    if scene == "combat_hand":
        creatures = [e["creature"] for e in state["enemies"]] + state.get("allies", []) + [state.get("player") or {}]
        names = {c["id"]: c["name"] for c in creatures if c.get("id") is not None and c.get("name")}
        target_counts = Counter(names.values())
    for item in state.get("options", []):
        if not item.get("enabled", scene == "map"):
            continue
        action = item["action"]
        if action == "choose_map_node":
            coord = item["coord"]
            name = f"{item.get('type', '地图节点')} · ({coord['col']}, {coord['row']})"
            item = dict(item, name=name)
        elif action == "advance_dialogue":
            item = dict(item, name="继续对话")
        elif action == "use_potion" and item.get("target_id") is not None:
            target_name = names.get(item["target_id"], item.get("target") or f"目标 #{item['target_id']}")
            if target_counts[target_name] > 1:
                target_name += f" #{item['target_id']}"
            item = dict(item, name=f"{item.get('name', '药水')} → {target_name}")
        elif action in {"claim_reward", "choose_event_option"} and not item.get("name"):
            label = item.get("title") or item.get("description") or item.get("type") or item.get("key")
            if label:
                item = dict(item, name=label)
        options.append((item, {"action": action, "option_id": item["option_id"]}))
    if scene == "combat_hand":
        card_counts = Counter(card["name"] for card in state["hand"])
        for card in state["hand"]:
            if not card["playable"]:
                continue
            label = card["name"]
            if card_counts[label] > 1:
                label += f"（手牌 {card['slot'] + 1}）"
            if card.get("costs_x"):
                label += " · X 费"
            elif card.get("energy_cost") is not None:
                label += f" · {card['energy_cost']} 费"
            if card.get("stars_x"):
                label += " · X 星"
            elif (card.get("star_cost") or 0) > 0:
                label += f" · {card['star_cost']} 星"
            for target in card["target_ids"] or [None]:
                command = {"action": "play_card", "slot": card["slot"], "card_id": card["id"]}
                name = label
                if target is not None:
                    command["target_id"] = target
                    target_name = names.get(target, f"目标 #{target}")
                    if target_counts[target_name] > 1:
                        target_name += f" #{target}"
                    name += " → " + target_name
                options.append(({"name": name, "instance": card["instance"]}, command))
        if state["can_end_turn"]:
            options.append(({"name": "结束回合"}, {"action": "end_turn"}))
    if scene == "rewards" and state.get("can_proceed"):
        options.append(({"name": "放弃剩余奖励" if state["proceed_is_skip"] else "继续"},
                        {"action": "proceed", "option_id": state["proceed_id"]}))
    if not task.get("parent") and (snapshot.get("replay") or {}).get("can_restart"):
        remaining = 2 - task.get("room_uses", {}).get(str(room(snapshot)), 0)
        if remaining > 0:
            options.append(({"name": "重启本房间", "remaining": remaining}, {"action": "restart_room"}))
    return options


def room(snapshot):
    ctx = snapshot.get("context") or {}
    return tuple(ctx.get(k) for k in ("run_id", "act", "floor", "coord", "room"))


def settled(pending, now):
    old = pending["before"]
    if old["session_id"] != now["session_id"] or old["state_id"] == now["state_id"]:
        return False
    before, after = old["state"], now["state"]
    src, dst = before["scene"], after["scene"]
    a = pending["command"]["action"]
    item = pending["item"]
    b, c = old.get("context") or {}, now.get("context") or {}
    if a == "restart_room":
        return (room(old) == room(now) and after.get("attempt_id") and
                after["attempt_id"] != before.get("attempt_id") and dst in {"combat_hand", "event_choice"})
    if b and c and b["run_id"] != c["run_id"]:
        return False
    if dst.endswith("waiting") or dst in {"outside_combat", "snapshot_error"}:
        return False
    if a == "choose_map_node":
        # Moving to another room can create a new attempt.
        return bool(b and c and b["run_id"] and b["run_id"] == c["run_id"]
                    and c["floor"] > b["floor"] and dst != "map" and c.get("position") == item["coord"])
    if before.get("attempt_id") and after.get("attempt_id") and before["attempt_id"] != after["attempt_id"]:
        return False
    changed_options = before.get("options") != after.get("options")
    same_room = room(old) == room(now)
    if a == "play_card":
        replay = now.get("replay") or {}
        finished = (replay.get("finished_cards", 0) > (old.get("replay") or {}).get("finished_cards", 0)
                    and replay.get("last_finished_instance") == item["instance"])
        return (dst in {"card_selection", "rewards", "victory", "defeat"} or
                (dst == "combat_hand" and (finished or item["instance"] not in [x["instance"] for x in after["hand"]])))
    if a == "end_turn":
        return dst in {"rewards", "victory", "defeat"} or (dst == "combat_hand" and after["turn"] > before["turn"])
    if a == "use_potion":
        return b.get("potions") != c.get("potions") and (same_room or dst in {"victory", "defeat"})
    if a == "open_shop":
        return dst == "shop_inventory"
    if a == "close_shop":
        return dst == "shop"
    if a == "open_chest":
        return dst == "rewards" or (dst == "treasure" and changed_options and
                                     not any(o["action"] == a and o["enabled"] for o in after["options"]))
    if a == "take_chest_relic":
        return same_room and b["relics"] != c["relics"]
    if a in {"select_card", "confirm_selection"}:
        return dst != src or (same_room and (before.get("selected") != after.get("selected") or changed_options))
    if a in {"choose_upgrade", "choose_removal"}:
        confirm = "confirm_upgrade" if a == "choose_upgrade" else "confirm_removal"
        return dst == src and any(x["action"] == confirm and x["enabled"] for x in after["options"])
    if a in {"confirm_removal", "confirm_upgrade"}:
        instance = pending.get("selected_instance")
        old_cards = {x["instance"]: x["level"] for x in b.get("deck", [])}
        new_cards = {x["instance"]: x["level"] for x in c.get("deck", [])}
        changed = ((instance not in new_cards or len(new_cards) > len(old_cards))
                   if a == "confirm_removal" else new_cards.get(instance, -1) > old_cards[instance])
        return dst != src and same_room and instance in old_cards and changed
    if a == "choose_rest_option":
        return dst in {"rest_upgrade", "card_selection", "rewards"} or (same_room and changed_options and
                   not any(x["action"] == a and x["enabled"] for x in after.get("options", [])))
    if a in {"buy", "claim_reward"}:
        kind = item["type"]
        if kind == "removal":
            return dst == "shop_removal"
        if kind == "CardReward":
            return dst == "card_reward" and any(o["action"] == "choose_card" and o.get("enabled") for o in after.get("options", []))
        if kind == "CardUpgradeReward" and dst == "rest_upgrade":
            return True
        if a == "claim_reward" and item.get("unknown"):
            gone = not any(o.get("option_id") == item.get("option_id") and o.get("enabled")
                           for o in after.get("options", []))
            return dst != src or (same_room and gone)
        field = {"GoldReward": "gold", "PotionReward": "potions", "RelicReward": "relics",
                 "SpecialCardReward": "deck", "CardRemovalReward": "deck", "CardUpgradeReward": "deck",
                 "card": "deck", "potion": "potions", "relic": "relics"}.get(kind)
        if not same_room or not field or b[field] == c[field]:
            return False
        product = item.get("item_id")
        if product and field in {"deck", "relics", "potions"}:
            def count(ctx):
                return sum((x["id"] if isinstance(x, dict) else x) == product for x in ctx[field])
            if count(c) <= count(b):
                return False
        if a == "claim_reward" and any(o.get("option_id") == item.get("option_id") and o.get("enabled")
                                       for o in after.get("options", [])):
            return False
        return a != "buy" or not item.get("price") or c["gold"] < b["gold"]
    if a == "choose_card":
        return dst != src and c.get("deck") is not None and Counter(x["id"] for x in c["deck"])[item["card_id"]] > Counter(x["id"] for x in b["deck"])[item["card_id"]]
    if a == "choose_alternative":
        return dst != src or (dst == src and changed_options)
    if a == "proceed":
        return dst != src or room(old) != room(now)
    if a in {"advance_dialogue", "choose_event_option"}:
        return (dst != src or changed_options or before.get("dialogue_text") != after.get("dialogue_text")
                or before.get("description") != after.get("description"))
    if a in {"singleplayer", "standard_run", "embark", "continue_run"}:
        return (dst == {"singleplayer": "singleplayer_menu", "standard_run": "character_select"}.get(a)
                or (a in {"embark", "continue_run"} and bool(c.get("run_id"))))
    if a == "select_character":
        return before.get("selected") != after.get("selected")
    if a == "change_ascension":
        return before.get("ascension") != after.get("ascension")
    return False
