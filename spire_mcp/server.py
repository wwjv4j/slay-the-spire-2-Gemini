"""Local MCP stdio server. Discovery and initialization never open the game bridge."""
import json
import os
import sys
import time
from pathlib import Path

from automation import WAIT_SECONDS, run_act, wait_for_result
from combat_delegate import BATTLE_ARGS, CombatHandoff
from combat_plan import PLAN_SCHEMA, valid_plan
from controller import Controller
from presentation import compact, encode


ROOT = Path(__file__).resolve().parent.parent
FOLDER = Path(os.environ.get("SPIRE_BRIDGE", ROOT / "bridge"))
TICKET = {"type": "string", "minLength": 1, "description": "Flash 使用的本场战斗票据"}
RECLAIM_KEY = {"type": "string", "minLength": 1, "description": "最近一次委派返回的主代理专用密钥，仅由主代理使用"}
YIELD_REASON_LIMIT = 120
OBSERVE_ARGS = {
    "detail": {"type": "string", "enum": ["compact", "full", "history"]},
    "history_attempt": {"type": "integer", "minimum": 0, "description": "0 本次尝试，1 上一次，依次类推"},
    "history_offset": {"type": "integer", "minimum": 0, "description": "上一页返回的 next_offset"},
}
ACT_ARGS = {
    "choice_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1,
                   "description": "复制当前 choices 的 id。一个 ID 提交单个动作，多个 ID 依次出牌。与 combat_plan 二选一"},
    "combat_plan": PLAN_SCHEMA,
    "end_turn": {"type": "boolean", "description": "出牌顺利结算后结束回合。适用于单张牌或批量出牌"},
    "plan": {"type": "string", "maxLength": 600, "description": "SL 时可记录下一次要改变的决策"},
    "auto_rewards": {"type": "boolean", "description": "默认自动执行机械步骤（开箱领奖展开唯一选牌/跳过满药水、单选确认、事件继续/对话、单路地图、商店开货架与离店）。只执行指定动作时传 false"},
    "stop_at": {"type": "array", "items": {"type": "string"}, "description": "到达任一指定场景后即停"},
    "stop_floor": {"type": "integer", "minimum": 0, "description": "到达该楼层或更高后即停"},
}
TOOLS = [
    {"name": "observe", "description": "只读当前局面。full 展开局面，history 按页读房间尝试。Flash 仅传 ticket 读取受限战斗局面。",
     "inputSchema": {"type": "object", "properties": dict(OBSERVE_ARGS, ticket=TICKET), "additionalProperties": False}},
    {"name": "act", "description": "选择当前动作，最多等待 20 秒。Flash 必须带 ticket。主代理首次委派后需先收回，再带 reclaim_key 行动。",
     "inputSchema": {"type": "object", "properties": dict(ACT_ARGS, ticket=TICKET, reclaim_key=RECLAIM_KEY,
                     yield_reason={"type": "string", "maxLength": YIELD_REASON_LIMIT,
                                   "description": "Flash 仅与 ticket 一起提交，停止本次委派并简述原因"}),
                     "additionalProperties": False}},
    {"name": "combat_handoff", "description": "主代理委派普通战斗后直接用 ticket 启动 Flash。Flash 用票据观察战斗。主代理保管 reclaim_key，用于收回及后续委派。",
     "inputSchema": {"type": "object", "properties": {
         "operation": {"type": "string", "enum": ["delegate", "reclaim"]}, "reclaim_key": RECLAIM_KEY,
         "observe": {"type": "boolean", "description": "仅收回时可用。true 会一并返回当前局面和在途动作状态"},
         "auto_rewards": {"type": "boolean", "description": "正常战斗收回并返回局面时默认自动领奖、展开唯一选牌/跳过满药水并推进单路机械步骤。要停在奖励页时传 false"}},
         "required": ["operation"], "additionalProperties": False}},
]


def observe_args(args):
    if args.keys() - OBSERVE_ARGS.keys():
        raise ValueError("无效的观察参数")
    detail = args.get("detail", "compact")
    if detail == "history":
        history = (args.get("history_attempt", 0), args.get("history_offset", 0))
        if all(type(value) is int and value >= 0 for value in history):
            return detail, history
    elif detail in ("compact", "full") and not args.keys() & {"history_attempt", "history_offset"}:
        return detail, None
    raise ValueError("无效的观察参数")


