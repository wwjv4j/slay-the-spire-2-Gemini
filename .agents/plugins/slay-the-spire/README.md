# Slay the Spire 2 Antigravity Plugin

Workspace-scoped Antigravity plugin for Slay the Spire 2 via the HelloSpire v4
MCP bridge (`G:\code\slaythespire\spire_mcp\server.py`).

## Components

- `plugin.json`: Plugin metadata and starter prompts.
- `mcp_config.json`: Registers `slay-the-spire_bridge` (`observe` / `act`) with
  `G:\software\python\python3.12\python.exe` and
  `SPIRE_BRIDGE=G:\code\slaythespire\bridge`.
- `skills/play-slay-the-spire/SKILL.md`: Primary agent macro strategy,
  `combat_hand` board shielding, 5-fight prewarmed combat rotation, and
  recovery commands.
- `agents/spire-combat.md`: Reusable combat subagent (`model: inherit`) handling
  prewarm, up to 5 fights via `send_message`, `combat_plan`, SL checks, and
  post-combat boundary handoff.

## Reload and Resume

Reload the workspace plugin after editing the MCP server, schema, skill, or
subagent definition. The server holds `service.lock` for single-controller
safety; start a fresh chat for a new run. Player commands and protocol details
live in [spire_mcp/README.md](../../../spire_mcp/README.md).
