# HelloSpire 桥接交接

2026-11-20，Windows 单人游戏，工程目录 `G:\code\slaythespire`。当前 MCP 服务和协议 v4 的使用、恢复与验收见[桥接服务说明](../spire_mcp/README.md)。

早期 1.9.0 交接记录确认，出牌、结束回合、领金币、选奖励牌、先民和地图曾通过实机操作。该记录未覆盖商店、火堆、宝箱和 QuickRestart。新版的离线回放与源码检查不能替代对应游戏版本的实机验证。

当前默认目标是通关。模型通过 observe 读局面，通过 act 选择动作。游戏侧每次只接受一个请求；预算按房间累计，同一房间最多重启两次。运行中的动作、回执、尝试日志和控制器账本保存在 bridge 目录。

2026-11-23，协议 v4 的 Python MCP 层改为默认精简回复和按需查询当前房间历史。单次调用等待上限为 20 秒，可按用户停点自动领金币、无分支继续或分步执行已核验的基础牌计划。旧局日志仍保存在本地。

同日，出牌计划扩展到当前手牌中任意不同的实例。每步依赖实际结算和可声明的预期值，抽牌、消耗、生成新牌、怪物死亡和选牌会归还控制。抽牌和消耗读取 v4 原有的房间日志，游戏侧协议无需更新。

同日，出牌批次可按需追加结束回合。Antigravity 的 Flash 子代理使用战斗票据接入父进程的控制器，权限限于出牌和结束回合。掉血、回合等交接阈值见[桥接服务说明](../spire_mcp/README.md)。

同日，C# 源码移入 [`mod/`](../mod/)，Python MCP 源码整理至 [`spire_mcp/`](../spire_mcp/)，项目通过 Antigravity 插件接入。[根目录索引](../README.md)列出构建、安装和测试入口。

同日，Flash 权限扩展到使用战斗药水和处理战斗内选牌。`expect_after` 只校验已声明的字段。主代理可以无票收回当前委派，Flash 可主动交回，单张牌可附带结束回合。致死检查移到提交结束回合之前。

同日，Flash 委派合入共享 `slay-the-spire_bridge` 的三个工具。Flash 使用 `ticket` 观察和执行受限动作，主代理使用独占 `reclaim_key` 收回。停止委派后仍须显式收回，首次委派后主代理也用最新密钥授权普通动作和下次委派。

2026-11-24（协议 v4，仅改动 Python MCP 服务与插件配置，游戏侧 DLL 无需重编）：
- 扩展服务端自动机械推进：战后自动展开唯一 `CardReward`（等至少 1 张 `choose_card` 为 `enabled` 才算结算）并跳过满药水或已跳过的唯一卡奖；自动确认单选弹窗（`confirm_upgrade`、`confirm_removal`、`min == max` 的 `confirm_selection`）；事件唯一继续/对话自动翻页；单出路地图自动前行；商店自动开货架、关架或买光后自动离店。
- 优化战斗批处理与载荷：仅手牌预期外变化或抽牌中断批处理（弃牌堆生牌和自身消耗不中断，尾牌击杀带 `end_turn` 忽略随身药水/重开项）；`combat_plan.plays` 支持 `select_slots` 同轮完成手牌烧牌/弃牌/升级选牌；`presentation.py` 去除全场景 `deck.instance` 与负数 `star_cost`，并按会话视图缓存省略同幕未变地图节点、战斗内未变 `context.deck` 与后续帧遗物描述；修复多利之镜复制牌结算死锁、Windows `PermissionError` 读重试、`paused` 补报 `request_id` 及回合初遗物计数刷新导致的假 `stale`。
- 简化多代理交接架构：移除 `combat_delegate.py` 与 `combat_handoff` / `ticket` / `reclaim_key`，MCP 精简回 `observe` 与 `act` 两个工具。`spire-combat` 改为 `model: inherit`，负责在独立上下文中完成所有战斗（普通/精英/Boss）并通过 `stop_at` 停在战后边界，主代理只保留宏观构筑与路线决策。现行流程见[桥接服务说明](../spire_mcp/README.md#antigravity-战斗子代理)。
