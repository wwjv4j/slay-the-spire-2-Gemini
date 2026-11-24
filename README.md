# HelloSpire

通过本地 MCP 让 Antigravity 接手《杀戮尖塔 2》Windows 单人游戏。游戏 mod 导出局面和执行动作，Python 服务负责合法动作、结算、自动机械推进和批量出牌。

## 从哪里开始

- Antigravity 安装、MCP 配置和代理入口见[插件说明](.agents/plugins/slay-the-spire/README.md)。
- MCP 接口、自动推进规则、战斗子代理隔离和恢复命令见[桥接服务说明](spire_mcp/README.md)。
- 更新游戏侧 mod 时，从根目录运行 [build.bat](build.bat)。.NET 项目和游戏 mod 清单也在根目录。
- 在根目录运行 `python -B -m unittest discover -s spire_mcp -v` 做离线验证。

## 目录

| 位置 | 内容 |
| --- | --- |
| [`mod/`](mod/) | C# 游戏 mod 源码。`CombatSnapshot.cs` 读取局面并执行动作，`RoomJournal.cs` 记录房间事件。 |
| [`spire_mcp/`](spire_mcp/) | Python MCP 服务（`observe` / `act`）、控制器、自动推进、批量出牌和离线测试。 |
| [`.agents/plugins/slay-the-spire/`](.agents/plugins/slay-the-spire/) | Antigravity 插件清单、MCP 配置、主代理玩法说明和 `spire-combat` 战斗子代理定义。 |
| [`docs/`](docs/) | [桥接开发交接](docs/bridge-handoff.md)。 |
| `bridge/` | 运行时快照、动作回执、控制器账本和历史日志。 |
| `bin/`、`obj/` | .NET 构建输出与中间文件。 |
