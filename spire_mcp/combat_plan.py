"""Resolve a plan against the observed hand and check each card's settled effects."""

from scenes import room


def object_schema(properties, required=()):
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return schema


NONNEGATIVE = {"type": "integer", "minimum": 0}
POWERS = {"type": "array", "items": object_schema({"name": {"type": "string"}, "amount": {"type": "integer"}}, ("name", "amount"))}
CREATURE = {"hp": NONNEGATIVE, "block": NONNEGATIVE, "powers": POWERS}
EXPECT = object_schema({
    "energy": NONNEGATIVE, "stars": NONNEGATIVE, "player": object_schema(CREATURE),
    "enemies": {"type": "array", "items": object_schema(dict(CREATURE, id=NONNEGATIVE, intent_damage=NONNEGATIVE), ("id",))},
    "costs": {"type": "array", "items": object_schema({"slot": NONNEGATIVE, "energy_cost": NONNEGATIVE,
                                                      "star_cost": NONNEGATIVE}, ("slot",))},
    "relics": {"type": "array", "items": object_schema({"id": {"type": "string"}, "counter": {"type": "integer"},
                                                       "stack_count": NONNEGATIVE, "used_up": {"type": "boolean"},
                                                       "melted": {"type": "boolean"}}, ("id",))},
})
PLAN_SCHEMA = object_schema({
    "combat_id": {"type": "string", "description": "当前局面返回的 combat_id"},
    "plays": {"type": "array", "minItems": 1, "items": object_schema({
        "slot": NONNEGATIVE,
        "potion_slot": NONNEGATIVE,
        "target_id": NONNEGATIVE,
        "select_slots": {"type": "array", "minItems": 1, "items": NONNEGATIVE,
                         "description": "打出后若弹出手牌选牌（消耗/弃牌/升级等），按原始手牌 slot 顺序选择这些牌并确认"},
        "expect_after": dict(EXPECT, description="该步结算后的可选检查，只填写后续动作依赖的绝对值。"),
    })},
}, ("combat_id", "plays"))


def valid_plan(plan):
    def matches(value, schema):
        kind = schema["type"]
        if kind == "integer":
            return type(value) is int and ("minimum" not in schema or value >= schema["minimum"])
        if kind == "string":
            return isinstance(value, str) and bool(value)
        if kind == "boolean":
            return type(value) is bool
        if kind == "array":
            return isinstance(value, list) and len(value) >= schema.get("minItems", 0) and all(matches(item, schema["items"]) for item in value)
        props = schema["properties"]
        return (isinstance(value, dict) and set(schema.get("required", [])) <= value.keys() <= props.keys() and
                all(matches(item, props[key]) for key, item in value.items()))

    if not matches(plan, PLAN_SCHEMA):
        return False
    prior_slots = set()
    used_potions = set()
    for play in plan["plays"]:
        has_card = "slot" in play
        has_potion = "potion_slot" in play
        if has_card == has_potion:
            return False
        selects = play.get("select_slots", ())
        if len(set(selects)) != len(selects) or prior_slots.intersection(selects):
            return False
        if has_potion:
            if play["potion_slot"] in used_potions:
                return False
            used_potions.add(play["potion_slot"])
        else:
            if play["slot"] in selects or play["slot"] in prior_slots:
                return False
            prior_slots.add(play["slot"])
        expected = play.get("expect_after", {})
        if any(not unique(expected.get(group, []), key) for group, key in (("enemies", "id"), ("costs", "slot"), ("relics", "id"))):
            return False
        if any(not unique(actor.get("powers", []), "name") for actor in [expected.get("player", {}), *expected.get("enemies", [])]):
            return False
    return True


def unique(items, key):
    return len({item[key] for item in items}) == len(items)


