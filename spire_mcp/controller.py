import base64
import json
import os
import time
import uuid
from pathlib import Path

from presentation import combat_event_offset, combat_interruptions, history_page, restart_summary
from scenes import choices, room, settled


def uid():
    return uuid.uuid4().hex


def read(path, default=None):
    for attempt in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return default
        except (PermissionError, ValueError):
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def combat_board(snap):
    state = snap["state"]
    if state.get("scene") != "combat_hand":
        return None
    return {k: state.get(k) for k in ("turn", "energy", "stars", "player", "allies", "enemies", "hand", "options")}


def relic_counters(snap):
    state = snap["state"]
    if state.get("scene") != "combat_hand":
        return None
    return [(r.get("id"), r.get("counter"), r.get("stack_count"), r.get("used_up"), r.get("melted"))
            for r in state.get("relics") or [] if isinstance(r, dict)]


def write(path, data, raw=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uid()}.tmp")
    try:
        with temp.open("w", encoding="utf-8") as stream:
            stream.write(data if raw else json.dumps(data, ensure_ascii=False))
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(8):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.02 * (attempt + 1))
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class Lock:
    """OS releases the byte-range lock when the process exits."""
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open("a+b")
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("已有控制器占用桥接目录")

    def close(self):
        self.file.close()


class Controller:
    def __init__(self, folder):
        self.folder = folder.resolve()
        self.control = self.folder / "control"
        self.file = self.control / "ledger.json"
        self.lock = None
        self.epoch = uid()
        self.offer_prefix = base64.urlsafe_b64encode(bytes.fromhex(self.epoch[:16])).decode("ascii").rstrip("=")
        self.offer_generation = 0
        self.offers = {}
        self.offer_stamp = None
        self.offer_board = None
        self.offer_relics = None
        self.combat_id = None
        self.view_cache = {}

    def acquire(self):
        if self.lock is None:
            self.lock = Lock(self.control / "service.lock")
            write(self.control / "owner", self.epoch, raw=True)
            write(self.control / "probe", self.epoch, raw=True)

    def live(self):
        beat = read(self.folder / "heartbeat.json") or {}
        snap = read(self.folder / "state.json") or {}
        if (snap.get("bridge_version") != 4 or not snap.get("session_id") or beat.get("probe") != self.epoch or beat.get("session_id") != snap["session_id"]
                or not 0 <= time.time() * 1000 - beat.get("time", 0) <= 3500):
            return None
        return snap

    def view(self, choice=None, plan=None, *, history=None, track_combat=False):
        self.acquire()
        guard = Lock(self.control / "update.lock")
        try:
            return self.step(choice, plan, history, track_combat)
        finally:
            guard.close()

    def step(self, choice, plan=None, history=None, track_combat=False):
        task = read(self.file)
        snap = self.live()
        if not snap:
            return {"task_status": "offline", "reason": "需要活动的 v4 单人桥接", "choices": []}
        state = snap["state"]
        scene = state["scene"]
        result = {"scene": scene, "view": {k: v for k, v in state.items() if k != "options"},
                  "context": snap.get("context"), "choices": [], "_state_id": snap["state_id"]}
        if scene == "rewards":
            rewards = [o for o in state.get("options", []) if o["action"] == "claim_reward"]
            result["view"]["unclaimed_rewards"] = sum(bool(o.get("enabled")) for o in rewards)
            if rewards and all(not o.get("enabled") and o.get("type") == "PotionReward" for o in rewards):
                result["view"]["full_potions_only"] = True
        if scene == "event_choice":
            result["view"]["event_options"] = [{k: v for k, v in o.items() if k != "option_id"} for o in state.get("options", [])]
        if scene == "combat_hand":
            intents = [i for e in state["enemies"] for i in (e.get("intents") or [])]
            damage = sum(i["damage_per_hit"] * i["hits"] for i in intents if i.get("damage_per_hit") is not None and i.get("hits") is not None)
            result["visible_attack_damage"] = damage
            player = state.get("player") or {}
            if "block" in player and "hp" in player and not state.get("allies"):
                result["risk_estimate"] = {"visible_damage_after_block": max(0, damage - player["block"]),
                                           "potentially_lethal": damage >= player["hp"] + player["block"],
                                           "basis": "仅用可见攻击意图和当前格挡，未模拟状态、遗物或后续行动"}
        original = json.dumps(task)
        run = (snap.get("context") or {}).get("run_id")
        if task and task.get("run") and run and task["run"] != run:
            write(self.control / "previous-run.json", task)
            task = {}
            self.offers.clear()
        # The player has left a completed run and returned to the menu or entered another run.
        if not task or (task.get("stop") in {"victory", "defeat"} and not task.get("pending")
                        and not task.get("parent") and scene not in {"victory", "defeat"}
                        and (scene == "main_menu" or (run and run != task.get("run")))):
            task = {}
        # Upgrade old goal-based ledgers without losing a pending request or a manual pause.
        if task.pop("goal", None) and task.get("stop") in {"first_shop", "combat_rewards", "rewards", "next_turn", "left_combat", "one_card"}:
            task.pop("stop")
        if "id" not in task:
            task["id"] = uid()
        def finish(status, **fields):
            if json.dumps(task) != original:
                write(self.file, task)
            return dict(result, task_status=status, **fields)
        paused = (self.control / "pause.json").exists()
        if task.get("session") and task["session"] != snap["session_id"]:
            task["reason"] = "session_changed"
        task.setdefault("session", snap["session_id"])
        if run and not task.get("run"):
            task["run"] = run
        p = task.get("pending")
        action_status = None
        restarted = False
        if p:
            cmd = p["command"]
            slot = read(self.folder / "action.json") or {}
            if slot.get("request_id") != cmd["request_id"] and slot.get("controller") and slot.get("controller") != cmd["controller"]:
                task["reason"] = "foreign_writer"
            response = read(self.control / (cmd["request_id"] + ".result.json")) or read(self.folder / "action_result.json") or {}
            matched = (response.get("request_id") == cmd["request_id"] and response.get("session_id") == cmd["session_id"]
                       and response.get("requested_state_id") == cmd["state_id"])
            if matched and response.get("status") == "queued":
                p["queued"] = True
            if (p.get("queued") and scene == "card_selection" and p["before"]["state"]["scene"] != scene
                    and not task.get("parent") and cmd["action"] != "restart_room"):
                task["parent"] = p
                task["pending"] = None
                return self.save_and_step(task, history)
            if matched and response.get("status") == "rejected" and response.get("reason") not in {"game_error", "already_submitted"}:
                action_status = "rejected"
                result["reason"] = response.get("reason")
                if cmd["action"] == "restart_room":
                    key = str(room(p["before"]))
                    task["room_uses"][key] -= 1
            elif p.get("queued") and settled(p, snap):
                action_status = "settled"
                restarted = cmd["action"] == "restart_room"
                if cmd["action"] in {"choose_upgrade", "choose_removal"}:
                    task["selected_instance"] = p["item"]["instance"]
            if action_status:
                old = p["before"]
                evidence = {"scenes": [old["state"]["scene"], scene], "state_ids": [old["state_id"], snap["state_id"]]}
                for section, fields in (("context", ("gold", "hp", "floor", "position", "potions", "relics")),
                                        ("state", ("turn", "energy", "attempt_id"))):
                    before, after = old.get(section) or {}, snap.get(section) or {}
                    for field in fields:
                        if before.get(field) != after.get(field):
                            evidence[field] = [before.get(field), after.get(field)]
                result.update(action_status=action_status, request_id=cmd["request_id"], evidence=evidence)
                if action_status == "settled" and "combat_offset" in p:
                    result["combat_interruptions"] = combat_interruptions(self.folder, old, p["combat_offset"])
                task["last"] = {"choice": p["choice"], "request_id": cmd["request_id"], "action_status": action_status,
                                "action": cmd["action"], "evidence": evidence}
                write(self.control / "audit" / (cmd["request_id"] + ".json"),
                      dict(task["last"], command=cmd, task=task["id"], receipt=response))
                task["pending"] = None
                if task.get("reason") == "settlement_unknown":
                    task["reason"] = "late_result_review"
            elif time.time() - p["time"] > p.get("budget", 30):
                task["reason"] = "settlement_unknown"
            else:
                return finish("paused" if paused or task.get("reason") else "waiting", action_status="pending",
                              request_id=cmd["request_id"], next="observe")
        parent = task.get("parent")
        if parent and not task.get("pending") and scene != "card_selection" and not task.get("reason"):
            parent["time"] = time.time()
            task["pending"] = task.pop("parent")
            return self.save_and_step(task, history)
        if parent:
            parent_command = parent["command"]
            result.update(parent_request=parent_command["request_id"], action_status="needs_choice",
                          combat_selection=parent_command["action"] in {"play_card", "use_potion", "end_turn"} and
                          parent["before"]["state"]["scene"] == "combat_hand")
        if task.get("reason") or paused:
            if task.get("stop") and not task.get("pending"):
                return finish("stopped", stop_reason=task["stop"])
            pending = task.get("pending")
            extra = {"request_id": pending["command"]["request_id"]} if pending else {}
            return finish("paused", reason=task.get("reason") or "player_takeover",
                          action_status="unknown" if pending else action_status, **extra)
        if scene in {"victory", "defeat"}:
            task["stop"] = scene
        if task.get("stop"):
            return finish("stopped", stop_reason=task["stop"])
        if task.get("run") and scene in {"main_menu", "singleplayer_menu", "character_select"}:
            task["reason"] = "left_run_without_result"
            return finish("paused", reason=task["reason"])
        if choice and (task.get("last") or {}).get("choice") == choice:
            return finish("running", duplicate=True, **task["last"])
        if scene == "snapshot_error" or scene.startswith("unsupported"):
            return finish("needs_player", reason=state.get("error", scene))
        replay = snap.get("replay") or {}
        if replay and "attempt_id" in state and state["attempt_id"] != replay.get("attempt_id"):
            return finish("needs_player", reason="attempt_mismatch")
        room_key = str(room(snap))
        if task.get("history_room") != room_key:
            task.pop("attempts", None)
            if not restarted:
                task.pop("sl_plan", None)
            task["history_room"] = room_key
        attempts = task.get("attempts", [])
        if replay.get("attempt_id"):
            attempts = task.setdefault("attempts", [])
            if restarted and p["command"]["attempt_id"] not in attempts:
                attempts.append(p["command"]["attempt_id"])
            if replay["attempt_id"] not in attempts:
                attempts.append(replay["attempt_id"])
            result["replay"] = {k: v for k, v in replay.items() if k != "file"}
            if restarted:
                result["restart_summary"] = restart_summary(self.folder, snap, p["command"]["attempt_id"])
                result["previous_plan"] = task.get("sl_plan")
        if history is not None:
            result["history"] = history_page(self.folder, snap, attempts, *history)
        stamp = (task["id"], snap["session_id"], snap["state_id"], state.get("attempt_id"))
        offers = choices(snap, task)
        board, relics = combat_board(snap), relic_counters(snap)
        if (self.offer_stamp and stamp != self.offer_stamp and
                (stamp[0], stamp[1], stamp[3]) == (self.offer_stamp[0], self.offer_stamp[1], self.offer_stamp[3]) and
                board is not None and board == self.offer_board and relics != self.offer_relics and
                [item[1:] for item in self.offers.values()] == offers):
            self.offer_stamp = stamp
            self.offer_relics = relics
            self.offers = {key: (stamp, item, command) for key, (_, item, command) in self.offers.items()}
        offer = self.offers.get(choice)
        if choice and (not offer or offer[0] != stamp or offer[1:] not in offers):
            result["action_status"] = "stale"
        elif choice:
            _, item, command = offer
            if "attempt_id" not in state:
                return finish("needs_player", reason="missing_attempt_id")
            command = dict(command, request_id=uid(), session_id=stamp[1], state_id=stamp[2], attempt_id=stamp[3],
                           controller=self.epoch, expires_ms=int(time.time() * 1000) + 3000)
            if command["action"] == "restart_room":
                uses = task.setdefault("room_uses", {})
                key = str(room(snap))
                uses[key] = uses.get(key, 0) + 1
                task["sl_plan"] = {"scene": scene, "turn": state.get("turn"), "change": plan}
            task["pending"] = {"time": time.time(), "choice": choice, "item": item, "command": command, "before": snap,
                               "selected_instance": task.get("selected_instance"),
                               "budget": 30 if command["action"] in {"restart_room", "choose_map_node", "embark", "continue_run", "proceed"}
                               else 15 if scene.startswith(("combat", "shop")) else 8}
            if track_combat and scene == "combat_hand" and command["action"] in {"play_card", "use_potion"}:
                task["pending"]["combat_offset"] = combat_event_offset(self.folder, snap)
            write(self.file, task)
            self.offers.clear()
            try:
                write(self.folder / "action.json", command)
            except OSError:
                slot = read(self.folder / "action.json") or {}
                if slot.get("request_id") != command["request_id"]:
                    task["pending"] = None
                    if command["action"] == "restart_room":
                        task["room_uses"][str(room(snap))] -= 1
                    write(self.file, task)
                raise
            return dict(result, task_status="waiting", action_status="pending", request_id=command["request_id"])
        if stamp != self.offer_stamp or [offer[1:] for offer in self.offers.values()] != offers:
            self.offers.clear()
            self.offer_stamp = stamp
            self.offer_board = board
            self.offer_relics = relics
            self.combat_id = uid() if scene == "combat_hand" else None
            self.offer_generation += 1
            for index, (item, command) in enumerate(offers, 1):
                self.offers[f"{self.offer_prefix}.{self.offer_generation:x}.{index}"] = stamp, item, command
        for key, (_, item, command) in self.offers.items():
            entry = {"id": key, **{k: v for k, v in item.items() if k != "option_id"}, "action": command["action"]}
            if command["action"] == "play_card":
                entry.update(slot=command["slot"], target_id=command.get("target_id"))
            result["choices"].append(entry)
        if result["choices"]:
            if scene == "combat_hand":
                result["combat_id"] = self.combat_id
            task.pop("waiting_since", None)
            return finish("running")
        since = task.setdefault("waiting_since", time.time())
        return finish("needs_player" if time.time() - since > 30 else "waiting", reason="no_safe_choices")

    def save_and_step(self, task, history):
        write(self.file, task)
        return self.step(None, history=history)
