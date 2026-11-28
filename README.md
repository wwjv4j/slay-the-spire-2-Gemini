# HelloSpire — Slay the Spire 2 Antigravity / Gemini Autoplay

通过本地文件协议 v4 与 MCP 服务，让 **Antigravity（Gemini）** 观察并自主游玩 Windows 单人版《杀戮尖塔 2》（Slay the Spire 2）。

系统由三层组成：游戏内 **C# Mod** 负责导出局面快照与执行操作，**Python MCP 桥接服务** 负责合法动作校验、语义结算、机械步自动推进与战斗批处理，**Antigravity 工作区插件** 通过「主代理管宏观 + 战斗子代理管打牌」的双代理架构控制上下文体积并完成整局推进。

---

## 核心特性

- **极简双工具 MCP 协议（`observe` / `act`）**：纯 Python 标准库实现，单写者文件锁防并发冲突，读写带 Windows `PermissionError` 退避重试与 `pending` 回滚。
- **战斗批处理与药水混排（`combat_plan`）**：支持在单次调用中按序执行多张出牌、药水使用（含选牌类药水 `select_slots`）与 `end_turn`，遇到抽牌、预期外手牌变化、敌人死亡/生成或选牌弹窗自动中断并交还决策。
- **自动机械推进**：默认自动处理开普通宝箱、领取非联动金币/唯一遗物/有空位药水、展开唯一选牌奖励、单选弹窗确认、事件唯一继续、单路地图前行以及商店自动开架/离店；关键构筑奖励与联动奖励交由模型决策。
- **主/战分离与上下文瘦身**：主代理非战斗推进时屏蔽进战牌面（`stop_at: ["combat_hand"]`），由独立上下文的 `spire-combat` 子代理接管战斗（支持 5 场复用与预热池轮换）；非战斗场景缓存同幕地图、未变牌组与已见遗物描述，显著减少 Token 消耗。
- **安全接管与可控 SL**：游戏内随时按 `F8` 暂停 AI 接管；内置每房间独立 2 次 SL 预算，并支持 CLI 查看账本与人工恢复。

---

## 系统架构

```mermaid
flowchart LR
    Game["Slay the Spire 2<br/>C# Mod (mod/)"] <-->|"v4 文件协议<br/>bridge/ (state / action / history)"| MCP["Python MCP 服务<br/>spire_mcp/server.py"]
    MCP <-->|"MCP stdio<br/>observe / act"| Main["主代理<br/>play-slay-the-spire"]
    MCP <-->|"战斗接管<br/>observe / act"| Combat["战斗子代理<br/>spire-combat"]
    Main -.->|"进战交接 / 5 场轮换"| Combat
```

---

## 环境要求

- **操作系统**：Windows
- **游戏**：Steam 版《杀戮尖塔 2》（Slay the Spire 2）
- **.NET SDK**：.NET 9.0 SDK（用于编译 C# Mod）
- **Python**：Python 3.12+（仅依赖标准库，无需安装第三方包）
- **客户端**：Antigravity（启用本仓库工作区插件）

---

## 快速开始

### 1. 修改本机路径配置

克隆仓库后，请按本机实际环境检查并修改以下 4 处路径：

| 文件 | 配置项 | 说明 |
| --- | --- | --- |
| [`HelloSpire.csproj`](HelloSpire.csproj) | `<GameData>` | 游戏 `data_sts2_windows_x86_64` 目录路径 |
| [`build.bat`](build.bat) | `dest` | 游戏 `mods\HelloSpire` 安装目录路径 |
| [`mod/CombatSnapshot.cs`](mod/CombatSnapshot.cs) | `Folder` | 桥接文件目录（默认指向本仓库下 `bridge`） |
| [`.agents/plugins/slay-the-spire/mcp_config.json`](.agents/plugins/slay-the-spire/mcp_config.json) | `command` / `args` / `SPIRE_BRIDGE` | 本机 `python.exe`、`spire_mcp/server.py` 与 `bridge` 路径 |