def bind_plays(result, args):
    hand = {card["slot"]: card["instance"] for card in result["view"]["hand"]}
    if "combat_plan" in args:
        plan = args["combat_plan"]
        if plan["combat_id"] != result.get("combat_id"):
            return None, "stale_plan"
        plays = plan["plays"]
        potions = (result.get("context") or {}).get("potions") or ()
        potion_slots = {o["potion_slot"] for o in result["choices"] if o["action"] == "use_potion" and "potion_slot" in o}
        steps = []
        for play in plays:
            if any(cost["slot"] not in hand for cost in play.get("expect_after", {}).get("costs", [])):
                return None, "slot_unavailable"
            if "potion_slot" in play:
                pslot = play["potion_slot"]
                has_slot = pslot in potion_slots or (0 <= pslot < len(potions) and potions[pslot] is not None)
                if not has_slot or any(slot not in hand for slot in play.get("select_slots", ())):
                    return None, "slot_unavailable"
                steps.append(("use_potion", pslot, play.get("target_id"), play.get("expect_after", {}),
                              tuple(hand[slot] for slot in play.get("select_slots", ()))))
            else:
                if play["slot"] not in hand or any(slot not in hand for slot in play.get("select_slots", ())):
                    return None, "slot_unavailable"
                steps.append(("play_card", hand[play["slot"]], play.get("target_id"), play.get("expect_after", {}),
                              tuple(hand[slot] for slot in play.get("select_slots", ()))))
        return steps, None

    ids = args["choice_ids"]
    offered = {option["id"]: option for option in result["choices"] if option["action"] in {"play_card", "use_potion"}}
    if any(key not in offered for key in ids):
        return None, "choice_unavailable"
    steps = []
    seen_cards = set()
    seen_potions = set()
    for key in ids:
        option = offered[key]
        if option["action"] == "play_card":
            inst = option["instance"]
            if inst in seen_cards:
                return None, "same_card_instance"
            seen_cards.add(inst)
            steps.append(("play_card", inst, option.get("target_id"), {}, ()))
        else:
            ref = option["potion_slot"] if "potion_slot" in option else ("legacy", option.get("potion_id"), option.get("target"))
            dedup = option["potion_slot"] if "potion_slot" in option else key
            if dedup in seen_potions:
                return None, "same_potion_slot"
            seen_potions.add(dedup)
            steps.append(("use_potion", ref, option.get("target_id"), {}, ()))
    return steps, None


def visible_damage(enemy):
    return sum(i["damage_per_hit"] * i["hits"] for i in enemy.get("intents") or []
               if i.get("damage_per_hit") is not None and i.get("hits") is not None)


def fields_match(actual, expected, keys):
    return all(actual.get(key) == expected[key] for key in keys if key in expected)


def creature_matches(actual, expected):
    powers = {power["name"]: power["amount"] for power in actual.get("powers", [])}
    return (fields_match(actual, expected, ("hp", "block")) and
            all(powers.get(power["name"], 0) == power["amount"] for power in expected.get("powers", [])))


def effects_match(new, expected, initial_slots):
    if not fields_match(new, expected, ("energy", "stars")):
        return False
    if not creature_matches(new.get("player", {}), expected.get("player", {})):
        return False
    enemies = {enemy["creature"]["id"]: enemy for enemy in new["enemies"]}
    for want in expected.get("enemies", []):
        enemy = enemies.get(want["id"])
        if not enemy or not creature_matches(enemy["creature"], want):
            return False
        if "intent_damage" in want and visible_damage(enemy) != want["intent_damage"]:
            return False
    cards = {card["instance"]: card for card in new["hand"]}
    for want in expected.get("costs", []):
        card = cards.get(initial_slots[want["slot"]])
        if not card or not fields_match(card, want, ("energy_cost", "star_cost")):
            return False
    relics = {relic["id"]: relic for relic in new.get("relics", [])}
    for want in expected.get("relics", []):
        relic = relics.get(want["id"])
        if not relic or not fields_match(relic, want, ("counter", "stack_count", "used_up", "melted")):
            return False
    return True


def change_reason(before, after, played, expected, initial_slots, more, *, finish_turn=False, selected=()):
    interruptions = after.get("combat_interruptions")
    if interruptions:
        return interruptions[0]
    if after.get("scene") != "combat_hand":
        return "combat_ended" if after.get("scene") in {"rewards", "victory", "defeat"} else "scene_changed"
    if after["task_status"] != "running":
        return after["task_status"]
    old, new = before["view"], after["view"]
    if any(old.get(key) != new.get(key) for key in ("attempt_id", "turn")):
        return "combat_changed"
    old_context, new_context = before.get("context") or {}, after.get("context") or {}
    if room(before) != room(after) or old_context.get("position") != new_context.get("position"):
        return "combat_changed"
    old_enemies = {e["creature"]["id"] for e in old["enemies"]}
    new_enemies = {e["creature"]["id"]: e["creature"].get("hp") for e in new["enemies"]}
    if new_enemies.keys() - old_enemies:
        return "enemy_added"
    enemy_died = bool(old_enemies - new_enemies.keys()) or 0 in new_enemies.values()
    has_playable = any(option["action"] == "play_card" for option in after["choices"])
    if enemy_died and not (finish_turn and any(hp is not None and hp > 0 for hp in new_enemies.values()) and
                           not has_playable):
        return "enemy_died"
    played_set = {played["instance"]} if played else set()
    remaining = {card["instance"] for card in old["hand"]} - played_set
    new_hand = {card["instance"] for card in new["hand"]}
    if new_hand - remaining or (not (remaining - new_hand) <= set(selected) and not (finish_turn and not has_playable)):
        return "hand_changed"
    if more and interruptions is None:
        return "journal_unavailable"
    if expected and not effects_match(new, expected, initial_slots):
        return "expectation_mismatch"
    return None
