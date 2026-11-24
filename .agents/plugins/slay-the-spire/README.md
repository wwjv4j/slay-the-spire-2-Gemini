# Slay the Spire 2 Antigravity Plugin

Workspace-scoped Antigravity plugin for controlling Slay the Spire 2 through the
HelloSpire v4 MCP bridge (`G:\code\slaythespire\spire_mcp\server.py`).

## Components

- `plugin.json`: Plugin metadata and starter prompts.
- `mcp_config.json`: Registers the `bridge` stdio MCP server (resolved as
  `slay-the-spire_bridge`) using `G:\software\python\python3.12\python.exe` and
  `SPIRE_BRIDGE=G:\code\slaythespire\bridge`.
- `skills/play-slay-the-spire/SKILL.md`: On-demand gameplay loop, state machine
  handling, SL guidelines, and recovery commands.
- `agents/spire-combat.md` defines the Flash subagent for a delegated ordinary
  fight. Flash uses the shared `slay-the-spire_bridge` server with a combat
  ticket. The primary agent holds the key to reclaim control.

## Reload and resume

Reload the workspace plugin after a change to the server command or tool schema.
The server holds `service.lock` and delegates through the same controller.
Start a new Antigravity chat for a new game to keep the previous chat's context out
of the new run. See the [MCP bridge guide](../../../spire_mcp/README.md) for player
commands and recovery.
