import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from controller import Controller, read, write
from automation import run_act
from combat_delegate import CombatAccess, CombatHandoff, CombatLease
from scenes import choices, settled
from server import dispatch


class Clock:
    def __init__(self, on_sleep=None):
        self.now = 0
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self.now)


class BridgeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.c = Controller(self.root)
        self.handoff = CombatHandoff(self.c)
        self.c.acquire()
        self.addCleanup(self.c.lock.close)
        self.task = dict(id="task")
        write(self.c.file, self.task)
        self.hand = {"scene": "combat_hand", "attempt_id": "a", "turn": 1, "can_end_turn": True,
                     "enemies": [{"creature": {"id": 4, "name": "甲"}}],
                     "hand": [{"id": "strike", "instance": "copy1", "slot": 0, "name": "打击",
                               "playable": True, "target_ids": [4]}]}
        self.snap = dict(bridge_version=4, session_id="s", state_id=1, state=self.hand,
                         context=dict(run_id="run", room="CombatRoom", floor=1, act=0, coord="0,0"),
                         replay=dict(can_restart=True, attempt_id="a"))
        self.publish()

    def publish(self):
        write(self.root / "heartbeat.json", dict(session_id="s", time=int(time.time()*1000), probe=self.c.epoch))
        write(self.root / "state.json", self.snap)

    def submit(self, action):
        option = next(o for o in self.c.view()["choices"] if o["action"] == action)
        self.assertEqual(self.c.view(option["id"])["action_status"], "pending")
        return option["id"], read(self.root / "action.json")

    def ack(self, cmd):
        write(self.root / "action_result.json", dict(session_id=cmd["session_id"], requested_state_id=cmd["state_id"],
                                                     request_id=cmd["request_id"], status="queued"))

    def call(self, name, args=None, clock=None):
        clock = clock or Clock()
        with patch("server.time", clock), patch("automation.time", clock):
            result = dispatch(self.handoff, {"method": "tools/call", "params": {"name": name, "arguments": args}})
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])

    def test_reward_continue_and_duplicate(self):
        choice, cmd = self.submit("play_card")
        self.assertEqual(cmd["target_id"], 4)
        self.ack(cmd)
        self.assertEqual(self.c.view(choice)["action_status"], "pending")
        self.snap.update(state_id=2, state={"scene": "rewards", "attempt_id": "a", "options": [], "can_proceed": True, "proceed_id": 2, "proceed_is_skip": False})
        self.publish()
        result = self.c.view()
        self.assertEqual((result["action_status"], result["choices"][0]["action"]), ("settled", "proceed"))
        self.assertEqual(self.c.view(choice)["choices"], [])
        self.assertEqual(read(self.root / "action.json"), cmd)

    def test_unknown_and_late_receipt(self):
        _, cmd = self.submit("play_card")
        task = read(self.c.file)
        task["pending"]["time"] -= 40
        write(self.c.file, task)
        self.assertEqual(self.c.view()["action_status"], "unknown")
        self.snap.update(state_id=2, state=dict(self.hand, hand=[]))
        self.publish()
        self.ack(cmd)
        self.assertEqual(self.c.view()["task_status"], "paused")
        self.assertIsNone(read(self.c.file)["pending"])
        self.assertEqual(read(self.root / "action.json"), cmd)

    def test_new_run_leaves_old_pending_request_in_archive(self):
        _, cmd = self.submit("play_card")
        task = read(self.c.file)
        task.update(reason="settlement_unknown", room_uses={"old_room": 2})
        write(self.c.file, task)
        self.snap["context"]["run_id"] = "new-run"
        self.snap["state_id"] += 1
        self.publish()
        self.assertEqual(self.c.view()["task_status"], "running")
        current = read(self.c.file)
        self.assertEqual(current["run"], "new-run")
        self.assertNotIn("pending", current)
        self.assertNotIn("room_uses", current)
        self.assertEqual(read(self.c.control / "previous-run.json")["pending"]["command"], cmd)
        self.assertEqual(read(self.root / "action.json"), cmd)

    def test_stale_and_exclusive(self):
        old = self.c.view()["choices"][0]["id"]
        self.assertEqual(old, self.c.view()["choices"][0]["id"])
        with self.assertRaises(RuntimeError):
            Controller(self.root).view()
        self.snap["state_id"] += 1
        self.publish()
        refreshed = self.c.view(old)
        self.assertEqual(refreshed["action_status"], "stale")
        self.assertNotEqual(refreshed["choices"][0]["id"], old)
        self.assertFalse((self.root / "action.json").exists())

    def test_reconnect_probe_and_old_choice(self):
        choice = self.c.view()["choices"][0]["id"]
        self.c.lock.close()
        self.c = Controller(self.root)
        self.assertEqual(self.c.view()["task_status"], "offline")
        self.addCleanup(self.c.lock.close)
        self.publish()
        self.assertEqual(self.c.view(choice)["action_status"], "stale")

    def test_restart(self):
        _, cmd = self.submit("restart_room")
        self.ack(cmd)
        self.snap["state_id"] += 1
        self.publish()
        self.assertEqual(self.c.view()["action_status"], "pending")
        self.snap["state"].update(attempt_id="b")
        self.snap["replay"].update(attempt_id="b")
        self.snap["state_id"] += 1
        self.publish()
        result = self.c.view()
        self.assertEqual(result["action_status"], "settled")
        option = next(o for o in result["choices"] if o["action"] == "restart_room")
        self.assertEqual(option["remaining"], 1)
        self.c.lock.close()
        self.c = Controller(self.root)
        self.c.acquire()
        self.addCleanup(self.c.lock.close)
        self.publish()
        _, cmd = self.submit("restart_room")
        self.ack(cmd)
        self.snap["state"].update(attempt_id="c")
        self.snap["replay"].update(attempt_id="c")
        self.snap["state_id"] += 1
        self.publish()
        result = self.c.view()
        self.assertNotIn("restart_room", [x["action"] for x in result["choices"]])

        self.snap["context"]["floor"] += 1
        self.snap["state_id"] += 1
        self.publish()
        option = next(o for o in self.c.view()["choices"] if o["action"] == "restart_room")
        self.assertEqual(option["remaining"], 2)

    def test_nested_selection(self):
        _, play = self.submit("play_card")
        self.ack(play)
        self.snap.update(state_id=2, state=dict(scene="card_selection", attempt_id="a", options=[
            dict(action="select_card", name="弃一张", enabled=True, option_id=2**64-1)]))
        self.publish()
        self.assertEqual(self.c.view()["action_status"], "needs_choice")
        _, select = self.submit("select_card")
        self.assertEqual(select["option_id"], 2**64-1)
        self.ack(select)
        self.snap.update(state_id=3, state=dict(self.hand, hand=[]))
        self.publish()
        self.assertEqual(self.c.view()["action_status"], "settled")
        self.assertIsNone(read(self.c.file).get("parent"))

    def test_map_arrival_and_shop_continue(self):

        target = {"col": 1, "row": 2}
        self.snap["replay"] = None
        self.snap["state"] = dict(scene="map", attempt_id=None, options=[
            dict(action="choose_map_node", option_id=2**63+8, type="Shop", coord=target)])
        self.publish()
        _, cmd = self.submit("choose_map_node")
        self.ack(cmd)
        self.snap.update(state_id=2, state=dict(scene="shop", attempt_id=None, options=[dict(action="open_shop", enabled=True, option_id=2)]))
        self.snap["context"].update(room="MerchantRoom", floor=2, position=target)
        self.publish()
        self.assertEqual(self.c.view()["choices"][0]["action"], "open_shop")

    def test_stop_on_terminal(self):
        for scene in ("victory", "defeat"):
            write(self.c.file, self.task)
            self.snap.update(state_id=2, state={"scene": scene})
            self.publish()
            self.assertEqual(self.c.view()["stop_reason"], scene)

    def test_old_goal_and_manual_pause(self):
        write(self.c.file, dict(self.task, goal="shop", stop="first_shop"))
        self.assertEqual(self.c.view()["task_status"], "running")
        write(self.c.control / "pause.json", {})
        self.assertEqual(self.c.view()["task_status"], "paused")

    def test_full_run_boundaries(self):
        self.c.file.unlink()
        stages = [("main_menu", "singleplayer"), ("singleplayer_menu", "standard_run"), ("character_select", "embark"),
                  ("event_choice", "choose_event_option"), ("card_reward", "choose_alternative"),
                  ("event_choice", "choose_event_option"), ("map", "choose_map_node"),
                  ("combat_hand", "play_card"), ("rewards", "proceed")]
        self.snap["context"] = None
        self.snap["replay"] = None
        pending = None
        for index, (scene, action) in enumerate(stages):
            item = dict(action=action, option_id=index+2**53, enabled=True, name=action)
            if scene == "map":
                item["coord"] = {"col": 0, "row": 2}
            state = dict(scene=scene, attempt_id=None, options=[item])
            if scene == "combat_hand":
                state = self.hand
            if scene == "rewards":
                state.update(options=[], attempt_id="a", can_proceed=True, proceed_id=4, proceed_is_skip=False)
            if index >= 3:
                self.snap["context"] = dict(run_id="r", act=0, floor=2 if index >= 7 else 1, coord="0/2" if index>=7 else "0/1",
                                            position={"col": 0, "row": 2 if index >= 7 else 1}, room="CombatRoom" if index>=7 else "EventRoom")
            self.snap.update(state=state, state_id=index+1)
            self.publish()
            if pending:
                self.assertEqual(self.c.view()["action_status"], "settled", action)
            _, pending = self.submit(action)
            self.ack(pending)
        self.snap.update(state_id=11, state={"scene": "victory", "attempt_id": None})
        self.publish()
        self.assertEqual(self.c.view()["stop_reason"], "victory")

    def test_zero_cost_same_instance_and_turn(self):
        _, cmd = self.submit("play_card")
        self.ack(cmd)
        self.snap.update(state_id=2)
        self.snap["replay"].update(finished_cards=1, last_finished_instance="copy1")
        self.publish()
        self.assertEqual(self.c.view()["action_status"], "settled")
        _, cmd = self.submit("end_turn")
        self.ack(cmd)
        self.snap["state_id"] += 1
        self.hand["turn"] += 1
        self.publish()
        self.assertEqual(self.c.view()["task_status"], "running")

    def test_pause_and_clear_rejection(self):
        _, cmd = self.submit("end_turn")
        write(self.root / "action_result.json", dict(session_id="s", requested_state_id=1,
              request_id=cmd["request_id"], status="rejected", reason="stale_state"))
        self.assertEqual(self.c.view()["action_status"], "rejected")
        write(self.c.control / "pause.json", {})
        self.assertEqual(self.c.view()["choices"], [])

    def test_lifecycle_options(self):
        options = [dict(action="select_character", name="locked", enabled=False, option_id=1),
                   dict(action="embark", name="出发", enabled=True, option_id=2)]
        state = dict(scene="character_select", selected="C", ascension=2, options=options)
        actions = choices(dict(state=state), self.task)
        self.assertEqual([cmd["action"] for _, cmd in actions], ["embark"])

    def test_room_settlements(self):
        for action, src, dst in [("open_shop", "shop", "shop_inventory"), ("buy", "shop_inventory", "shop_removal"),
                                 ("close_shop", "shop_inventory", "shop"), ("choose_rest_option", "rest_site", "rest_upgrade"),
                                 ("open_chest", "treasure", "rewards"), ("confirm_selection", "card_selection", "combat_hand")]:
            p = dict(before=dict(self.snap, state={"scene": src}), command={"action": action}, item={"type": "removal"})
            self.assertTrue(settled(p, dict(self.snap, state_id=2, state={"scene": dst})), action)
        for action in ("confirm_upgrade", "confirm_removal"):
            old_deck = [dict(instance="a", level=0), dict(instance="b", level=0)]
            old = dict(self.snap, context=dict(self.snap["context"], deck=old_deck), state={"scene": "selection"})
            p = dict(before=old, item={}, selected_instance="b", command={"action": action})
            new = dict(self.snap, state_id=2, context=dict(self.snap["context"], deck=[old_deck[0]]))
            if action == "confirm_upgrade":
                new["context"]["deck"].append(dict(instance="b", level=1))
            self.assertTrue(settled(p, new))

    def test_asset_evidence(self):
        for action, kind, field, initial, final in [
            ("claim_reward", "GoldReward", "gold", 3, 12),
            ("buy", "potion", "potions", [None], ["P"]),
            ("buy", "relic", "relics", [], ["R"]),
        ]:
            scene = "shop_inventory" if action == "buy" else "rewards"
            ctx = dict(self.snap["context"], gold=10)
            ctx[field] = initial
            old = dict(self.snap, state={"scene": scene}, context=ctx)
            after = dict(old, state_id=2, context=dict(ctx))
            pending = dict(before=old, command={"action": action}, item={"type": kind, "price": 2})
            self.assertFalse(settled(pending, after))
            after["context"].update(gold=8)
            after["context"][field] = final
            self.assertTrue(settled(pending, after))

    def test_stdio_discovery_without_game(self):
        service = Path(__file__).with_name("server.py")
        empty = self.root / "unused"
        messages = [dict(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": "2025-06-18"}),
                    dict(jsonrpc="2.0", method="notifications/initialized"), dict(jsonrpc="2.0", id=2, method="tools/list")]
        proc = subprocess.run([sys.executable, "-B", str(service)], input="".join(json.dumps(m)+"\n" for m in messages),
                              capture_output=True, text=True, encoding="utf-8", check=True,
                              env=dict(os.environ, SPIRE_BRIDGE=str(empty)))
        init, tools = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertEqual([x["name"] for x in tools["tools"]], ["observe", "act", "combat_handoff"])
        act_schema = tools["tools"][1]["inputSchema"]
        self.assertNotIn("choice_id", act_schema["properties"])
        self.assertEqual(act_schema["properties"]["choice_ids"]["minItems"], 1)
        self.assertFalse(empty.exists())

    def test_dispatch_null_arguments_compat(self):
        payload = self.call("observe")
        self.assertEqual(payload["task_status"], "running")
        choice = payload["choices"][0]["id"]
        clock = Clock()
        pending = self.call("act", {"choice_ids": [choice], "plan": None}, clock)
        self.assertEqual(clock.now, 20)
        self.assertEqual(pending["action_status"], "pending")
        self.assertNotIn("view", pending)
        self.assertEqual(read(self.c.file)["pending"]["command"]["request_id"], pending["request_id"])
        with self.assertRaises(ValueError):
            self.call("observe", [])

    def test_compact_history_and_run_scope(self):
        history = self.root / "history" / "same-seed-room"
        history.mkdir(parents=True)
        for attempt in ("a", "b"):
            (history / f"{attempt}.jsonl").write_text(json.dumps({"kind": "room_start", "data": {"initial_hp": 48}}) + "\n", encoding="utf-8")
        self.snap["replay"]["file"] = str(history / "a.jsonl")
        self.snap["context"]["deck"] = [dict(id="strike", name="打击", level=0, instance=key) for key in ("one", "two")]
        self.publish()
        compact = self.call("observe")
        self.assertNotIn("history", compact)
        self.assertEqual(len(compact["context"]["deck"]), 2)
        self.assertEqual(compact["choices"][0]["target_id"], 4)
        self.assertEqual(compact["choices"][0]["name"], "打击 → 甲")
        self.assertIn("instance", self.call("observe", {"detail": "full"})["context"]["deck"][0])
        self.assertEqual(self.call("observe", {"detail": "history"})["history"]["events"][0]["data"]["initial_hp"], 48)
        with (history / "a.jsonl").open("a", encoding="utf-8") as stream:
            for number in range(40):
                stream.write(json.dumps({"kind": "combat_event", "data": {"number": number, "detail": "a" * 180}}) + "\n")
        page = self.call("observe", {"detail": "history"})["history"]
        following = self.call("observe", {"detail": "history", "history_offset": page["next_offset"]})["history"]
        self.assertEqual(following["events"][0]["data"]["number"], page["events"][-1]["data"]["number"] + 1)
        _, restart = self.submit("restart_room")
        self.ack(restart)
        self.snap["state_id"] += 1
        self.snap["state"]["attempt_id"] = "b"
        self.snap["replay"].update(attempt_id="b", file=str(history / "b.jsonl"))
        self.publish()
        self.assertEqual(self.call("observe")["restart_summary"]["initial_hp"], 48)
        self.assertNotIn("restart_summary", self.call("observe"))
        older = self.call("observe", {"detail": "history", "history_attempt": 1})["history"]
        self.assertEqual(older["events"], page["events"])
        self.snap["state_id"] += 1
        self.snap["context"]["run_id"] = "other-run"
        self.publish()
        self.assertEqual(self.call("observe", {"detail": "history", "history_attempt": 1})["history"]["events"], [])

    def test_wait_past_four_seconds_then_automate_rewards(self):
        self.snap["context"]["gold"] = 10
        self.publish()
        end_turn = next(o["id"] for o in self.call("observe")["choices"] if o["action"] == "end_turn")
        completed = []

        def settle(now):
            cmd = read(self.root / "action.json")
            action = cmd["action"]
            if action in completed or now < 5:
                return
            completed.append(action)
            self.ack(cmd)
            self.snap["state_id"] += 1
            if action == "end_turn":
                self.snap["state"] = dict(scene="rewards", attempt_id="a", can_proceed=True, proceed_id=8,
                                          proceed_is_skip=True, options=[dict(action="claim_reward", type="GoldReward", enabled=True, option_id=7)])
            elif action == "claim_reward":
                self.snap["context"]["gold"] += 5
                self.snap["state"].update(options=[], proceed_is_skip=False)
            else:
                self.snap["state"] = dict(scene="map", attempt_id=None, options=[dict(action="choose_map_node", option_id=9, coord={"col": 0, "row": 1})])
                self.snap["replay"] = None
            self.publish()

        clock = Clock(settle)
        result = self.call("act", dict(choice_ids=[end_turn], stop_at=["map"]), clock)
        self.assertEqual((result["scene"], result["stop_reason"]), ("map", "requested_boundary"))
        self.assertEqual(completed, ["end_turn", "claim_reward", "proceed"])
        self.assertEqual([a["status"] for a in result["automatic"]], ["settled", "settled"])
        self.assertGreater(clock.now, 4)
        self.assertLess(clock.now, 20)

    def test_auto_rewards_stops_without_skipping_or_crossing_boundary(self):
        for case in ("skip", "boundary", "unclaimed", "disabled"):
            with self.subTest(case=case):
                stop_at = ["rewards"] if case == "boundary" else []
                reward_type = {"unclaimed": "PotionReward", "disabled": "GoldReward", "boundary": "GoldReward"}.get(case)
                rewards = [dict(action="claim_reward", type=reward_type, enabled=True, option_id=8)] if reward_type else []
                write(self.c.file, self.task)
                self.snap["state_id"] += 1
                self.snap["state"] = self.hand
                self.publish()
                choice = next(o["id"] for o in self.call("observe")["choices"] if o["action"] == "end_turn")

                def settle(_):
                    cmd = read(self.root / "action.json")
                    self.assertEqual(cmd["action"], "end_turn")
                    self.ack(cmd)
                    self.snap["state_id"] += 1
                    self.snap["state"] = dict(scene="rewards", attempt_id="a", options=rewards, can_proceed=True,
                                              proceed_id=7, proceed_is_skip=case == "skip")
                    self.publish()

                result = self.call("act", dict(choice_ids=[choice], auto_rewards=case != "disabled", stop_at=stop_at), Clock(settle))
                self.assertEqual(read(self.root / "action.json")["action"], "end_turn")
                self.assertNotIn("automatic", result)
                self.assertEqual(result["task_status"], "stopped" if stop_at else "running")

    def test_combat_choice_labels_distinguish_cards_and_targets(self):
        first = dict(self.hand["hand"][0], energy_cost=1, target_ids=[4, 5])
        second = dict(first, instance="copy2", slot=1)
        self.snap["state"] = dict(self.hand, hand=[first, second],
                                  enemies=[{"creature": {"id": i, "name": "哨卫"}} for i in (4, 5)])
        self.publish()
        offered = [o for o in self.call("observe")["choices"] if o["action"] == "play_card"]
        self.assertEqual([o["name"] for o in offered], [
            "打击（手牌 1） · 1 费 → 哨卫 #4", "打击（手牌 1） · 1 费 → 哨卫 #5",
            "打击（手牌 2） · 1 费 → 哨卫 #4", "打击（手牌 2） · 1 费 → 哨卫 #5",
        ])
        self.assertTrue(all(len(o["id"]) < 32 for o in offered))
        self.assertEqual([o for o in self.call("observe")["choices"] if o["action"] == "play_card"], offered)
        self.snap["state_id"] += 1
        self.publish()
        stale = self.call("act", {"choice_ids": [offered[0]["id"]]})
        self.assertEqual(stale["action_status"], "stale")
        self.assertFalse((self.root / "action.json").exists())
        self.assertFalse({o["id"] for o in offered} & {o["id"] for o in stale["choices"]})

    def test_finishing_combat_during_a_batch_collects_gold_and_relic_and_opens_card_reward(self):
        self.snap["context"].update(gold=10, relics=[])
        self.publish()
        card = next(o["id"] for o in self.call("observe")["choices"] if o["action"] == "play_card")
        completed = []
        card_frames = 0

        def settle(_):
            nonlocal card_frames
            cmd = read(self.root / "action.json")
            action = cmd["action"]
            self.ack(cmd)
            self.snap["state_id"] += 1
            if action == "play_card":
                completed.append(action)
                self.snap["state"] = dict(scene="rewards", attempt_id="a", can_proceed=True, proceed_id=8,
                                          proceed_is_skip=True, options=[
                                              dict(action="claim_reward", type="GoldReward", enabled=True, option_id=6),
                                              dict(action="claim_reward", type="CardReward", enabled=True, option_id=7),
                                              dict(action="claim_reward", type="RelicReward", enabled=True, option_id=9, item_id="R"),
                                          ])
            else:
                self.assertEqual(action, "claim_reward")
                option_id = cmd["option_id"]
                if option_id == 7:
                    card_frames += 1
                    if card_frames == 1:
                        completed.append(action)
                        # First frame has only skip enabled; settled() must wait until a card is clickable.
                        self.snap["state"] = dict(scene="card_reward", attempt_id="a", options=[
                            dict(action="choose_card", name="猛击", enabled=False, option_id=10, card_id="CARD.A"),
                            dict(action="choose_alternative", name="跳过", enabled=True, option_id=11),
                        ])
                    else:
                        self.snap["state"]["options"][0]["enabled"] = True
                else:
                    completed.append(action)
                    if option_id == 6:
                        self.snap["context"]["gold"] += 5
                    else:
                        self.assertEqual(option_id, 9)
                        self.snap["context"]["relics"].append("R")
                    self.snap["state"]["options"] = [o for o in self.snap["state"]["options"] if o["option_id"] != option_id]
            self.publish()

        result = self.call("act", {"choice_ids": [card], "end_turn": True}, Clock(settle))
        self.assertEqual(completed, ["play_card", "claim_reward", "claim_reward", "claim_reward"])
        self.assertEqual([a["type"] for a in result["automatic"]], ["GoldReward", "RelicReward", "CardReward"])
        self.assertEqual(result["batch"], {"settled": 1, "reason": "combat_ended"})
        self.assertEqual(result["scene"], "card_reward")
        self.assertEqual(card_frames, 2)
        self.assertIn("choose_card", [o["action"] for o in result["choices"]])

    def test_flash_reclaim_automatically_advances_empty_rewards(self):
        self.snap["context"].update(hp=60, relics=[])
        self.publish()
        grant = self.call("combat_handoff", {"operation": "delegate"})
        first = self.call("observe", {"ticket": grant["ticket"]})
        card = next(o["id"] for o in first["choices"] if o["action"] == "play_card")
        completed = []

        def settle(_):
            cmd = read(self.root / "action.json")
            action = cmd["action"]
            completed.append(action)
            self.ack(cmd)
            self.snap["state_id"] += 1
            if action == "play_card":
                self.snap["state"] = dict(scene="rewards", attempt_id="a", can_proceed=True, proceed_id=8,
                                          proceed_is_skip=True, options=[dict(action="claim_reward", type="RelicReward",
                                                                              enabled=True, option_id=7, item_id="R")])
            elif action == "claim_reward":
                self.assertEqual(cmd["option_id"], 7)
                self.snap["context"]["relics"].append("R")
                self.snap["state"].update(options=[], proceed_is_skip=False)
            else:
                self.assertEqual(action, "proceed")
                self.snap["state"] = dict(scene="map", attempt_id=None, options=[
                    dict(action="choose_map_node", option_id=9, coord={"col": 0, "row": 1}),
                    dict(action="choose_map_node", option_id=10, coord={"col": 1, "row": 1}),
                ])
                self.snap["replay"] = None
            self.publish()

        flash = self.call("act", {"ticket": grant["ticket"], "choice_ids": [card]}, Clock(settle))
        self.assertEqual(flash["stop_reason"], "combat_finished")
        self.assertEqual(completed, ["play_card"])
        reclaim = {"operation": "reclaim", "reclaim_key": grant["reclaim_key"], "observe": True}
        stopped = self.call("combat_handoff", dict(reclaim, auto_rewards=False))["observation"]
        self.assertEqual(stopped["scene"], "rewards")
        self.assertEqual(completed, ["play_card"])
        observation = self.call("combat_handoff", reclaim, Clock(settle))["observation"]
        self.assertEqual(completed, ["play_card", "claim_reward", "proceed"])
        self.assertEqual(observation["automatic"][0]["type"], "RelicReward")
        self.assertEqual(observation["scene"], "map")

    def test_entering_treasure_room_opens_claims_and_proceeds_across_animations(self):
        coord = {"col": 1, "row": 2}
        destination = dict(action="choose_map_node", option_id=5, type="Treasure", coord=coord)
        fork = [destination, dict(action="choose_map_node", option_id=9, type="Monster", coord={"col": 2, "row": 3})]
        self.snap["context"]["relics"] = []
        self.snap["state"] = dict(scene="map", attempt_id=None, options=[destination])
        self.snap["replay"] = None
        self.publish()
        node = self.call("observe")["choices"][0]["id"]
        open_chest = dict(action="open_chest", option_id=6, name="打开宝箱", enabled=True)
        relic = dict(action="take_chest_relic", option_id=7, name="遗物", enabled=True)
        proceed = dict(action="proceed", option_id=8, name="继续", enabled=True)
        frames = iter([
            ("choose_map_node", []), ("choose_map_node", [open_chest]),
            ("open_chest", []), ("open_chest", [relic, dict(proceed, name="跳过")]),
            ("take_chest_relic", []), ("take_chest_relic", [proceed]),
            ("proceed", fork),
        ])
        commands = []

        def settle(_):
            action, options = next(frames)
            cmd = read(self.root / "action.json")
            self.assertEqual(cmd["action"], action)
            if not commands or commands[-1]["request_id"] != cmd["request_id"]:
                commands.append(cmd)
                self.ack(cmd)
            if action == "choose_map_node":
                self.snap["context"].update(room="TreasureRoom", floor=2, coord="1,2", position=coord)
            if action == "take_chest_relic":
                self.snap["context"]["relics"] = ["R"]
            self.snap["state_id"] += 1
            self.snap["state"] = dict(scene="map" if action == "proceed" else "treasure", attempt_id=None, options=options)
            self.publish()

        result = self.call("act", {"choice_ids": [node]}, Clock(settle))
        self.assertEqual([cmd["option_id"] for cmd in commands], [5, 6, 7, 8])
        self.assertEqual(result["scene"], "map")
        self.assertEqual([step["status"] for step in result["automatic"]], ["settled"] * 3)
        self.assertEqual(result["context"]["relics"], ["R"])

    def test_treasure_multiple_relics_return_to_model(self):
        self.snap["context"]["room"] = "TreasureRoom"
        chest = dict(action="open_chest", option_id=6, name="打开宝箱", enabled=True)
        self.snap["state"] = dict(scene="treasure", attempt_id=None, options=[chest])
        self.snap["replay"] = None
        self.publish()
        option = self.call("observe")["choices"][0]["id"]

        def settle(_):
            cmd = read(self.root / "action.json")
            self.assertEqual(cmd["action"], "open_chest")
            self.ack(cmd)
            self.snap["state_id"] += 1
            self.snap["state"]["options"] = [dict(action="take_chest_relic", option_id=i, enabled=True) for i in (7, 8)]
            self.publish()

        result = self.call("act", {"choice_ids": [option]}, Clock(settle))
        self.assertEqual([o["action"] for o in result["choices"]], ["take_chest_relic"] * 2)
        self.assertNotIn("automatic", result)

    def test_batch_rebinds_each_card_and_stops_on_changes(self):
        file = self.root / "history" / "room" / "a.jsonl"
        file.parent.mkdir(parents=True)
        for change, reason in ((None, "completed"), ("draw", "cards_drawn"), ("self_exhaust", "completed"),
                               ("generated_discard", "completed"), ("hand_extra", "hand_changed"),
                               ("target", "enemy_died"), ("pause", "paused"),
                               ("selection", "needs_choice"), ("no_log", "journal_unavailable")):
            with self.subTest(change=change):
                write(self.c.file, self.task)
                (self.c.control / "pause.json").unlink(missing_ok=True)
                file.write_bytes(b"")
                self.snap["replay"]["file"] = None if change == "no_log" else str(file)
                self.snap["state_id"] += 1
                first = dict(self.hand["hand"][0], id="CARD.STRIKE_IRONCLAD", energy_cost=1)
                second = dict(first, instance="copy2", slot=1)
                self.snap["state"] = dict(self.hand, energy=3, draw_count=4, hand=[first, second],
                                          enemies=[*self.hand["enemies"], {"creature": {"id": 5, "name": "乙"}}])
                self.publish()
                ids = [o["id"] for o in self.call("observe")["choices"] if o["action"] == "play_card"]
                commands = []

                def settle(_):
                    cmd = read(self.root / "action.json")
                    if any(old["request_id"] == cmd["request_id"] for old in commands):
                        return
                    commands.append(cmd)
                    self.ack(cmd)
                    state = self.snap["state"]
                    state["hand"] = [dict(c, slot=slot) for slot, c in enumerate(state["hand"][1:])]
                    state["energy"] -= 1
                    if change in {"draw", "self_exhaust", "generated_discard"}:
                        kind = {"draw": "CardDrawnEntry", "self_exhaust": "CardExhaustedEntry",
                                "generated_discard": "CardGeneratedEntry"}[change]
                        file.write_text(json.dumps({"kind": "combat_event", "data": {"type": kind}}) + "\n", encoding="utf-8")
                        if change == "generated_discard":
                            state["draw_count"] += 1
                    elif change == "hand_extra":
                        state["hand"].append(dict(first, instance="generated_in_hand", slot=1))
                    elif change == "target":
                        state["enemies"] = state["enemies"][1:]
                        state["hand"][0].update(playable=False, target_ids=[])
                    elif change == "pause":
                        write(self.c.control / "pause.json", {"reason": "player_pause"})
                    elif change == "selection":
                        self.snap["state"] = dict(scene="card_selection", attempt_id="a", options=[
                            dict(action="select_card", name="选一张", enabled=True, option_id=7)])
                    self.snap["state_id"] += 1
                    self.publish()

                args = {"choice_ids": ids}
                if change == "target":
                    args["end_turn"] = True
                result = self.call("act", args, Clock(settle))
                stopped = reason != "completed"
                total = 0 if change == "selection" else 1 if stopped else 2
                self.assertEqual(result["batch"], {"settled": total, "reason": reason})
                self.assertEqual([cmd["slot"] for cmd in commands], [0] if stopped else [0, 0])
                if change == "pause":
                    self.assertEqual(result["task_status"], "paused")
                if not stopped:
                    self.assertNotEqual(commands[0]["state_id"], commands[1]["state_id"])

    def test_combat_plan_checks_effects_and_unlocks_later_cards(self):
        file = self.root / "history" / "room" / "a.jsonl"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"")
        self.snap["replay"]["file"] = str(file)
        for expected_vulnerable in (2, 3):
            with self.subTest(expected_vulnerable=expected_vulnerable):
                self.snap["state_id"] += 1
                hand = [dict(instance=str(i), slot=i, id=name, name=name, energy_cost=cost, playable=cost <= 1,
                             target_ids=[4] if i in (1, 3) else [])
                        for i, (name, cost) in enumerate([("GAIN_ENERGY", 0), ("CARD.BASH", 2), ("SKILL", 2), ("ATTACK", 0)])]
                self.snap["state"] = dict(self.hand, hand=hand, energy=1, enemies=[{"creature": {"id": 4, "name": "甲", "hp": 50}}],
                                          relics=[dict(id="RELIC.COUNTER", counter=0)])
                self.publish()
                ready = self.call("observe")
                self.assertNotIn(1, [option.get("slot") for option in ready["choices"]])
                plan = {"combat_id": ready["combat_id"], "plays": [
                    {"slot": 0, "expect_after": {"energy": 3}},
                    {"slot": 1, "target_id": 4, "expect_after": {"enemies": [{"id": 4, "powers": [{"name": "易伤", "amount": expected_vulnerable}]}],
                                                                  "costs": [{"slot": 2, "energy_cost": 1}]}},
                    {"slot": 2}, {"slot": 3, "target_id": 4},
                ]}
                commands = []

                def settle(_):
                    cmd = read(self.root / "action.json")
                    self.assertNotIn(cmd["request_id"], [old["request_id"] for old in commands])
                    commands.append(cmd)
                    state = self.snap["state"]
                    card = state["hand"].pop(cmd["slot"])
                    state["energy"] -= card["energy_cost"]
                    state["relics"][0]["counter"] += 1
                    if cmd["card_id"] == "GAIN_ENERGY":
                        state["energy"] += 2
                    if cmd["card_id"] == "CARD.BASH":
                        state["enemies"][0]["creature"].update(hp=42, powers=[dict(name="易伤", amount=2)])
                        state["hand"][0]["energy_cost"] = 1
                    for slot, item in enumerate(state["hand"]):
                        item.update(slot=slot, playable=item["energy_cost"] <= state["energy"])
                    self.snap["state_id"] += 1
                    self.ack(cmd)
                    self.publish()

                result = self.call("act", {"combat_plan": plan}, Clock(settle))
                self.assertEqual([c["slot"] for c in commands], [0] * (4 if expected_vulnerable == 2 else 2))
                self.assertEqual(result["batch"]["settled"], len(commands))
                self.assertEqual(result["batch"]["reason"], "completed" if expected_vulnerable == 2 else "expectation_mismatch")
                stale = self.call("act", {"combat_plan": plan})
                self.assertEqual(stale["batch"], {"settled": 0, "reason": "stale_plan"})
                self.assertEqual(read(self.root / "action.json"), commands[-1])

    def test_batch_deadline_does_not_submit_remaining_cards(self):
        file = self.root / "history" / "room" / "a.jsonl"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"")
        self.snap["replay"]["file"] = str(file)
        first = dict(self.hand["hand"][0], energy_cost=1)
        second = dict(first, instance="copy2", slot=1)
        self.snap["state"] = dict(self.hand, energy=2, hand=[first, second])
        self.publish()
        ids = [choice["id"] for choice in self.call("observe")["choices"] if choice["action"] == "play_card"]

        clock = Clock()
        pending = self.call("act", {"choice_ids": ids}, clock)
        self.assertEqual(clock.now, 20)
        self.assertEqual(pending["batch"], {"settled": 0, "reason": "pending"})
        first_command = read(self.root / "action.json")
        self.ack(first_command)
        self.snap["state_id"] += 1
        self.snap["state"].update(energy=1, hand=[dict(second, slot=0)])
        self.publish()
        self.assertEqual(self.call("observe")["action_status"], "settled")
        self.assertEqual(read(self.root / "action.json"), first_command)

    def test_batch_can_end_turn_only_after_an_uninterrupted_plan(self):
        file = self.root / "history" / "room" / "a.jsonl"
        file.parent.mkdir(parents=True)
        self.snap["replay"]["file"] = str(file)
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                file.write_bytes(b"")
                self.snap["state_id"] += 1
                first = dict(self.hand["hand"][0], energy_cost=1)
                self.snap["state"] = dict(self.hand, energy=2, hand=[first, dict(first, instance="copy2", slot=1)])
                self.publish()
                ids = [o["id"] for o in self.call("observe")["choices"] if o["action"] == "play_card"]
                actions = []

                def settle(_):
                    cmd = read(self.root / "action.json")
                    actions.append(cmd["action"])
                    self.ack(cmd)
                    state = self.snap["state"]
                    if cmd["action"] == "end_turn":
                        state["turn"] += 1
                    else:
                        state["energy"] -= 1
                        state["hand"] = [dict(card, slot=0) for card in state["hand"][1:]]
                        if interrupted and len(actions) == 2:
                            file.write_text('{"kind":"combat_event","data":{"type":"CardDrawnEntry"}}\n', encoding="utf-8")
                    self.snap["state_id"] += 1
                    self.publish()

                result = self.call("act", {"choice_ids": ids, "end_turn": True}, Clock(settle))
                self.assertEqual(actions, ["play_card", "play_card"] if interrupted else ["play_card", "play_card", "end_turn"])
                self.assertEqual(result["batch"].get("end_turn"), None if interrupted else "settled")

    def test_singleton_choice_ids_can_submit_a_standalone_end_turn(self):
        choice = next(o["id"] for o in self.call("observe")["choices"] if o["action"] == "end_turn")
        with self.assertRaises(ValueError):
            self.call("act", {"choice_ids": []})
        with self.assertRaises(ValueError):
            self.call("act", {"choice_id": choice})
        self.assertFalse((self.root / "action.json").exists())

        def settle(_):
            cmd = read(self.root / "action.json")
            self.assertEqual(cmd["action"], "end_turn")
            self.ack(cmd)
            self.snap.update(state_id=2, state=dict(self.hand, turn=2))
            self.publish()

        clock = Clock(settle)
        result = self.call("act", {"choice_ids": [choice]}, clock)
        self.assertEqual(result["action_status"], "settled")
        self.assertEqual(clock.now, .1)
        self.assertNotIn("batch", result)

    def test_flash_combat_tools_and_exclusive_handoff(self):
        self.snap["context"]["hp"] = 60
        self.snap["state"]["options"] = [dict(action="use_potion", option_id=9, name="药水", enabled=True),
                                          dict(action="proceed", option_id=10, name="继续", enabled=True)]
        self.publish()
        parent = self.call("observe", {})
        potion = next(o["id"] for o in parent["choices"] if o["action"] == "use_potion")
        proceed = next(o["id"] for o in parent["choices"] if o["action"] == "proceed")
        delegate = {"operation": "delegate"}
        grant = self.call("combat_handoff", delegate)
        self.assertEqual(set(grant), {"task_status", "ticket", "reclaim_key"})
        self.assertEqual(grant["task_status"], "delegated")
        ticket, key = grant["ticket"], grant["reclaim_key"]
        self.assertNotEqual(ticket, key)
        reclaim = {"operation": "reclaim", "reclaim_key": key}
        self.assertEqual(self.call("act", {"choice_ids": [potion]})["reason"], "combat_agent_controls_room")
        self.assertEqual(self.call("act", {"choice_ids": [potion], "reclaim_key": key})["reason"], "combat_agent_controls_room")
        self.assertEqual(self.call("observe", {"ticket": "错误票据"})["stop_reason"], "invalid_ticket")
        self.assertEqual(self.call("act", {"ticket": key, "choice_ids": [potion]})["stop_reason"], "invalid_ticket")
        self.assertEqual(self.call("combat_handoff", dict(reclaim, reclaim_key=ticket))["stop_reason"], "invalid_reclaim_key")
        with self.assertRaises(ValueError):
            self.call("combat_handoff", {"operation": "reclaim"})
        with self.assertRaises(ValueError):
            self.call("observe", {"ticket": None})
        flash = self.call("observe", {"ticket": ticket})
        self.assertEqual(flash["scene"], "combat_hand")
        self.assertEqual({o["action"] for o in flash["choices"]}, {"play_card", "end_turn", "use_potion"})
        self.assertIn(potion, {o["id"] for o in flash["choices"]})
        with self.assertRaises(ValueError):
            self.call("observe", {"ticket": ticket, "detail": "history"})
        with self.assertRaises(ValueError):
            self.call("act", {"ticket": ticket, "choice_ids": [potion], "auto_rewards": True})
        with self.assertRaises(ValueError):
            self.call("act", {"ticket": ticket, "choice_ids": [potion], "yield_reason": "交回"})
        stopped = self.call("act", {"ticket": ticket, "choice_ids": [proceed]})
        self.assertEqual(stopped["stop_reason"], "forbidden_action")
        self.assertFalse((self.root / "action.json").exists())
        self.assertEqual(self.call("act", {"choice_ids": [potion]})["reason"], "reclaim_required")
        self.assertEqual(self.call("combat_handoff", dict(delegate, reclaim_key=key))["reason"], "reclaim_required")
        self.assertEqual(self.call("combat_handoff", reclaim), stopped)
        self.assertEqual(self.call("combat_handoff", reclaim), stopped)
        self.assertEqual(self.call("observe", {"ticket": ticket}), stopped)
        self.assertEqual(self.call("act", {"choice_ids": [potion]})["stop_reason"], "invalid_reclaim_key")
        self.assertEqual(self.call("combat_handoff", delegate)["stop_reason"], "invalid_reclaim_key")
        next_grant = self.call("combat_handoff", dict(delegate, reclaim_key=key))
        next_ticket, next_key = next_grant["ticket"], next_grant["reclaim_key"]
        self.assertNotEqual(next_ticket, ticket)
        self.assertNotEqual(next_key, key)
        self.assertEqual(self.call("observe", {"ticket": ticket})["stop_reason"], "invalid_ticket")
        self.assertEqual(self.call("combat_handoff", reclaim)["stop_reason"], "invalid_reclaim_key")
        args = {"ticket": next_ticket}
        self.assertEqual(self.call("act", dict(args, choice_ids=["stale-1"]))["action_status"], "stale")
        self.assertEqual(self.call("observe", args)["task_status"], "running")
        self.assertEqual(self.call("act", dict(args, choice_ids=["stale-2"]))["stop_reason"], "repeated_stale")
        self.assertFalse((self.root / "action.json").exists())

        self.assertEqual(self.call("combat_handoff", dict(reclaim, reclaim_key=next_key))["stop_reason"], "repeated_stale")
        active = self.call("combat_handoff", dict(delegate, reclaim_key=next_key))
        yielded = self.call("act", {"ticket": active["ticket"], "yield_reason": "这场需要主代理判断"})
        self.assertEqual((yielded["stop_reason"], yielded["detail"]), ("agent_yield", "这场需要主代理判断"))
        self.assertEqual(self.call("act", {"choice_ids": [potion]})["reason"], "reclaim_required")
        key = active["reclaim_key"]
        self.assertEqual(self.call("combat_handoff", dict(reclaim, reclaim_key=key)), yielded)
        self.assertFalse((self.root / "action.json").exists())
        pending = self.call("act", {"choice_ids": [potion], "reclaim_key": key})
        self.assertEqual(pending["action_status"], "pending")
        self.assertEqual(read(self.root / "action.json")["action"], "use_potion")

    def test_flash_can_reclaim_while_waiting_for_settlement(self):
        self.snap["context"]["hp"] = 60
        self.publish()
        grant = self.call("combat_handoff", {"operation": "delegate"})
        ticket = grant["ticket"]
        options = self.call("observe", {"ticket": ticket})["choices"]
        card = next(o["id"] for o in options if o["action"] == "play_card")
        pending = self.call("act", {"ticket": ticket, "choice_ids": [card]})
        self.assertEqual(pending["action_status"], "pending")
        self.assertNotIn("batch", pending)
        command = read(self.root / "action.json")
        reclaim = {"operation": "reclaim", "reclaim_key": grant["reclaim_key"], "observe": True}
        with self.assertRaises(ValueError):
            self.call("combat_handoff", dict(reclaim, observe="true"))
        with self.assertRaises(ValueError):
            self.call("combat_handoff", {"operation": "delegate", "observe": True})
        invalid = self.call("combat_handoff", dict(reclaim, reclaim_key=ticket))
        self.assertEqual(invalid["stop_reason"], "invalid_reclaim_key")
        self.assertNotIn("observation", invalid)
        recovered = self.call("combat_handoff", reclaim)
        observation = recovered.pop("observation")
        self.assertEqual(recovered["stop_reason"], "reclaimed")
        self.assertEqual(observation["request_id"], pending["request_id"])
        self.assertEqual(observation["action_status"], "pending")
        self.assertEqual(self.call("act", {"ticket": ticket, "choice_ids": [card]}), recovered)
        self.assertEqual(read(self.root / "action.json"), command)
        self.ack(command)
        self.snap.update(state_id=self.snap["state_id"] + 1, state=dict(self.hand, hand=[]))
        self.publish()
        ready = self.call("combat_handoff", reclaim)["observation"]
        self.assertEqual(ready["scene"], "combat_hand")
        self.assertEqual(ready["action_status"], "settled")
        self.assertTrue(any(o["action"] == "end_turn" for o in ready["choices"]))

    def test_flash_uses_potion_and_resolves_its_card_selection(self):
        self.snap["context"].update(hp=60, potions=["POTION.BREW"])
        self.hand["options"] = [dict(action="use_potion", option_id=9, name="药水", enabled=True)]
        self.publish()
        lease = CombatLease(self.c, self.snap, "ticket")
        access = CombatAccess(self.c, lease)

        def act(action, next_state):
            ready = access.view()
            choice = next(o["id"] for o in ready["choices"] if o["action"] == action)

            def settle(_):
                cmd = read(self.root / "action.json")
                self.assertEqual(cmd["action"], action)
                self.ack(cmd)
                if action == "use_potion":
                    self.snap["context"]["potions"] = []
                self.snap.update(state_id=self.snap["state_id"] + 1, state=next_state)
                self.publish()

            with patch("automation.time", Clock(settle)):
                return run_act(access, {"choice_ids": [choice]}, 20)

        select = dict(scene="card_selection", attempt_id="a", options=[
            dict(action="select_card", name="弃一张", enabled=True, option_id=8)])
        confirm = dict(select, selected=["copy1"], options=[
            dict(action="confirm_selection", name="确认", enabled=True, option_id=11)])
        opened = act("use_potion", select)
        self.assertEqual(opened["action_status"], "needs_choice")
        self.assertEqual([o["action"] for o in opened["choices"]], ["select_card"])
        self.assertEqual(act("select_card", confirm)["action_status"], "needs_choice")
        self.assertEqual(act("confirm_selection", dict(self.hand, options=[]))["action_status"], "settled")
        self.assertIsNone(lease.reason)
        self.snap.update(state_id=self.snap["state_id"] + 1, state=select)
        self.publish()
        self.assertEqual(access.view()["stop_reason"], "unexpected_scene")

    def test_flash_end_turn_checks_lethal_and_remaining_choices_after_last_card(self):
        log = self.root / "history" / "room" / "a.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        for killed, block, remaining in ((False, 0, None), (False, 8, None), (True, 0, None),
                                         (True, 8, None), (True, 8, "card"), (True, 8, "potion")):
            with self.subTest(killed=killed, block=block, remaining=remaining):
                self.snap["context"]["hp"] = 18
                self.snap["replay"].update(file=str(log), initial_hp=18)
                first = dict(self.hand["hand"][0], energy_cost=1)
                survivor = dict(creature=dict(id=5, name="乙", hp=22), intents=[dict(damage_per_hit=22, hits=1)])
                enemies = [dict(creature=dict(id=4, name="甲", hp=8)), survivor]
                self.snap.update(state_id=self.snap["state_id"] + 1, state=dict(
                    self.hand, energy=1, hand=[first], player=dict(hp=18, block=0), enemies=enemies))
                self.publish()
                access = CombatAccess(self.c, CombatLease(self.c, self.snap, "ticket"))
                ready = access.view()
                self.assertEqual(ready["task_status"], "running")
                self.assertTrue(ready["risk_estimate"]["potentially_lethal"])
                choice = next(option["id"] for option in ready["choices"] if option["action"] == "play_card")
                actions = []

                def settle(_):
                    cmd = read(self.root / "action.json")
                    actions.append(cmd["action"])
                    self.ack(cmd)
                    if cmd["action"] == "play_card":
                        hand = ([dict(first, id="defend", instance="copy2", energy_cost=0, target_ids=[])]
                                if remaining == "card" else [])
                        options = ([dict(action="use_potion", name="药水", enabled=True, option_id=9)]
                                   if remaining == "potion" else [])
                        self.snap["state"].update(hand=hand, options=options, energy=0, player=dict(hp=18, block=block),
                                                  enemies=[survivor] if killed else enemies)
                    else:
                        self.snap["state"]["turn"] += 1
                    self.snap["state_id"] += 1
                    self.publish()

                with patch("automation.time", Clock(settle)):
                    result = run_act(access, {"choice_ids": [choice], "end_turn": True}, 20)
                self.assertEqual(result["batch"]["settled"], 1)
                if remaining == "card":
                    self.assertEqual(actions, ["play_card"])
                    self.assertEqual(result["batch"]["reason"], "enemy_died")
                elif block:
                    self.assertEqual(actions, ["play_card", "end_turn"])
                    self.assertEqual(result["batch"]["end_turn"], "settled")
                else:
                    self.assertEqual(actions, ["play_card"])
                    self.assertEqual(result["stop_reason"], "visible_lethal")

    def test_flash_thresholds_use_losses_and_actual_turns(self):
        cases = (
            ("turn_hp_loss", 60, [(1, 50)]),
            ("room_hp_loss", 60, [(1, 53), (2, 53), (2, 46), (3, 46), (3, 40)]),
            ("turn_limit", 60, [(6, 60), (7, 60)]),
            ("low_hp", 18, [(1, 12)]),
        )
        for reason, hp, samples in cases:
            with self.subTest(reason=reason):
                self.snap["state_id"] += 1
                self.snap["state"]["turn"] = 1
                self.snap["context"]["hp"] = hp
                self.snap["replay"]["initial_hp"] = hp
                self.publish()
                lease = CombatLease(self.c, self.snap, "ticket")
                self.assertEqual(lease.check(self.c.view())["task_status"], "running")
                for turn, current_hp in samples:
                    self.assertIsNone(lease.reason)
                    self.snap["state_id"] += 1
                    self.snap["state"]["turn"] = turn
                    self.snap["context"]["hp"] = current_hp
                    self.publish()
                    result = lease.check(self.c.view())
                self.assertEqual(result["stop_reason"], reason)

    def test_flash_room_journal_catches_damage_hidden_by_healing(self):
        file = self.root / "history" / "room" / "a.jsonl"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"")
        self.snap["replay"].update(file=str(file), initial_hp=60)
        self.snap["context"]["hp"] = 60
        self.publish()
        lease = CombatLease(self.c, self.snap, "ticket")
        self.assertEqual(lease.check(self.c.view())["task_status"], "running")
        lost = dict(self.snap, state_id=2, state=dict(self.hand, scene="combat_waiting"), context=dict(self.snap["context"], hp=50))
        self.snap["state_id"] = 3
        with file.open("w", encoding="utf-8") as stream:
            for snap in (lost, self.snap):
                stream.write(json.dumps({"kind": "snapshot", "data": snap}) + "\n")
        self.publish()
        result = lease.check(self.c.view())
        self.assertEqual((result["stop_reason"], result["hp"], result["room_loss"]), ("turn_hp_loss", 60, 10))

    def test_handoff_credentials_reset_on_new_run_menu_and_task_rebind(self):
        self.snap["context"]["hp"] = 60
        self.publish()
        grant = self.call("combat_handoff", {"operation": "delegate"})
        ticket, key = grant["ticket"], grant["reclaim_key"]

        # Transient offline in the same run must not clear reclaim_key or active lease.
        write(self.root / "heartbeat.json", {"session_id": "s", "time": 0, "probe": self.c.epoch})
        self.assertEqual(self.call("act", {"choice_ids": ["x"]})["reason"], "combat_agent_controls_room")
        self.publish()
        self.assertEqual(self.call("combat_handoff", {"operation": "reclaim", "reclaim_key": key})["stop_reason"], "reclaimed")
        self.assertEqual(self.call("act", {"choice_ids": ["x"]})["stop_reason"], "invalid_reclaim_key")

        # 1) Starting a new run (run_id changed) clears stale credentials without restarting MCP.
        self.snap["state_id"] += 1
        self.snap["context"]["run_id"] = "r2"
        self.snap["state"]["attempt_id"] = "a2"
        self.snap["replay"]["attempt_id"] = "a2"
        self.publish()
        fresh = self.call("observe", {})
        self.assertEqual(fresh["task_status"], "running")
        self.assertEqual(self.call("observe", {"ticket": ticket})["stop_reason"], "invalid_ticket")
        grant2 = self.call("combat_handoff", {"operation": "delegate"})
        self.assertEqual(grant2["task_status"], "delegated")
        key2 = grant2["reclaim_key"]

        # 2) Finishing a run and returning to main_menu resets task id and clears reclaim_key.
        self.snap["state_id"] += 1
        self.snap["state"] = {"scene": "victory", "attempt_id": "a2"}
        self.publish()
        self.assertEqual(self.call("observe", {})["task_status"], "stopped")
        self.assertEqual(self.call("act", {"choice_ids": ["x"]})["reason"], "combat_agent_controls_room")
        self.snap["state_id"] += 1
        self.snap["context"] = None
        self.snap["replay"] = None
        self.snap["state"] = {"scene": "main_menu", "attempt_id": "menu",
                              "options": [{"action": "singleplayer", "option_id": 1, "name": "单人游戏", "enabled": True}]}
        self.publish()
        menu = self.call("observe", {})
        self.assertEqual(menu["task_status"], "running")
        self.assertEqual(self.call("combat_handoff", {"operation": "reclaim", "reclaim_key": key2})["stop_reason"], "no_delegation")
        pending = self.call("act", {"choice_ids": [menu["choices"][0]["id"]]})
        self.assertEqual(pending["action_status"], "pending")

        # 3) Player-side task.py resume/start (new ledger task id) clears reclaim_key mid-run.
        self.snap = {"bridge_version": 4, "session_id": "s", "state_id": self.snap["state_id"] + 1,
                     "state": dict(self.hand, attempt_id="a3"),
                     "context": {"run_id": "r3", "act": 0, "floor": 1, "coord": "(0,0)", "position": {"col": 0, "row": 0},
                                 "room": "CombatRoom", "hp": 60, "gold": 99, "deck": [], "potions": [], "relics": []},
                     "replay": {"attempt_id": "a3", "can_restart": True, "initial_hp": 60}}
        self.publish()
        write(self.c.file, {"id": "manual-reset-1", "session": "s", "run": "r3"})
        self.assertEqual(self.call("observe", {})["task_status"], "running")
        grant3 = self.call("combat_handoff", {"operation": "delegate"})
        self.assertEqual(grant3["task_status"], "delegated")
        write(self.c.file, {"id": "manual-reset-2", "session": "s", "run": "r3"})
        obs3 = self.call("observe", {})
        self.assertEqual(obs3["task_status"], "running")
        end_turn_id = next(o["id"] for o in obs3["choices"] if o["action"] == "end_turn")
        self.assertEqual(self.call("act", {"choice_ids": [end_turn_id]})["action_status"], "pending")

    def test_auto_rewards_skips_full_potions_and_card_skip_without_reopening(self):
        fork = [dict(action="choose_map_node", option_id=20 + i, coord={"col": i, "row": 2}) for i in (0, 1)]
        disabled_potion = dict(action="claim_reward", type="PotionReward", enabled=False, option_id=5)
        enabled_potion = dict(action="claim_reward", type="PotionReward", enabled=True, option_id=5)
        card_reward = dict(action="claim_reward", type="CardReward", enabled=True, option_id=6)
        self.snap["context"].update(deck=[dict(instance="c1", id="CARD.A", name="打击", level=0)])
        # 1) Picking a card returns to rewards with only a disabled full-slot potion -> auto proceed.
        self.snap["state"] = dict(scene="card_reward", attempt_id="a", options=[
            dict(action="choose_card", name="猛击", card_id="CARD.B", enabled=True, option_id=10),
            dict(action="choose_alternative", name="跳过", enabled=True, option_id=11),
        ])
        self.publish()
        pick = next(o["id"] for o in self.call("observe")["choices"] if o["action"] == "choose_card")
        actions = []

        def settle_pick(_):
            cmd = read(self.root / "action.json")
            actions.append(cmd["action"])
            self.ack(cmd)
            self.snap["state_id"] += 1
            if cmd["action"] == "choose_card":
                self.snap["context"]["deck"].append(dict(instance="c2", id="CARD.B", name="猛击", level=0))
                self.snap["state"] = dict(scene="rewards", attempt_id="a", can_proceed=True, proceed_id=8,
                                          proceed_is_skip=True, options=[disabled_potion])
            else:
                self.snap["state"] = dict(scene="map", attempt_id=None, options=fork)
                self.snap["replay"] = None
            self.publish()

        res = self.call("act", {"choice_ids": [pick]}, Clock(settle_pick))
        self.assertEqual(actions, ["choose_card", "proceed"])
        self.assertEqual(res["scene"], "map")

        # 2) Skipping card_reward returns to rewards with same CardReward: must NOT reopen it;
        # auto-proceeds when no other claimable reward exists, stops when a claimable potion remains.
        for has_potion in (False, True):
            with self.subTest(has_potion=has_potion):
                self.snap["state_id"] += 1
                self.snap["replay"] = dict(can_restart=True, attempt_id="a")
                self.snap["state"] = dict(scene="card_reward", attempt_id="a", options=[
                    dict(action="choose_card", name="猛击", card_id="CARD.B", enabled=True, option_id=10),
                    dict(action="choose_alternative", name="跳过", enabled=True, option_id=11),
                ])
                self.publish()
                skip = next(o["id"] for o in self.call("observe")["choices"] if o["action"] == "choose_alternative")
                seen = []

                def settle_skip(_):
                    cmd = read(self.root / "action.json")
                    seen.append(cmd["action"])
                    self.ack(cmd)
                    self.snap["state_id"] += 1
                    if cmd["action"] == "choose_alternative":
                        opts = [card_reward, enabled_potion] if has_potion else [card_reward, disabled_potion]
                        self.snap["state"] = dict(scene="rewards", attempt_id="a", can_proceed=True, proceed_id=8,
                                                  proceed_is_skip=True, options=opts)
                    else:
                        self.snap["state"] = dict(scene="map", attempt_id=None, options=fork)
                        self.snap["replay"] = None
                    self.publish()

                out = self.call("act", {"choice_ids": [skip]}, Clock(settle_skip))
                self.assertEqual(seen, ["choose_alternative"] if has_potion else ["choose_alternative", "proceed"])
                self.assertEqual(out["scene"], "rewards" if has_potion else "map")

    def test_auto_confirm_single_selections_in_rest_shop_and_combat(self):
        fork = [dict(action="choose_map_node", option_id=20 + i, coord={"col": i, "row": 2}) for i in (0, 1)]
        # 1) Rest upgrade -> auto confirm_upgrade -> rest_site proceed -> map.
        self.snap["replay"] = None
        self.snap["context"].update(room="RestSiteRoom", deck=[dict(instance="u1", id="CARD.A", name="打击", level=0)])
        self.snap["state"] = dict(scene="rest_upgrade", attempt_id=None, options=[
            dict(action="choose_upgrade", name="打击", instance="u1", enabled=True, option_id=1)])
        self.publish()
        up_id = self.call("observe")["choices"][0]["id"]
        seen = []

        def settle_upgrade(_):
            cmd = read(self.root / "action.json")
            seen.append(cmd["action"])
            self.ack(cmd)
            self.snap["state_id"] += 1
            if cmd["action"] == "choose_upgrade":
                self.snap["state"] = dict(scene="rest_upgrade", attempt_id=None, options=[
                    dict(action="confirm_upgrade", name="确认升级", enabled=True, option_id=2)])
            elif cmd["action"] == "confirm_upgrade":
                self.snap["context"]["deck"][0]["level"] = 1
                self.snap["state"] = dict(scene="rest_site", attempt_id=None, options=[
                    dict(action="proceed", name="继续", enabled=True, option_id=3)])
            else:
                self.snap["state"] = dict(scene="map", attempt_id=None, options=fork)
            self.publish()

        res = self.call("act", {"choice_ids": [up_id]}, Clock(settle_upgrade))
        self.assertEqual(seen, ["choose_upgrade", "confirm_upgrade", "proceed"])
        self.assertEqual(res["scene"], "map")

        # 2) Combat card_selection with min==max==1 auto-confirms (both main & Flash); min=1,max=2 does not.
        for max_sel in (1, 2):
            with self.subTest(max_sel=max_sel):
                write(self.c.file, self.task)
                self.snap["context"].update(room="CombatRoom", hp=60)
                self.snap["replay"] = dict(can_restart=True, attempt_id="a", initial_hp=60)
                self.snap["state_id"] += 1
                self.snap["state"] = self.hand
                self.publish()
                _, play = self.submit("play_card")
                self.ack(play)
                self.snap["state_id"] += 1
                select_opts = [dict(action="select_card", name="防御", instance="d1", enabled=True, option_id=7)]
                self.snap["state"] = dict(scene="card_selection", attempt_id="a", min=1, max=max_sel,
                                          selected=[], options=select_opts)
                self.publish()
                sel_id = self.call("observe")["choices"][0]["id"]
                combat_seen = []

                def settle_sel(_):
                    cmd = read(self.root / "action.json")
                    combat_seen.append(cmd["action"])
                    self.ack(cmd)
                    self.snap["state_id"] += 1
                    if cmd["action"] == "select_card":
                        self.snap["state"] = dict(scene="card_selection", attempt_id="a", min=1, max=max_sel,
                                                  selected=["d1"], options=[
                                                      *select_opts,
                                                      dict(action="confirm_selection", name="确认选择", enabled=True, option_id=8),
                                                  ])
                    else:
                        self.snap["state"] = dict(self.hand, hand=[])
                    self.publish()

                out = self.call("act", {"choice_ids": [sel_id]}, Clock(settle_sel))
                self.assertEqual(combat_seen, ["select_card", "confirm_selection"] if max_sel == 1 else ["select_card"])
                self.assertEqual(out["scene"], "combat_hand" if max_sel == 1 else "card_selection")

    def test_auto_advances_single_map_node_and_event_dialogue_and_proceed(self):
        self.snap["replay"] = None
        self.snap["context"].update(room="EventRoom", floor=1)
        self.snap["state"] = dict(scene="event_choice", attempt_id=None, options=[
            dict(action="choose_event_option", name="拿遗物", is_proceed=False, enabled=True, option_id=1),
            dict(action="choose_event_option", name="离开", is_proceed=False, enabled=True, option_id=2),
        ])
        self.publish()
        pick = self.call("observe")["choices"][0]["id"]
        next_coord = {"col": 2, "row": 2}
        fork = [dict(action="choose_map_node", option_id=30 + i, coord={"col": i, "row": 3}) for i in (0, 1)]
        seen = []

        def settle(_):
            cmd = read(self.root / "action.json")
            seen.append(cmd["action"])
            self.ack(cmd)
            self.snap["state_id"] += 1
            step = len(seen)
            if step == 1:
                self.snap["state"] = dict(scene="event_choice", attempt_id=None, dialogue_text="line1",
                                          options=[dict(action="advance_dialogue", enabled=True, option_id=3)])
            elif step == 2:
                self.snap["state"] = dict(scene="event_choice", attempt_id=None,
                                          options=[dict(action="choose_event_option", title="继续", is_proceed=True,
                                                        enabled=True, option_id=4)])
            elif step == 3:
                self.snap["state"] = dict(scene="map", attempt_id=None,
                                          options=[dict(action="choose_map_node", coord=next_coord, type="Event", option_id=5)])
            else:
                self.snap["context"].update(floor=2, position=next_coord)
                self.snap["state"] = dict(scene="event_choice", attempt_id=None,
                                          options=[dict(action="choose_event_option", title="唯一非继续", is_proceed=False,
                                                        enabled=True, option_id=6)])
            self.publish()

        res = self.call("act", {"choice_ids": [pick]}, Clock(settle))
        self.assertEqual(seen, ["choose_event_option", "advance_dialogue", "choose_event_option", "choose_map_node"])
        self.assertEqual(res["scene"], "event_choice")
        self.assertEqual(res["choices"][0]["title"], "唯一非继续")

    def test_auto_shop_open_and_close_flow(self):
        shop_coord = {"col": 1, "row": 2}
        fork = [dict(action="choose_map_node", option_id=30 + i, coord={"col": i, "row": 3}) for i in (0, 1)]
        self.snap["replay"] = None
        self.snap["context"].update(room="Map", floor=1, gold=100, relics=[])
        self.snap["state"] = dict(scene="map", attempt_id=None, options=[
            dict(action="choose_map_node", coord=shop_coord, type="Shop", option_id=1),
            dict(action="choose_map_node", coord={"col": 2, "row": 2}, type="Monster", option_id=2),
        ])
        self.publish()
        enter = self.call("observe")["choices"][0]["id"]
        open_seen = []

        def settle_enter(_):
            cmd = read(self.root / "action.json")
            open_seen.append(cmd["action"])
            self.ack(cmd)
            self.snap["state_id"] += 1
            if cmd["action"] == "choose_map_node":
                self.snap["context"].update(room="MerchantRoom", floor=2, position=shop_coord)
                self.snap["state"] = dict(scene="shop", attempt_id=None, options=[
                    dict(action="open_shop", name="查看商品", enabled=True, option_id=3),
                    dict(action="proceed", name="继续", enabled=True, option_id=4),
                ])
            else:
                self.snap["state"] = dict(scene="shop_inventory", attempt_id=None, options=[
                    dict(action="buy", type="relic", name="锚", item_id="R1", price=100, enabled=True, option_id=5),
                    dict(action="close_shop", name="收起货架", enabled=True, option_id=6),
                ])
            self.publish()

        browsing = self.call("act", {"choice_ids": [enter]}, Clock(settle_enter))
        self.assertEqual(open_seen, ["choose_map_node", "open_shop"])
        self.assertEqual(browsing["scene"], "shop_inventory")

        # Buying the last affordable item leaves only close_shop -> auto close_shop -> auto proceed -> map.
        buy_id = next(o["id"] for o in browsing["choices"] if o["action"] == "buy")
        leave_seen = []

        def settle_buy(_):
            cmd = read(self.root / "action.json")
            leave_seen.append(cmd["action"])
            self.ack(cmd)
            self.snap["state_id"] += 1
            if cmd["action"] == "buy":
                self.snap["context"].update(gold=0, relics=["R1"])
                self.snap["state"] = dict(scene="shop_inventory", attempt_id=None, options=[
                    dict(action="close_shop", name="收起货架", enabled=True, option_id=6),
                ])
            elif cmd["action"] == "close_shop":
                self.snap["state"] = dict(scene="shop", attempt_id=None, options=[
                    dict(action="open_shop", name="查看商品", enabled=True, option_id=3),
                    dict(action="proceed", name="继续", enabled=True, option_id=4),
                ])
            else:
                self.snap["state"] = dict(scene="map", attempt_id=None, options=fork)
            self.publish()

        left = self.call("act", {"choice_ids": [buy_id]}, Clock(settle_buy))
        self.assertEqual(leave_seen, ["buy", "close_shop", "proceed"])
        self.assertEqual(left["scene"], "map")

    def test_compact_payload_slimming_and_star_cost_fix(self):
        # 1) Non-combat strips deck.instance; map omits unchanged nodes on same act & strips duplicate view.context fields.
        deck = [dict(instance="id1", id="CARD.A", name="打击", level=0)]
        nodes = [{"coord": {"col": 0, "row": 1}, "type": "Monster", "children": []}]
        fork = [dict(action="choose_map_node", option_id=10 + i, coord={"col": i, "row": 1}) for i in (0, 1)]
        self.snap["replay"] = None
        self.snap["context"].update(room="EventRoom", deck=deck, relics=["RELIC.BURNING_BLOOD"])
        self.snap["state"] = dict(scene="map", attempt_id=None, act=1, nodes=nodes, options=fork,
                                  context=dict(character="铁甲战士", max_hp=80, hp=80, gold=99, deck=["打击"], relics=["燃烧之血"], potions=[]))
        self.publish()
        first_map = self.call("observe")
        self.assertNotIn("instance", first_map["context"]["deck"][0])
        self.assertIn("nodes", first_map["view"])
        self.assertEqual(first_map["view"]["context"], {"character": "铁甲战士", "max_hp": 80})

        # Enter event then proceed back to same-act map -> nodes omitted; act change -> nodes resent.
        pick = first_map["choices"][0]["id"]
        def settle_to_map(act_num):
            def _settle(_):
                cmd = read(self.root / "action.json")
                self.ack(cmd)
                self.snap["state_id"] += 1
                if cmd["action"] == "choose_map_node":
                    self.snap["context"].update(floor=self.snap["context"]["floor"] + 1, position={"col": 0, "row": 1})
                    self.snap["state"] = dict(scene="event_choice", attempt_id=None, options=[
                        dict(action="choose_event_option", title="继续", is_proceed=True, enabled=True, option_id=99)])
                else:
                    self.snap["state"] = dict(scene="map", attempt_id=None, act=act_num, nodes=nodes, options=fork)
                self.publish()
            return _settle
        second_map = self.call("act", {"choice_ids": [pick]}, Clock(settle_to_map(1)))
        self.assertEqual(second_map["scene"], "map")
        self.assertNotIn("nodes", second_map["view"])
        self.assertTrue(second_map["view"]["map_unchanged"])

        pick2 = second_map["choices"][0]["id"]
        act2_map = self.call("act", {"choice_ids": [pick2]}, Clock(settle_to_map(2)))
        self.assertEqual(act2_map["view"]["nodes"], nodes)

        # 2) Combat: first frame includes deck & relic descriptions; second omits unchanged deck and slims relics;
        # deck change resends deck; star_cost=-1 omitted while star_cost=2 shown; Flash gets its own fresh cache.
        relics = [
            dict(id="RELIC.BURNING_BLOOD", name="燃烧之血", description="回6血", counter=None, stack_count=None, used_up=False, melted=False),
            dict(id="RELIC.HAPPY_FLOWER", name="开心小花", description="每3回合+1费", counter=2, stack_count=None, used_up=False, melted=False),
            dict(id="RELIC.TAIL", name="尾巴", description="复活", counter=None, stack_count=None, used_up=True, melted=False),
        ]
        card0 = dict(self.hand["hand"][0], energy_cost=1, star_cost=-1)
        card1 = dict(self.hand["hand"][0], instance="copy2", slot=1, name="星爆", energy_cost=1, star_cost=2)
        self.snap["context"].update(room="CombatRoom", floor=4, hp=60, deck=deck)
        self.snap["replay"] = dict(can_restart=True, attempt_id="a", initial_hp=60)
        self.snap["state_id"] += 1
        self.snap["state"] = dict(self.hand, hand=[card0, card1], relics=relics)
        self.publish()
        c1 = self.call("observe")
        names = [o["name"] for o in c1["choices"] if o["action"] == "play_card"]
        self.assertEqual(names, ["打击 · 1 费 → 甲", "星爆 · 1 费 · 2 星 → 甲"])
        self.assertNotIn("star_cost", c1["view"]["hand"][0])
        self.assertEqual(c1["view"]["hand"][1]["star_cost"], 2)
        self.assertIn("deck", c1["context"])
        self.assertEqual(c1["view"]["relics"][0]["description"], "回6血")

        # Play card0 -> next frame in same combat omits unchanged deck and slims relics.
        play0 = next(o["id"] for o in c1["choices"] if o["action"] == "play_card")
        def settle_play(_):
            cmd = read(self.root / "action.json")
            self.ack(cmd)
            self.snap["state_id"] += 1
            self.snap["state"] = dict(self.snap["state"], hand=[dict(card1, slot=0)])
            self.publish()
        c2 = self.call("act", {"choice_ids": [play0]}, Clock(settle_play))
        self.assertNotIn("deck", c2["context"])
        self.assertEqual(c2["view"]["relics"], [
            {"id": "RELIC.BURNING_BLOOD", "name": "燃烧之血"},
            {"id": "RELIC.HAPPY_FLOWER", "name": "开心小花", "counter": 2},
            {"id": "RELIC.TAIL", "name": "尾巴", "used_up": True},
        ])
        # Deck mutation mid-combat resends context.deck (still without instance).
        play1 = next(o["id"] for o in c2["choices"] if o["action"] == "play_card")
        def settle_deck_change(_):
            cmd = read(self.root / "action.json")
            self.ack(cmd)
            self.snap["state_id"] += 1
            self.snap["context"]["deck"] = [*deck, dict(instance="id2", id="CARD.B", name="新牌", level=0)]
            self.snap["state"] = dict(self.snap["state"], hand=[])
            self.publish()
        c3 = self.call("act", {"choice_ids": [play1]}, Clock(settle_deck_change))
        self.assertEqual(len(c3["context"]["deck"]), 2)
        self.assertNotIn("instance", c3["context"]["deck"][1])
        # detail=full still returns full relic descriptions and deck with instance.
        full = self.call("observe", {"detail": "full"})
        self.assertIn("description", full["view"]["relics"][0])
        self.assertIn("instance", full["context"]["deck"][0])

        # Flash delegation starts with a fresh view cache and receives full relics & deck on first observe.
        grant = self.call("combat_handoff", {"operation": "delegate"})
        f1 = self.call("observe", {"ticket": grant["ticket"]})
        self.assertIn("deck", f1["context"])
        self.assertEqual(f1["view"]["relics"][0]["description"], "回6血")

    def test_stability_fixes_dollys_mirror_permission_retry_and_relic_counter_stale(self):
        # 1) Dolly's Mirror copy (len increases, original instance kept) settles confirm_removal.
        old_deck = [dict(instance="a", level=0), dict(instance="b", level=0)]
        old = dict(self.snap, context=dict(self.snap["context"], deck=old_deck), state={"scene": "shop_removal"})
        p = dict(before=old, item={}, selected_instance="b", command={"action": "confirm_removal"})
        copied = dict(self.snap, state_id=2, state={"scene": "shop_inventory"},
                      context=dict(self.snap["context"], deck=[*old_deck, dict(instance="b2", level=0)]))
        self.assertTrue(settled(p, copied))

        # 2) paused + settlement_unknown includes pending request_id.
        _, cmd = self.submit("play_card")
        task = read(self.c.file)
        task["pending"]["time"] -= 40
        write(self.c.file, task)
        paused = self.c.view()
        self.assertEqual((paused["task_status"], paused["action_status"], paused["request_id"]),
                         ("paused", "unknown", cmd["request_id"]))

        # 3) read() retries transient PermissionError.
        target = self.root / "retry.json"
        write(target, {"ok": 1})
        orig_read_text = Path.read_text
        calls = {"n": 0}
        def flaky_read(self_path, *args, **kwargs):
            if self_path == target and calls["n"] < 2:
                calls["n"] += 1
                raise PermissionError("locked")
            return orig_read_text(self_path, *args, **kwargs)
        with patch.object(Path, "read_text", flaky_read), patch("controller.time.sleep"):
            self.assertEqual(read(target), {"ok": 1})
        self.assertEqual(calls["n"], 2)

        # 4) Relic counter-only async refresh (e.g. HAPPY_FLOWER 3 -> 0) does not invalidate combat choices.
        write(self.c.file, self.task)
        self.snap["state_id"] += 1
        self.snap["state"] = dict(self.hand, relics=[dict(id="RELIC.HAPPY_FLOWER", name="开心小花", counter=3)])
        self.publish()
        ready = self.call("observe")
        play_id = next(o["id"] for o in ready["choices"] if o["action"] == "play_card")
        # Simulate HAPPY_FLOWER counter dropping 3 -> 0 asynchronously before act arrives.
        self.snap["state_id"] += 1
        self.snap["state"]["relics"][0]["counter"] = 0
        self.publish()
        def settle_after_refresh(_):
            cmd2 = read(self.root / "action.json")
            self.assertEqual(cmd2["state_id"], self.snap["state_id"])
            self.ack(cmd2)
            self.snap["state_id"] += 1
            self.snap["state"] = dict(self.snap["state"], hand=[])
            self.publish()
        done = self.call("act", {"choice_ids": [play_id]}, Clock(settle_after_refresh))
        self.assertEqual(done["action_status"], "settled")

    def test_combat_plan_select_slots_resolves_exhaust_discard_and_guards(self):
        log = self.root / "history" / "room" / "a.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        self.snap["replay"]["file"] = str(log)
        self.snap["context"]["hp"] = 60
        self.snap["replay"]["initial_hp"] = 60

        def make_hand():
            return [
                dict(slot=0, id="CARD.BRAND", instance="i0", name="烙印", energy_cost=0, playable=True, target_ids=[]),
                dict(slot=1, id="CARD.DEFEND", instance="i1", name="防御", energy_cost=1, playable=True, target_ids=[]),
                dict(slot=2, id="CARD.STRIKE", instance="i2", name="打击", energy_cost=1, playable=True, target_ids=[4]),
                dict(slot=3, id="CARD.BURN", instance="i3", name="灼伤", energy_cost=1, playable=False, target_ids=[]),
            ]

        # 1) Exhaust hand card (select_slots=[3]) via Brand, confirm, then play Strike + end_turn in one call.
        self.snap["state_id"] += 1
        self.snap["state"] = dict(self.hand, energy=2, hand=make_hand())
        self.publish()
        ready = self.call("observe")
        cid = ready["combat_id"]
        # Validation rejects self-selection, duplicates, and selecting a previously played slot.
        for bad_plays in (
            [{"slot": 0, "select_slots": [0]}],
            [{"slot": 0, "select_slots": [1, 1]}],
            [{"slot": 1}, {"slot": 0, "select_slots": [1]}],
        ):
            with self.assertRaises(ValueError):
                self.call("act", {"combat_plan": {"combat_id": cid, "plays": bad_plays}})

        actions = []
        def settle_combo(_):
            cmd = read(self.root / "action.json")
            actions.append((cmd["action"], cmd.get("slot"), cmd.get("option_id")))
            self.ack(cmd)
            self.snap["state_id"] += 1
            if cmd["action"] == "play_card" and cmd["card_id"] == "CARD.BRAND":
                self.snap["state"] = dict(scene="card_selection", attempt_id="a", min=1, max=1, selected=[], options=[
                    dict(action="select_card", name="防御", instance="i1", enabled=True, option_id=101),
                    dict(action="select_card", name="打击", instance="i2", enabled=True, option_id=102),
                    dict(action="select_card", name="灼伤", instance="i3", enabled=True, option_id=103),
                ])
            elif cmd["action"] == "select_card":
                self.snap["state"] = dict(self.snap["state"], selected=["i3"], options=[
                    *self.snap["state"]["options"],
                    dict(action="confirm_selection", name="确认选择", enabled=True, option_id=199),
                ])
            elif cmd["action"] == "confirm_selection":
                self.snap["state"] = dict(self.hand, energy=2, hand=[
                    dict(make_hand()[1], slot=0), dict(make_hand()[2], slot=1),
                ])
            elif cmd["action"] == "play_card":
                self.snap["state"] = dict(self.hand, energy=1, hand=[dict(make_hand()[1], slot=0)])
            elif cmd["action"] == "end_turn":
                self.snap["state"] = dict(self.hand, turn=2, energy=3, hand=[])
            self.publish()

        plan = {"combat_id": cid, "plays": [{"slot": 0, "select_slots": [3]}, {"slot": 2, "target_id": 4}]}
        res = self.call("act", {"combat_plan": plan, "end_turn": True}, Clock(settle_combo))
        self.assertEqual([a[0] for a in actions], ["play_card", "select_card", "confirm_selection", "play_card", "end_turn"])
        self.assertEqual(actions[1][2], 103)
        self.assertEqual(res["batch"], {"settled": 2, "reason": "completed", "end_turn": "settled"})
        self.assertEqual(res["view"]["turn"], 2)

        # 2) Burning Pact (exhaust + draw) completes selection then stops on cards_drawn so model sees drawn cards.
        log.write_bytes(b"")
        self.snap["state_id"] += 1
        self.snap["state"] = dict(self.hand, energy=2, hand=make_hand())
        self.publish()
        cid2 = self.call("observe")["combat_id"]
        def settle_draw(_):
            cmd = read(self.root / "action.json")
            self.ack(cmd)
            self.snap["state_id"] += 1
            if cmd["action"] == "play_card":
                self.snap["state"] = dict(scene="card_selection", attempt_id="a", min=1, max=1, selected=[], options=[
                    dict(action="select_card", name="灼伤", instance="i3", enabled=True, option_id=103),
                ])
            elif cmd["action"] == "select_card":
                log.write_text('{"kind":"combat_event","data":{"type":"CardDrawnEntry"}}\n', encoding="utf-8")
                self.snap["state"] = dict(self.hand, energy=1, hand=[
                    dict(make_hand()[1], slot=0), dict(make_hand()[2], slot=1),
                    dict(slot=2, id="CARD.NEW", instance="i9", name="抽到的牌", energy_cost=0, playable=True, target_ids=[]),
                ])
            self.publish()
        res_draw = self.call("act", {"combat_plan": {"combat_id": cid2, "plays": [
            {"slot": 0, "select_slots": [3]}, {"slot": 2, "target_id": 4}]}}, Clock(settle_draw))
        self.assertEqual(res_draw["batch"], {"settled": 1, "reason": "cards_drawn"})
        self.assertEqual(res_draw["scene"], "combat_hand")

        # 3) Unmatched selection (e.g. discard-pile modal) gracefully stops at card_selection for model takeover;
        # and a play with select_slots that doesn't open selection stops with selection_not_opened.
        log.write_bytes(b"")
        self.snap["state_id"] += 1
        self.snap["state"] = dict(self.hand, energy=2, hand=make_hand())
        self.publish()
        cid3 = self.call("observe")["combat_id"]
        def settle_unmatched(_):
            cmd = read(self.root / "action.json")
            self.ack(cmd)
            self.snap["state_id"] += 1
            self.snap["state"] = dict(scene="card_selection", attempt_id="a", min=1, max=1, selected=[], options=[
                dict(action="select_card", name="弃牌堆牌", instance="other", enabled=True, option_id=201),
            ])
            self.publish()
        res_unmatched = self.call("act", {"combat_plan": {"combat_id": cid3, "plays": [
            {"slot": 0, "select_slots": [3]}]}}, Clock(settle_unmatched))
        self.assertEqual(res_unmatched["scene"], "card_selection")
        self.assertEqual(res_unmatched["batch"], {"settled": 0, "reason": "needs_choice"})

        # Clear parent/pending and verify selection_not_opened + Flash subagent support.
        write(self.c.file, self.task)
        self.snap["state_id"] += 1
        self.snap["state"] = dict(self.hand, energy=2, hand=make_hand())
        self.publish()
        grant = self.call("combat_handoff", {"operation": "delegate"})
        flash_cid = self.call("observe", {"ticket": grant["ticket"]})["combat_id"]
        def settle_no_modal(_):
            cmd = read(self.root / "action.json")
            self.ack(cmd)
            self.snap["state_id"] += 1
            self.snap["state"] = dict(self.hand, energy=2, hand=[dict(c, slot=i) for i, c in enumerate(make_hand()[1:])])
            self.publish()
        res_no_modal = self.call("act", {"ticket": grant["ticket"], "combat_plan": {
            "combat_id": flash_cid, "plays": [{"slot": 0, "select_slots": [3]}, {"slot": 2, "target_id": 4}]}}, Clock(settle_no_modal))
        self.assertEqual(res_no_modal["batch"], {"settled": 1, "reason": "selection_not_opened"})

if __name__ == "__main__":
    unittest.main()
