# HelloSpire 桥接交接

Windows 单人游戏，工程目录 `G:\code\slaythespire`。目录索引见[根目录 README](../README.md)，MCP 协议与恢复命令见[桥接服务说明](../spire_mcp/README.md)，代理分工见[插件说明](../.agents/plugins/slay-the-spire/README.md)。

## 现行基线（2026-11-25，HelloSpire 2.0.0 / 协议 v4）

- **单写者两工具接口**：MCP 仅暴露 `observe` 与 `act`（单次等待上限 20 秒），读写均带 Windows `PermissionError` 短退避重试，写 `action.json` 失败自动回滚 `pending` 避免假 `settlement_unknown`。每房间独立 SL 预算 2 次。
- **全奖励支持与自动推进**：自动开普通箱、领非联动金币 / 唯一遗物 / 有足够空位的可领药水、展开唯一非联动选牌、跳过满药水或已跳过卡奖、单选自动确认、事件唯一继续、单路地图前行与商店自动开架/离店；`SpecialCardReward`（附牌名，跳过可作删牌）、`CardRemovalReward`、`CardUpgradeReward`、联动奖励与未知奖励全部交给模型自主决策。
- **战斗批处理与药水混排**：`choice_ids` 与 `combat_plan`（`potion_slot`）均支持确定性药水与出牌混排并带 `end_turn: true`；`potion_slot` 同样支持 `select_slots`（如灰烬药水、癫狂之触），自指/全体药水 `target_id` 为 `null`（并向下兼容 `0`）；抽牌、预期外手牌变动、敌人变动与未匹配弹窗自动中断批次。
- **主/战分离缓存与上下文瘦身**：主代理非战斗 `act` 带 `stop_at: ["combat_hand"]` 屏蔽进战牌面；`observe({})` 仅刷新战斗缓存，非战斗保留同幕 `map`（`map_unchanged`）、未变 `deck`（`deck_unchanged`）及遗物去重缓存（新增遗物首帧附中文描述，后续仅留精简中文名）。
- **双子代理池与策略**：单个 `spire-combat`（`model: inherit`）复用 5 场（第 4 场并行预热、第 5 场切换销毁）；普通/精英/A10+ 三幕 Boss 1 保血优先并按 `replay.hp_lost` 直观大减损即 SL，单/终局 Boss 不因战损 SL；主代理按 5 类定位构筑与「核心牌/遗物 → 删牌 → 药水/过渡牌」顺序消费。
- **选卡界面稳定排序**：[mod/BridgeScreens.cs](../mod/BridgeScreens.cs)（`card_selection`）、[mod/RewardChoices.cs](../mod/RewardChoices.cs)（`card_reward`）与 [mod/RoomChoices.cs](../mod/RoomChoices.cs)（`shop_removal`/`rest_upgrade`）导出 `NCardHolder` 时分别按 `GetInstanceId()` 或牌组索引稳定排序，避免 Godot 悬停/动画 `MoveChild` 改变子节点顺序触发假 `stale`。
- **构建与验证**：本次改动涉及 C# Mod（[mod/RewardChoices.cs](../mod/RewardChoices.cs)、[mod/CombatSnapshot.cs](../mod/CombatSnapshot.cs)、[mod/BridgeScreens.cs](../mod/BridgeScreens.cs)、[mod/RoomChoices.cs](../mod/RoomChoices.cs)），需在游戏退出后运行 [build.bat](../build.bat) 安装新版 `HelloSpire.dll` 并重载插件；离线单测 `python -B -m unittest discover -s spire_mcp -v` 作为回归检查（不替代实机验收）。

## 历史演进与实机记录

- **2026-11-20（v1.9.0 实机基线）**：确认出牌、结束回合、领金币、选牌、先民和地图实机可用；未覆盖商店、火堆、宝箱与 QuickRestart。
- **2026-11-23（v4 精简与批处理）**：引入精简回复、分页房间历史、`combat_plan` 批处理与工作区插件；早期基于 `combat_delegate.py` 的 Flash 票据方案已于 2026-11-24 移除。
- **2026-11-24（实机观测，`EGKGLLXLH3VR` Fl 1→13）**：验证 5 场复用 + 预热将进战开场等待中位数压低至 20.6s（较每战冷启动 25.9s / 均值 36.7s 显著改善），定位并补齐自动拿药水、SL 复盘与交接瘦身。
- **2026-11-25（完整实机通关，`WSKS2GMEXLHU` Fl 1→48 Victory）**：净耗时约 63 分钟通关三幕 Boss（剩余 60/106 HP），实机验证偷牌 `SpecialCardReward`、药水混排（8 次）与 Boss SL 翻盘；根据本局日志进一步补齐 `write()` `WinError 5` 重试回滚、药水 `select_slots`、自指药水 `target_id`、非战斗 `deck`/`map`/遗物缓存瘦身、Boss 战免考虑战损及平衡构筑规则。