def valid_act(args):
    if args.keys() - ACT_ARGS.keys():
        return False
    plan = args.get("plan")
    if plan is not None and (not isinstance(plan, str) or len(plan) > 600):
        return False
    if type(args.get("auto_rewards", False)) is not bool:
        return False
    scenes = args.get("stop_at", [])
    floor = args.get("stop_floor", 0)
    if not isinstance(scenes, list) or not all(isinstance(s, str) and s for s in scenes) or type(floor) is not int or floor < 0:
        return False
    modes = args.keys() & {"choice_ids", "combat_plan"}
    if len(modes) != 1:
        return False
    if type(args.get("end_turn", False)) is not bool or (args.get("end_turn") and plan is not None):
        return False
    if "combat_plan" in args:
        return plan is None and valid_plan(args["combat_plan"])
    ids = args["choice_ids"]
    return (isinstance(ids, list) and bool(ids) and (len(ids) == 1 or plan is None) and
            all(isinstance(key, str) and key for key in ids) and len(set(ids)) == len(ids))


def tool_response(result):
    return {"content": [{"type": "text", "text": encode(result)}]}


def pop_credential(args, name):
    if name not in args:
        return None
    value = args.pop(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是非空字符串")
    return value


def call(handoff, name, args):
    if not isinstance(args, dict):
        raise ValueError("工具参数必须是对象")
    args = args.copy()
    deadline = time.monotonic() + WAIT_SECONDS
    if name == "combat_handoff":
        reclaim_key = pop_credential(args, "reclaim_key")
        if args == {"operation": "delegate"}:
            return handoff.delegate(reclaim_key)
        observe = args.get("observe", False)
        auto_rewards = args.get("auto_rewards", True)
        if (args.get("operation") == "reclaim" and args.keys() <= {"operation", "observe", "auto_rewards"} and
                reclaim_key is not None and type(observe) is bool and type(auto_rewards) is bool):
            return handoff.reclaim(reclaim_key, observe=observe, auto_rewards=auto_rewards, deadline=deadline)
        raise ValueError("无效的战斗交接参数")
    if name not in {"observe", "act"}:
        raise ValueError("无效的工具名或参数")
    ticket = pop_credential(args, "ticket")
    if ticket is not None:
        if name == "observe":
            valid = not args
        elif "yield_reason" in args:
            reason = args["yield_reason"]
            valid = args.keys() == {"yield_reason"} and isinstance(reason, str) and len(reason) <= YIELD_REASON_LIMIT
        else:
            valid = args.keys() <= BATTLE_ARGS and valid_act(args)
        if not valid:
            raise ValueError("无效的战斗委派参数")
        return handoff.call(ticket, name, args, deadline)
    controller = handoff.controller
    if name == "observe":
        detail, history = observe_args(args)
        if detail == "compact":
            handoff.view_cache.clear()
        return compact(wait_for_result(controller, controller.view(history=history), deadline, history),
                       detail, handoff.view_cache if detail == "compact" else None)
    reclaim_key = pop_credential(args, "reclaim_key")
    if not valid_act(args):
        raise ValueError("无效的工具名或参数")
    blocked = handoff.strategy_block(reclaim_key)
    if blocked:
        return blocked
    return compact(run_act(controller, args, deadline), "compact", handoff.view_cache)


def dispatch(handoff, message):
    method = message.get("method")
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion")
        supported = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
        instructions = ("从最新 choices 复制 id 到 act 的 choice_ids，单个动作也用数组。缺少局面时用 observe。"
                        "复杂连招可用 combat_plan，出完想结束回合时带 end_turn。遵守用户停点。"
                        "委派成功就用 ticket 启动 Flash。Flash 先带 ticket 调用 observe，再带 ticket 调用 act。"
                        "主代理保管最新 reclaim_key，先收回委派，再用它调用 act 或再次委派。")
        return {"protocolVersion": version if version in supported else "2025-11-25", "capabilities": {"tools": {}},
                "serverInfo": {"name": "spire", "version": "2.0.0"}, "instructions": instructions}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method != "tools/call":
        raise KeyError(method)
    params = message.get("params") or {}
    raw_args = params.get("arguments")
    args = {} if raw_args is None else raw_args
    name = params.get("name")
    try:
        with handoff.lock:
            return tool_response(call(handoff, name, args))
    except (OSError, RuntimeError) as exc:
        return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}


def main():
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python server.py")
    handoff = CombatHandoff(Controller(FOLDER))
    for line in sys.stdin.buffer:
        request_id = None
        try:
            message = json.loads(line)
            if "id" not in message:
                continue
            request_id = message["id"]
            reply = {"result": dispatch(handoff, message)}
        except KeyError as exc:
            reply = {"error": {"code": -32601, "message": str(exc)}}
        except ValueError as exc:
            reply = {"error": {"code": -32602, "message": str(exc)}}
        except Exception as exc:
            reply = {"error": {"code": -32603, "message": str(exc)}}
        data = dict(jsonrpc="2.0", id=request_id, **reply)
        sys.stdout.buffer.write((json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
