# HelloSpire MCP 桥接服务

此目录包含 [Antigravity 插件](../.agents/plugins/slay-the-spire/README.md)使用的 Python MCP 服务。支持 Windows 上的标准单人游戏和 HelloSpire 2.0.0 文件协议 v4，仅依赖 Python 标准库。

## 安装与第一次使用

1. 安装或更新游戏 mod 时，退出游戏并运行根目录的 [build.bat](../build.bat)。看到安装成功后，从 Steam 启动游戏。现存 v3 DLL 需要更新才能响应 v4 活跃探测。
2. 在 Antigravity 打开项目并启用 `slay-the-spire` 工作区插件。插件配置和代理定义见 [Antigravity 插件说明](../.agents/plugins/slay-the-spire/README.md)。
3. 在聊天中指定游玩目标。插件在第一次有效观察时自动建账，局内可接续游戏，主菜单可继续已有存档或开新局。胜负结算时自动停手。

## Windows 命令

日常游玩可直接通过插件控制。游戏内按 F8 暂停。在本目录可用以下命令查看状态和恢复。

```powershell
python -B task.py status
python -B task.py resume
```

SL 默认开启，每个可重启房间最多两次，同房间换尝试或恢复服务后继续累计。整局没有总次数限制。请求结果未知时先 observe 对账，玩家已核实结果后可用 `task.py resolve --request 请求号 --outcome executed` 或 `rejected`，再 resume。明确要重新绑定当前局时可用 `task.py start`。

## 观察和动作工具

服务只暴露两个工具：`observe` 和 `act`。

`observe({})` 只读当前局面并返回精简快照，同时刷新服务端视图缓存（重新下发完整地图、牌组与遗物描述）。后续连续 `act` 会自动做载荷瘦身：非战斗场景去除 `context.deck` 的 `instance`；同幕未变化地图省略 `view.nodes`（标 `map_unchanged: true`）；战斗内仅首帧或牌组变动时下发 `context.deck`，遗物仅房间首帧下发完整中文描述、后续帧仅保留 `id`/`name` 及非空 `counter`/`stack_count`/`used_up`/`melted`。`observe({"detail":"full"})` 始终展开完整局面。风险估算只使用可见攻击和格挡。

`act({"choice_ids":["观察返回的 ID"]})` 选择动作并返回下一决策点。`act` 和 `observe` 每次调用最多等待 20 秒，到达决策点即返回。在途动作超出等待上限时，后续用 `observe({})` 对账。SL 可带 `"plan":"第二回合保留防御牌"`，重启后返回上次尝试摘要。原始 64 位按钮 ID 从读取到写入均由 Python 整数保存。

- **自动机械推进**：除非显式传 `"auto_rewards":false`，`act` 结算后默认自动执行无决策机械步骤：开普通宝箱、领金币与唯一可直接领取的遗物、展开唯一 `CardReward`（等至少一张可选牌就绪才结算）、跳过满药水或已主动跳过的唯一卡奖、自动点单选确认（`confirm_upgrade`、`confirm_removal`、`min == max` 的 `confirm_selection`）、事件唯一继续/继续对话、单出路地图前行，以及进商店自动 `open_shop`、关架/买光后自动 `close_shop` + `proceed` 离店。`stop_at` 和 `stop_floor` 在每步自动动作前检查。
- **批量出牌与 `combat_plan`**：`choice_ids` 含多个 ID 时依次打出同次观察里已可打的牌。`act({"combat_plan":{"combat_id":"...","plays":[{"slot":0,"select_slots":[3]},{"slot":2,"target_id":4,"expect_after":{"enemies":[{"id":4,"powers":[{"name":"易伤","amount":2}]}]}}],"end_turn":true}})` 按规划前手牌的原始 `slot` 顺序执行多张牌（不可重复或左移编号），可解锁后续可打牌，并可用 `select_slots` 在同一轮内完成手牌消耗/弃牌/升级选牌与确认。
- **批处理中断边界**：`expect_after` 只核对声明字段；仅在抽牌、手牌出现预期外增减、怪物死亡（除非尾牌带 `end_turn: true` 且无牌可打）、新敌人出现、未匹配的选牌弹窗或预期不符时中断。弃牌堆生成牌（如 `愤怒`）和卡牌自身消耗（如 `战栗`）不会中断批次。同次计划共用 20 秒等待上限。
- **停点与历史**：可用 `"stop_at":["card_reward","map"]` 或 `"stop_floor":17` 指定停点。`observe({"detail":"history","history_attempt":0,"history_offset":0})` 按页查询当前房间日志（0 本次，1 上一次），按 `next_offset` 翻页。