### 2. 编译并安装游戏 Mod

确保游戏已退出，在仓库根目录运行：

```bat
build.bat
```

脚本会以 `Release` 模式编译 `HelloSpire.csproj`，并将 `HelloSpire.dll` 与 `HelloSpire.json` 复制到游戏的 `mods\HelloSpire` 目录。随后从 Steam 启动游戏即可。

### 3. 在 Antigravity 中启用插件并开始游玩

1. 在 Antigravity 中打开本仓库工作区，启用 `slay-the-spire` 插件（修改 MCP 服务、Skill 或子代理定义后需重载插件）。
2. 在对话中使用插件提供的入口或直接下达指令，例如：
   - *“接手当前单人游戏，先只读汇报当前场景、血量、能量、手牌和敌方意图”*
   - *“接手当前单人游戏，持续游玩到第一个商店停下并保留金币”*
   - *“接手当前单人游戏，目标通关：战斗交给 spire-combat 子代理，主代理负责构筑与路线”*

---

## 运行控制与离线验证

### 游戏内暂停与 CLI 恢复

游戏内按 `F8` 可立即暂停自动操作。如需查看账本或人工恢复，可在 `spire_mcp/` 目录下运行：

```powershell
python -B task.py status     # 查看当前桥接账本状态
python -B task.py resume     # 暂停或人工复核后恢复
python -B task.py start      # 显式重新绑定当前局
python -B task.py release    # 释放桥接独占锁
python -B task.py resolve --request <请求号> --outcome executed|rejected  # 人工结案未知请求
```

### 离线单元测试

在仓库根目录运行以下离线单测（使用临时目录，不影响本地游戏状态）：

```powershell
python -B -m unittest discover -s spire_mcp -v
```

---

## 目录结构

| 路径 | 说明 |
| --- | --- |
| [`mod/`](mod/) | C# 游戏 Mod 源码：`CombatSnapshot.cs` 负责快照导出与指令执行，`RoomJournal.cs` 记录房间日志，`BridgeScreens.cs` / `RewardChoices.cs` / `RoomChoices.cs` / `TravelChoices.cs` 处理各场景选项导出。 |
| [`spire_mcp/`](spire_mcp/) | Python MCP 桥接服务：`server.py`（MCP 入口）、`controller.py`（单写者锁与账本）、`automation.py`（等待/自动推进/批处理）、`combat_plan.py`（战斗计划校验）、`presentation.py`（视图瘦身与缓存）、`scenes.py`（合法动作与结算）、`task.py`（CLI 工具）、`test_bridge.py`（离线单测）。 |
| [`.agents/plugins/slay-the-spire/`](.agents/plugins/slay-the-spire/) | Antigravity 工作区插件：包含 `plugin.json`、`mcp_config.json`、主代理技能 `skills/play-slay-the-spire/SKILL.md` 及战斗子代理 `agents/spire-combat.md`。 |
| [`docs/`](docs/) | 开发与实机交接文档：[桥接开发交接](docs/bridge-handoff.md)。 |
| `HelloSpire.csproj` / `HelloSpire.json` / `build.bat` | .NET 项目文件、游戏 Mod 清单与一键构建安装脚本。 |
| `bridge/`（已忽略） | 运行时自动生成的快照、指令回执、独占锁与历史日志目录，不纳入 Git 版本控制。 |
| `bin/`、`obj/`（已忽略） | .NET 构建输出与中间文件。 |

---

## 更多文档

- [Antigravity 插件说明](.agents/plugins/slay-the-spire/README.md) — 插件组成、重载与重连说明
- [MCP 桥接服务说明](spire_mcp/README.md) — `observe` / `act` 参数规范、批处理规则与动作结算依据
- [桥接开发交接](docs/bridge-handoff.md) — 现行协议基线与实机通关演进记录
