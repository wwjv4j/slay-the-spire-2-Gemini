import argparse
import json
import sys
import time

from controller import Lock, read, uid, write
from server import FOLDER


def main():
    parser = argparse.ArgumentParser(description="管理 HelloSpire 单人任务")
    parser.add_argument("operation", choices=["start", "status", "stop", "pause", "resume", "resolve", "release"])
    parser.add_argument("--request", help="玩家已核对的未知请求编号")
    parser.add_argument("--outcome", choices=["executed", "rejected"])
    args = parser.parse_args()
    control = FOLDER / "control"
    ledger = control / "ledger.json"
    pause = control / "pause.json"
    if args.operation == "pause":
        write(pause, {"reason": "player_pause"})
        return
    lock = Lock(control / "update.lock")
    try:
        task = read(ledger, {})
        p = task.get("pending")
        if args.operation == "status":
            print(json.dumps(task, indent=2, ensure_ascii=False))
            return
        if args.operation == "stop":
            write(pause, {"reason": "task_stopped"})
            task["stop"] = "player_stop"
            write(ledger, task)
            return
        if args.operation == "resolve":
            if not p or p["command"]["request_id"] != args.request or not args.outcome or time.time() - p["time"] <= 30:
                parser.error("请核对原请求，超过结算上限后指定 --request 和 --outcome")
            if args.outcome == "rejected" and p["command"]["action"] == "restart_room":
                from scenes import room
                task["room_uses"][str(room(p["before"]))] -= 1
            task.update(pending=None, reason="player_review", last={"choice": p["choice"], "request_id": args.request,
                                                                    "action_status": args.outcome})
        elif p or (task.get("parent") and args.operation != "resume"):
            parser.error("有未结算请求，请先 observe 对账")
        elif args.operation == "start":
            task = dict(id=uid(), room_uses=task.get("room_uses", {}))
            pause.unlink(missing_ok=True)
        elif args.operation == "resume":
            if not task or task.get("stop"):
                parser.error("已完成或没有任务，请 start 新任务")
            if task.get("reason") == "run_changed":
                parser.error("已换局，请 start 新任务")
            task.pop("reason", None)
            task.pop("session", None)
            task["id"] = uid()
            pause.unlink(missing_ok=True)
        elif args.operation == "release":
            service = Lock(control / "service.lock")
            try:
                (control / "owner").unlink(missing_ok=True)
                pause.unlink(missing_ok=True)
                task["stop"] = "released"
            finally:
                service.close()
        write(ledger, task)
    finally:
        lock.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as exc:
        sys.exit(str(exc))
