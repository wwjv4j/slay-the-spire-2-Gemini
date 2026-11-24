"""One room's combat permission and handback conditions for the Flash agent."""
import json
import secrets
import threading

from automation import finish_rewards, run_act, wait_for_result
from controller import read
from presentation import compact, journal_path


TURN_HP_LIMIT = 10
ROOM_HP_LIMIT = 20
TURN_LIMIT = 6
LOW_HP_LIMIT = 12
COMBAT_ACTIONS = {"play_card", "end_turn", "use_potion"}
COMBAT_SELECTION_ACTIONS = {"select_card", "confirm_selection"}
BATTLE_ARGS = {"choice_ids", "combat_plan", "end_turn"}
UNEXPECTED_BATCH = {"combat_changed", "scene_changed"}


def room_key(view):
    ctx = view.get("context") or {}
    return ctx.get("run_id"), ctx.get("act"), ctx.get("floor"), ctx.get("coord")


def hp_from(view, context):
    return (context or {}).get("hp", (view.get("player") or {}).get("hp"))


class CombatLease:
    def __init__(self, controller, snapshot, ticket):
        self.room = room_key(snapshot)
        self.attempt = snapshot["state"]["attempt_id"]
        self.journal = journal_path(controller.folder, snapshot, self.attempt) if self.attempt else None
        self.offset = 0
        self.last_state = -1
        self.hp = (snapshot.get("replay") or {}).get("initial_hp")
        self.turn = None
        self.turn_loss = self.peak_loss = self.room_loss = 0
        self.ticket = ticket
        self.reason = None
        self.detail = None
        self.stale = 0
        self.scene = "combat_hand"
        self.view_cache = {}

    def sample(self, number, scene, view, context):
        if number <= self.last_state:
            return
        self.last_state = number
        hp = hp_from(view, context)
        if type(hp) is int:
            if type(self.hp) is int:
                loss = max(0, self.hp - hp)
                self.turn_loss += loss
                self.room_loss += loss
                self.peak_loss = max(self.peak_loss, self.turn_loss)
            self.hp = hp
        turn = view.get("turn")
        if scene == "combat_hand" and type(turn) is int and turn != self.turn:
            if self.turn is not None:
                self.turn_loss = 0
            self.turn = turn

    def catch_up(self, through):
        if not self.journal:
            return
        try:
            with self.journal.open("rb") as stream:
                stream.seek(self.offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    record = json.loads(line)
                    if record["kind"] == "snapshot":
                        snap = record["data"]
                        if snap["state_id"] > through:
                            break
                        view = snap["state"]
                        self.sample(snap["state_id"], view["scene"], view, snap.get("context"))
                    self.offset += len(line)
        except (OSError, ValueError, KeyError):
            self.journal = None

    def check(self, result):
        if self.reason:
            return self.report()
        self.scene = result.get("scene")
        status = result["task_status"]
        view = result.get("view") or {}
        number = result.get("_state_id")
        if number is not None and room_key(result) == self.room:
            self.catch_up(number)
            self.sample(number, self.scene, view, result.get("context"))
        selection = self.scene == "card_selection" and result.get("combat_selection")
        waiting = status == "waiting" and self.scene in {"outside_combat", "card_selection"}
        checks = (
            (self.scene in {"rewards", "victory", "defeat"} and room_key(result) == self.room, "combat_finished"),
            (status in {"offline", "paused", "stopped"}, status),
            (room_key(result) != self.room or (view.get("attempt_id") and view["attempt_id"] != self.attempt), "room_changed"),
            (self.scene not in {"combat_hand", "combat_waiting"} and not selection and not waiting, "unexpected_scene"),
            (self.peak_loss >= TURN_HP_LIMIT, "turn_hp_loss"),
            (self.room_loss >= ROOM_HP_LIMIT, "room_hp_loss"),
            (self.turn is not None and self.turn > TURN_LIMIT, "turn_limit"),
            (type(self.hp) is not int or self.turn is None, "combat_state_missing"),
            (type(self.hp) is int and self.hp <= LOW_HP_LIMIT, "low_hp"),
            (result.get("action_status") in {"rejected", "unknown"}, "action_failed"),
            (status == "needs_player", "needs_player"),
        )
        self.reason = next((reason for condition, reason in checks if condition), None)
        if self.reason:
            return dict(self.report(), **{key: result[key] for key in ("action_status", "request_id") if key in result})
        allowed = COMBAT_SELECTION_ACTIONS if selection else COMBAT_ACTIONS if self.scene == "combat_hand" else ()
        return dict(result, choices=[choice for choice in result["choices"] if choice["action"] in allowed])

    def report(self):
        result = {"task_status": "stopped", "scene": self.scene, "stop_reason": self.reason, "choices": [],
                  "hp": self.hp, "peak_turn_loss": self.peak_loss, "room_loss": self.room_loss, "turn": self.turn}
        if self.detail:
            result["detail"] = self.detail
        return result


class CombatAccess:
    def __init__(self, controller, lease):
        self.controller = controller
        self.lease = lease

    def view(self, choice=None, plan=None, *, history=None, track_combat=False):
        if self.lease.reason:
            return self.lease.report()
        result = self.lease.check(self.controller.view())
        if not choice or result["task_status"] != "running":
            return result
        option = next((o for o in result["choices"] if o["id"] == choice), None)
        if option is None:
            if choice in self.controller.offers:
                self.lease.reason = "forbidden_action"
                return self.lease.report()
            return dict(result, action_status="stale")
        if option["action"] == "end_turn" and (result.get("risk_estimate") or {}).get("potentially_lethal"):
            self.lease.reason = "visible_lethal"
            return self.lease.report()
        return self.lease.check(self.controller.view(choice, track_combat=track_combat))


class CombatHandoff:
    def __init__(self, controller):
        self.controller = controller
        self.lock = threading.Lock()
        self.lease = None
        self.reclaim_key = None
        self.reclaimed = False
        self.task_id = None
        self.run_id = None
        self.view_cache = {}

    def reset(self):
        self.lease = None
        self.reclaim_key = None
        self.reclaimed = False
        self.task_id = None
        self.run_id = None
        self.view_cache.clear()

    def sync_scope(self):
        if self.lease is None and self.reclaim_key is None:
            return
        task = read(self.controller.file) or {}
        if self.task_id and task.get("id") != self.task_id:
            self.reset()
            return
        snap = self.controller.live()
        live_run = (snap.get("context") or {}).get("run_id") if snap else None
        if self.run_id and live_run and live_run != self.run_id:
            self.reset()

    def strategy_block(self, reclaim_key):
        self.sync_scope()
        if self.lease and not self.reclaimed:
            reason = "reclaim_required" if self.lease.reason else "combat_agent_controls_room"
            return {"task_status": "delegated", "reason": reason}
        if not self.matches_key(reclaim_key):
            return {"task_status": "stopped", "stop_reason": "invalid_reclaim_key"}

    def matches_key(self, reclaim_key):
        if self.reclaim_key is None:
            return reclaim_key is None
        return (reclaim_key is not None and reclaim_key.isascii() and
                secrets.compare_digest(reclaim_key, self.reclaim_key))

    def delegate(self, reclaim_key):
        blocked = self.strategy_block(reclaim_key)
        if blocked:
            return blocked
        ready = self.controller.view()
        snap = self.controller.live()
        if (ready["task_status"] != "running" or ready.get("scene") != "combat_hand" or not snap or
                snap["state_id"] != ready.get("_state_id")):
            return {"task_status": "stopped", "stop_reason": "combat_not_ready"}
        lease = CombatLease(self.controller, snap, secrets.token_urlsafe(24))
        result = lease.check(ready)
        if lease.reason:
            return result
        self.reclaim_key = secrets.token_urlsafe(24)
        self.lease = lease
        self.reclaimed = False
        self.task_id = (read(self.controller.file) or {}).get("id")
        self.run_id = (snap.get("context") or {}).get("run_id")
        return {"task_status": "delegated", "ticket": lease.ticket, "reclaim_key": self.reclaim_key}

    def reclaim(self, reclaim_key, *, observe, auto_rewards, deadline):
        self.sync_scope()
        if not self.lease:
            return {"task_status": "stopped", "stop_reason": "no_delegation"}
        if not self.matches_key(reclaim_key):
            return {"task_status": "stopped", "stop_reason": "invalid_reclaim_key"}
        self.lease.reason = self.lease.reason or "reclaimed"
        self.reclaimed = True
        result = self.lease.report()
        if observe:
            observation = self.controller.view()
            if (auto_rewards and self.lease.reason == "combat_finished" and observation.get("scene") == "rewards" and
                    room_key(observation) == self.lease.room):
                observation = wait_for_result(self.controller, observation, deadline)
                if observation.get("scene") == "rewards" and room_key(observation) == self.lease.room:
                    observation = finish_rewards(self.controller, observation, {}, deadline, from_reclaim=True)
            result["observation"] = compact(observation, "compact", self.view_cache)
        return result

    def call(self, ticket, tool, args, deadline):
        self.sync_scope()
        lease = self.lease
        if not lease or not ticket.isascii() or not secrets.compare_digest(ticket, lease.ticket):
            return {"task_status": "stopped", "stop_reason": "invalid_ticket"}
        if lease.reason:
            return lease.report()
        access = CombatAccess(self.controller, lease)
        if tool == "observe":
            result = wait_for_result(access, access.view(), deadline)
        elif "yield_reason" in args:
            access.view()
            if not lease.reason:
                lease.reason = "agent_yield"
                lease.detail = " ".join(args["yield_reason"].split())
            return lease.report()
        else:
            result = run_act(access, args, deadline)
            batch_reason = (result.get("batch") or {}).get("reason")
            stale = result.get("action_status") == "stale" or batch_reason == "choice_unavailable"
            lease.stale = lease.stale + 1 if stale else 0
            if batch_reason in UNEXPECTED_BATCH or lease.stale >= 2:
                lease.reason = lease.reason or ("repeated_stale" if lease.stale >= 2 else batch_reason)
        if lease.reason:
            return lease.report()
        return compact(result, "compact", lease.view_cache)
