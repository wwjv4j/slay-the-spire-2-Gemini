# HelloSpire MCP 桥接服务

用于 [Antigravity 插件](../.agents/plugins/slay-the-spire/README.md) 的本地 Python MCP 服务（仅依赖标准库），对接 Windows 单人游戏 HelloSpire 2.0.0 / 文件协议 v4。

## 快速开始与恢复命令

1. 更新游戏侧 Mod：退出游戏后运行根目录 [build.bat](../build.bat)，再从 Steam 启动游戏。
2. 在 Antigravity 启用 `slay-the-spire` 插件；修改服务代码、Schema 或代理定义后需重载插件。
3. 游戏内按 `F8` 安全暂停。在 `spire_mcp/` 下可用命令行查状态与恢复：

```powershell
python -B task.py status     # 查看账本状态
python -B task.py resume     # 暂停或人工复核后恢复
python -B task.py start      # 显式重新绑定当前局
python -B task.py release    # 释放桥接独占锁
python -B task.py resolve --request <请求号> --outcome executed|rejected  # 人工核实未知请求后结案
```

SL 默认开启，每个可重启房间独立 2 次（换尝试或重启服务继续累计，不跨房结转）。

## MCP 工具接口（`observe` / `act`）

服务仅暴露两个工具，单次调用等待上限 **20 秒**（原始 64 位 `option_id` 全程由 Python 整数保存）。

### `observe` 与会话瘦身缓存
- `observe({})`：返回精简局面并**仅刷新战斗缓存**（`combat_deck`、`combat_relics`），不清空非战斗的地图、牌组与已见遗物缓存。
- `observe({"detail":"full"})`：跳过缓存展开完整未裁剪快照。
- `observe({"detail":"history","history_attempt":0,"history_offset":0})`：分页读当前房间日志（`0` 本次、`1` 上一次），按 `next_offset` 翻页。
- **载荷瘦身规则**：
  - 全场景去除 `deck.instance` 与负数 `star_cost`；
  - 非战斗场景：同幕未变地图标 `map_unchanged: true` 省略 `nodes`；未变牌组标 `deck_unchanged: true` 省略 `context.deck`；移除重复的 `view.relics`，**新增遗物首次附带中文名与描述，后续帧仅保留精简中文名**；
  - 战斗场景：仅首帧或变动时下发 `context.deck`，遗物仅首帧带中文描述、后续仅留 `id`/`name` 与状态计数。

### `act`
- **基础提交**：`act({"choice_ids":["<id>"]})`（非战斗场景必须单 ID）；SL 可附 `"plan":"..."`，重启后返回 `restart_summary` 与 `previous_plan`。
- **战斗批处理与 `combat_plan`**：
  - `choice_ids` 含多个 ID 仅限 `combat_hand`，依次执行同次观察中已可用的**药水与出牌**，可配 `"end_turn": true`。
  - `combat_plan` 按规划前**原始 `slot` / `potion_slot`** 依次执行出牌或用药水（不可重复或左移），均支持 `target_id`（自指/全体药水可省略）、`select_slots`（同轮完成手牌消耗/弃牌/升级/减费选牌与确认）与 `expect_after`（只校验声明字段）：
    ```json
    {"combat_plan":{"combat_id":"...","plays":[{"potion_slot":0,"select_slots":[1]},{"slot":1,"target_id":4}]},"end_turn":true}
    ```
  - **批处理中断条件**：抽牌（含抽牌药水）、预期外手牌增减（含发现类药水）、敌人死亡/生成、未匹配选牌弹窗、或 `expect_after` 不符。以下**不中断**：弃牌堆生牌（如 `愤怒`）、卡牌自身消耗（如 `战栗`）、尾牌带 `end_turn: true` 触发随机消耗/弃牌且无新增手牌和可打牌，以及尾步击杀带 `end_turn: true`（忽略药水/重开项）。
