"""Keep MCP responses concise while retaining the bridge's full snapshots and journal."""
import json
from pathlib import Path


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def without(value, *keys):
    return {key: item for key, item in value.items() if key not in keys and item is not None}


def creature(value):
    return dict(without(value, "powers"), powers=[without(power, "id") for power in value.get("powers", [])])


def compact(result, detail):
    result = {key: value for key, value in result.items() if key != "_state_id"}
    if detail == "full":
        return result
    if detail == "history" or result["task_status"] in {"waiting", "offline"}:
        fields = ("task_status", "scene", "action_status", "request_id", "reason", "next", "stop_reason",
                  "batch", "automatic", "primary_request_id", "history")
        return dict({key: result[key] for key in fields if key in result}, choices=[])
    view = without(result.get("view", {}), "scene", "attempt_id", "proceed_id")
    context = result.get("context")
    if context:
        context = without(context, "run_id", "coord")
        result["context"] = context
        for key in ("hp", "gold", "floor", "deck"):
            if key in context:
                view.pop(key, None)
    result["view"] = view
    result["choices"] = [without(option, "enabled") for option in result["choices"]]
    if "event_options" in view:
        view["event_options"] = [without(option, "enabled") for option in view["event_options"] if not option.get("enabled")]
        if not view["event_options"]:
            del view["event_options"]
    if "replay" in result:
        result["replay"] = without(result["replay"], "attempt_id", "finished_cards", "last_finished_instance")
    if result["scene"] != "combat_hand":
        return result
    for key in ("side", "phase", "seed", "can_end_turn"):
        view.pop(key, None)
    if context:
        if "deck" in context:
            context["deck"] = [without(card, "instance") for card in context["deck"]]
        if "relics" in view:
            context.pop("relics", None)
        if "player" in view:
            context.pop("hp", None)
    if "player" in view:
        view["player"] = creature(view["player"])
    view["allies"] = [creature(ally) for ally in view.get("allies", [])]
    view["enemies"] = [dict(creature=creature(enemy["creature"]), intents=[without(intent)
                       for intent in enemy.get("intents") or []]) for enemy in view["enemies"]]
    view["hand"] = [without(card, "instance", "target_ids", "target_type") for card in view["hand"]]
    for option in result["choices"]:
        if option["action"] == "play_card":
            option.pop("instance", None)
    if view.get("relics") and len(encode(result).encode("utf-8")) > 8000:
        view["relics"] = [without(relic, "description") for relic in view.get("relics", [])]
        view["relic_descriptions_available"] = True
    return result


def journal_path(folder, snapshot, attempt):
    file = (snapshot.get("replay") or {}).get("file")
    if not file:
        return
    current = Path(file).resolve()
    path = (current.parent / (attempt + ".jsonl")).resolve()
    if path.parent != current.parent or not path.is_relative_to((folder / "history").resolve()) or not path.is_file():
        return
    return path


def journal(folder, snapshot, attempt):
    path = journal_path(folder, snapshot, attempt)
    if path is None:
        return
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def combat_event_offset(folder, snapshot):
    path = journal_path(folder, snapshot, snapshot["state"]["attempt_id"])
    if path is not None:
        try:
            return path.stat().st_size
        except OSError:
            return None


def combat_interruptions(folder, snapshot, offset):
    if offset is None:
        return None
    path = journal_path(folder, snapshot, snapshot["state"]["attempt_id"])
    if path is None:
        return None
    kinds = {"CardDrawnEntry": "cards_drawn", "CardExhaustedEntry": "cards_exhausted", "CardGeneratedEntry": "cards_generated"}
    found = set()
    try:
        with path.open("rb") as stream:
            if stream.seek(0, 2) < offset:
                return None
            stream.seek(offset)
            for line in stream:
                record = json.loads(line)
                if record["kind"] == "combat_event":
                    reason = kinds.get(record["data"]["type"])
                    if reason:
                        found.add(reason)
    except (OSError, ValueError, KeyError):
        return None
    return sorted(found)


def journal_event(record):
    kind, data = record["kind"], record["data"]
    if kind == "command":
        command = data["command"]
        data = {key: command[key] for key in ("action", "card_id", "slot", "target_id") if command.get(key) is not None}
        if record["data"].get("error"):
            data["error"] = record["data"]["error"]
    elif kind == "snapshot":
        state = data["state"]
        if state["scene"] == "combat_hand":
            data = {"turn": state["turn"], "hp": state["player"]["hp"]}
        elif state["scene"] == "event_choice":
            data = {"event": state.get("title"), "options": [option.get("title") for option in state.get("options", [])]}
        else:
            return None
    elif kind == "room_start":
        data = {"initial_hp": data.get("initial_hp")}
    return {"time": record.get("time"), "kind": kind, "data": data}


def history_page(folder, snapshot, attempts, attempt_index, offset):
    page = {"attempt": attempt_index, "offset": offset, "events": []}
    current = (snapshot.get("replay") or {}).get("attempt_id")
    if not current or not attempts or attempts[-1] != current or attempt_index >= len(attempts):
        return page
    size = 0
    index = 0
    for record in journal(folder, snapshot, attempts[-1 - attempt_index]):
        event = journal_event(record)
        if event is None:
            continue
        index += 1
        if index <= offset:
            continue
        length = len(encode(event).encode("utf-8")) + 1
        if page["events"] and size + length > 5200:
            page["next_offset"] = index - 1
            break
        page["events"].append(event)
        size += length
    return page


def restart_summary(folder, snapshot, attempt):
    initial_hp = None
    hp_by_turn = {}
    decisions = []
    for record in journal(folder, snapshot, attempt):
        kind, data = record["kind"], record["data"]
        if kind == "room_start":
            initial_hp = data.get("initial_hp")
        elif kind == "snapshot" and data["state"]["scene"] == "combat_hand":
            state = data["state"]
            hp_by_turn[state["turn"]] = state["player"]["hp"]
        elif kind == "command" and not data.get("error"):
            command = data["command"]
            decisions.append(command.get("card_id") or command["action"])
    return {"initial_hp": initial_hp, "last_observed_hp_by_turn": dict(list(hp_by_turn.items())[-12:]),
            "opening_actions": decisions[:8]}