| 返回 | 模型一侧的处理 |
|---|---|
| running，有 choices | 自行选择其中一项 |
| waiting、pending | 继续 `observe({})`，在途请求只对账 |
| needs_choice | 处理当前选牌弹窗，服务保留父动作 |
| stale、rejected | 使用同次回复提供的新选项。缺少选项时再观察。反复失败应报告原因 |
| stopped | 报告结果或 `requested_boundary`，停止发动作 |
| paused、unknown、needs_player、offline | 报告当前场景、请求号和原因，交还玩家 |

## 各动作的结算依据

| 场景 | 动作与完成条件 |
|---|---|
| 主菜单、单人菜单、角色 | 继续存档或选择单人标准模式。角色与进阶看选中值；出发/继续等待实际 `run_id` |
| 战斗 | 打牌核对牌实例、完成事件或战斗出口；结束回合等下一玩家回合或终局。使用药水后核对药水栏。选牌时逐个选择并确认，关闭后再归结父动作；回合初仅遗物计数异步刷新且局面与选项不变时原地更新 `state_id` 不误判 `stale` |
| 奖励 | 金币、遗物、药水按资产变化和领取项消失判定。`CardReward` 等到 `card_reward` 至少 1 张 `choose_card` 为 `enabled` 才算结算；选牌按卡 ID 入组 |
| 先民与事件 | 对话步号、正文、选项组变化或进入事件奖励/下一场景 |
| 地图 | 只从可走选项生成动作，抵达后比对实际坐标、楼层和场景 |
| 宝箱、火堆 | 开箱看可领取项，取物看遗物变化；休息看行动用尽，升级分选牌和确认，按牌实例等级确认 |
| 商店 | 区分进入商店、展开与收起货架、离开。购买看余额及对应商品入账，删牌/复制（如多利之镜）确认后检查原实例离组或牌组数量增加 |
| SL 与终局 | 有 QuickRestart 能力、场景可重启且预算允许时才提供 SL。同一房间出现新尝试号且可决策才算重启成功。胜负读取游戏结算记录 `Win` |

## 实现与恢复

- `server.py` 提供 MCP stdio，`presentation.py` 负责精简回复与视图缓存，`automation.py` 管单次调用等待、自动推进与批量出牌，`combat_plan.py` 管出牌计划绑定与校验，`controller.py` 管单写者、文件读取重试、活跃探测、账本与恢复，`scenes.py` 管合法动作与语义结算，`task.py` 管玩家授权。游戏侧入口在 [`mod/CombatSnapshot.cs`](../mod/CombatSnapshot.cs)。
- 游戏实例独占桥接目录。服务取得 OS 文件锁并写入 `probe`，游戏每秒回传。普通动作等 8 秒、战斗和商店 15 秒、转房/开局/SL 等 30 秒；超时暂停时回报挂起的 `request_id` 并冻结自动提交。
- MCP 服务路径或工具定义更新后，在 Antigravity 重载工作区插件。

## Antigravity 战斗子代理

主代理与 `spire-combat` 战斗子代理共用 `slay-the-spire_bridge` 的 `observe` 与 `act` 两个工具，无需单独的票据交接协议：

- **职责隔离**：主代理专注宏观策略（选牌、遗物、商店、火堆、事件、地图路线），所有完整战斗（普通、精英、Boss）统一启动一个新的 `spire-combat` 子代理在独立上下文中执行，战后上下文即抛弃，避免战斗过程污染主代理。
- **模型继承**：`spire-combat` 默认配置 `model: inherit`，直接继承当前主模型能力处理高难精英与 Boss 战。
- **边界保护**：战斗子代理每次 `act` 均携带 `stop_at: ["card_reward", "map", "event_choice", "shop", "shop_inventory", "rest_site", "treasure", "victory", "defeat"]`。击杀尾怪后服务端仍会自动领金币/唯一遗物并展开唯一选牌，随后立即在战后边界返回 `stopped`；子代理回报一行战果后退出，主代理调一次 `observe({})` 无缝接管战后决策。

## 验证

在根目录运行 `python -B -m unittest discover -s spire_mcp -v`（或在 `spire_mcp/` 运行 `python -B -m unittest -v test_bridge`）。离线测试使用临时目录，覆盖 stdio、主循环、自动机械推进、载荷瘦身、`select_slots` 选牌连招、稳定性修复及 `stop_at` 战斗边界。离线验证不替代对应游戏版本的实机验收。