- **自动机械推进**（默认开启，传 `"auto_rewards": false` 关闭）：
  - 奖励与宝箱：开普通宝箱；自动领非联动的金币、战斗/宝箱房唯一遗物、有足够空位的可领药水（多瓶药水空位不足全拿时停下供选）；展开唯一非联动 `CardReward`（等至少 1 张 `choose_card` 为 `enabled` 才结算）；跳过满药水或刚跳过的唯一卡奖。`SpecialCardReward`（附具体牌名，跳过可作删牌）、`CardRemovalReward`、`CardUpgradeReward`、联动奖励（`linked: true`）与未知奖励（`unknown: true`）均不自动领，交给模型自行选择或跳过。
  - 其他机械步：自动确认单选弹窗（`confirm_upgrade`、`confirm_removal`、`min == max` 的 `confirm_selection`）；事件唯一继续/翻页；单出路地图前行；进商店自动 `open_shop`，关架/买光自动 `close_shop` + `proceed`。
- **边界停止与进战屏蔽**：支持 `stop_at` 与 `stop_floor`（每步自动推进前检查）。当 `stop_at` 命中 `combat_hand` 时剥离战斗牌面，返回极简交接信号（`stop_reason: "combat_handoff"`、`handoff: "combat"`、`combat_omitted: true`），配合插件的[战斗子代理隔离机制](../.agents/plugins/slay-the-spire/README.md)。

### 返回状态处理

| 返回状态 | 处理方式 |
| --- | --- |
| `running`（有 `choices`） | 选择合法 `id` 继续调用 `act` |
| `waiting` / `pending` | 不重发动作，调用 `observe({})` 对账 |
| `needs_choice` | 处理当前选牌弹窗，服务端保留父动作 |
| `stale` / `rejected` | 改用本次返回的新选项（缺选项时先 `observe({})`） |
| `stopped` 且 `handoff: "combat"` | 进战交接信号，唤醒 `spire-combat` 接管 |
| `stopped`（其他） | 到达终局或 `requested_boundary`，停手汇报 |
| `paused` / `unknown` / `needs_player` / `offline` | 汇报场景、原因与 `request_id`，交还玩家 |

## 动作结算依据

| 场景 | 结算判定 |
| --- | --- |
| 菜单 / 开局 | 进入目标菜单，或出发/继续后出现实际 `run_id` |
| 战斗 | 打牌看牌实例离手/完成事件/离开战斗；结束回合等下回合或终局；用药看药水栏变化；回合初仅遗物计数异步刷新且局面不变时原地更新 `state_id` 不误判 `stale` |
| 奖励 / 宝箱 | 金币、遗物、药水看资产变化且领取项消失；`CardReward` 等至少 1 张牌 `enabled`；`SpecialCardReward`/`CardRemovalReward`/`CardUpgradeReward` 看 `deck` 变化且领取项消失；未知奖励看场景切换或领取项消失；选牌看卡 ID 入组 |
| 先民 / 事件 / 地图 | 对话步号、正文或选项变化；地图核对目标坐标、楼层与新场景 |
| 火堆 / 商店 | 升级/删牌/复制（如多利之镜）核对牌等级变化、原实例离组或牌组数量增加；购买核对余额与商品入账 |
| SL / 终局 | 同一房间出现新 `attempt_id` 且可决策；胜负读取游戏结算 `Win` |

## 模块结构与离线验证

- `server.py`（MCP stdio） · `presentation.py`（精简与视图缓存） · `automation.py`（等待、自动推进、批处理） · `combat_plan.py`（计划绑定校验） · `controller.py`（单写者、文件锁、读写 `PermissionError` 重试与写失败 `pending` 回滚、探活、账本） · `scenes.py`（合法动作与语义结算） · `task.py`（CLI 恢复）；游戏侧入口见 [`mod/CombatSnapshot.cs`](../mod/CombatSnapshot.cs)。
- 动作超时预算：普通 8s、战斗/商店 15s、转房/开局/SL 30s；超时暂停并回报挂起的 `request_id`。
- 离线单测（使用临时目录，不替代对应游戏版本的实机验收）：

```powershell
python -B -m unittest discover -s spire_mcp -v
```
