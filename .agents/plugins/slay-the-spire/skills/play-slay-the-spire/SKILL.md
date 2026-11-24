---
name: play-slay-the-spire
description: >-
  Use this skill whenever the user asks to observe, play, resume, or troubleshoot
  a Slay the Spire 2 singleplayer run through the HelloSpire v4 MCP bridge
  (e.g. 接手杀戮尖塔、自动打牌、只读查看局面、打到商店、通关、恢复任务状态).
---

# Play Slay the Spire 2 via MCP

This skill governs how to play standard singleplayer Slay the Spire 2 runs using
the plugin's MCP server `slay-the-spire_bridge` (`observe`, `act`, and `combat_handoff`).
In Antigravity, call the registered `act` directly when available. Invoke lazy
tools through `call_mcp_tool` with `ServerName: "slay-the-spire_bridge"`.
The server connects to the HelloSpire 2.0.0 / protocol v4 game mod through
`G:\code\slaythespire\bridge`.

## Hard Boundaries

- **MCP tools only during play**: Interact with the game strictly through
  `observe` and `act`. Never manually edit or write `bridge/action.json`,
  `bridge/control/*`, or game save files while the MCP server owns the bridge.
- **No build/code edits during play**: Do not compile the mod or modify project
  source files unless the user explicitly asks for development changes.
- **Respect stop conditions**: Check the user's stopping criteria (e.g. read-only
  check, one card, end of turn, combat rewards, first shop, specific floor) on
  every `observe` and `act` result before choosing again. If the goal is already reached, stop and
  report immediately.
- **Single-controller safety**: Use one bridge controller per game. `service.lock`
  enforces single-writer access, and the combat subagent uses that same controller.

## Standard Play Loop

1. Call `observe` with `{}` (via `call_mcp_tool` on `slay-the-spire_bridge`).
2. Inspect `task_status`, `scene`, `view`, `context`, and `choices`. Each choice
   has an `id` next to its name. Play choices show the card, cost and target.
   Use `detail: "full"` when a decision needs more information.
3. Handle `task_status` using the table below.
4. Check the user's stop condition before choosing any action.
5. If `task_status == "running"` and `choices` is non-empty, pick one valid
   choice `id` from the latest observation and call `act` with
   `{"choice_ids":["<id>"]}` (plus `"plan"` when using `restart_room`).
6. Use the new observation from `act` directly. Call `observe` to reconcile a pending
   request or when fresh choices are missing. Each call can wait up to 20 seconds.
7. Unless `auto_rewards: false` is passed, the bridge automatically handles
   mechanical steps: opening ordinary chests, collecting gold and a sole
   directly claimable relic, opening a sole `CardReward` (or proceeding when
   only unclaimable full-slot potions or an already-skipped sole card remain),
   auto-confirming exact-count selections (`confirm_upgrade`, `confirm_removal`,
   `min == max` `confirm_selection`), advancing sole event dialogue/proceed,
   walking single-path map nodes, and opening/leaving shops (`open_shop`,
   auto-`proceed` after `close_shop`). For supported stop points, pass `stop_at`
   with scene names or `stop_floor` with a floor number. For a stop point
   requiring judgment, including one-card or boss-only stops, use single actions
   with `auto_rewards: false`.
8. Use `combat_plan` with the latest `combat_id` and ordered `plays` to queue
   distinct cards from the observed hand. Each `slot` (and optional
   `select_slots`) uses the **original** `slot` from the observed hand before
   any cards are played—never shift indices or repeat a `slot`. Pass
   `target_id` when the card has a target. For cards that prompt selecting hand
   cards to exhaust, discard, or upgrade (e.g. Burning Pact, Brand, Armaments),
   include `"select_slots":[<slot>,...]` on that play to resolve the selection
   and confirmation in the same call. Use `expect_after` only for exact
   post-play values later plays depend on. The server stops on draws, unexpected
   hand additions/removals, enemy death (unless final card + `end_turn: true`
   with no playable cards left), enemy spawns, unhandled selection, or
   expectation mismatch; discard-pile generation (e.g. Anger) and self-exhaust
   do not interrupt. Set `end_turn: true` to end the turn after the batch. The
   whole call shares the 20-second budget.

## Delegate an ordinary fight

When the route or room is known to be an ordinary combat and the user wants play
through the whole fight, call `combat_handoff` with `operation: "delegate"`.
On success, keep `reclaim_key` in the primary conversation and immediately
launch `spire-combat` with the returned `ticket` and any existing short goal.
Use `"flash"` if the launcher requires a `Model` argument. **End your turn after
launching `spire-combat` and wait for its message—never call `reclaim` before
the subagent replies or fails.** Flash reads the board itself with
`observe({"ticket":"<ticket>"})` and makes the combat decisions. Wait for the
result, then call `combat_handoff` with `operation: "reclaim"`, the latest
`reclaim_key` and `observe: true`. Normal combat completion applies the same
automatic reward/mechanical progression before `observation` is returned. Pass
`auto_rewards: false` to preserve a stop at the reward screen. Read
`observation` for the current scene, choices and any pending action. Call
`observe` again if a request is still pending. Reclaim also if the subagent
fails to start or loses its tools. Use that key in every subsequent primary
`act` and the next `delegate` call. Each successful delegation returns a new
key. Keep it out of subagent prompts and user-facing reports. If the fight is
still in progress after reclaiming, finish that attempt as the primary agent.

Keep elite and boss fights, reward picks, relics, shopping, rest and room transitions
with the primary agent. The Flash agent may use potions and resolve combat card
selection. Keep short goals such as one card or one turn with the primary agent.
The bridge stops the delegated fight at 10 HP lost within a turn,
20 HP lost in the room, the start of player turn 7, 12 HP or less, visible
lethal incoming damage immediately before ending a turn, unexpected scenes, or an unsafe settlement. The main
agent reclaims before issuing another action.

Report at requested milestones or when handing over. Keep the ongoing run summary
to the current goal, deck direction, route and unresolved choices. Start a new run
from `observe({})` and omit plans and history from earlier runs.

## Handling `task_status` and `action_status`

| Returned state | Required behavior |
|---|---|
| `task_status: "running"` with `choices` | Copy the selected `id` into `choice_ids` and call `act` when play should continue. |
| `task_status: "waiting"` or `action_status: "pending"` | Do **not** submit a new `act`. Call `observe` again to wait for settlement and reconcile the in-flight request. |
| `action_status: "needs_choice"` | A nested `card_selection` modal is open (discard/exhaust/upgrade/removal/etc.). Complete the selection from current `choices`; the controller tracks the parent action automatically. |
| `action_status: "stale"` or `"rejected"` | Re-decide from the returned choices, or call `observe` if choices are missing. On repeated rejections, stop and report the reason. |
| `task_status: "stopped"` | Report the run result or `requested_boundary` and stop calling `act`. |
| `task_status: "paused"`, `"needs_player"`, `"offline"`, or `action_status: "unknown"` | Stop calling `act` immediately. Report the current `scene`, `reason`, and any `request_id` to the user and hand over control. |

## Tactical & Scene Guidelines

- **Combat (`combat_hand`)**:
  - Check lethal on enemies first, then incoming damage vs. current HP/block.
  - `risk_estimate` uses visible attack intents and current block. Consider what
    the hand can change, and verify the updated position before ending the turn.
  - Each playable card-target pair has its own entry in `choices`.
  - Potions (`use_potion`) are offered in `choices` when available.
- **Rewards (`rewards`, `card_reward`)**:
  - Resolve remaining reward choices before proceeding.
  - Evaluate card rewards against the current deck, synergies, and upcoming fights; skipping (`跳过`) is a valid choice when none of the cards fit the build or would dilute the deck.
  - Only skip remaining rewards on the rewards screen when intentional (`放弃剩余奖励`).
- **Map (`map`)**:
  - Use `nodes` and connections to plan ahead (e.g. routing to `Shop` when the
    user asks to stop at the first shop, or balancing elites/rest sites vs. HP).
  - Wait until `scene == "shop"` before reporting shop arrival.
- **Events, Rest Sites, Treasure, Shops**:
  - Read event text and option descriptions carefully before committing.
  - Upgrade and removal confirmations (`confirm_upgrade` / `confirm_removal`) are auto-confirmed by the bridge unless `auto_rewards: false`.
  - Entering a shop automatically opens the shelf (`shop_inventory`); closing the shelf (`close_shop`) or spending down to no affordable items automatically leaves the shop.
- **Save-Scum / Room Restart (`restart_room`)**:
  - Available only when QuickRestart is supported, the scene is restartable, and
    the per-room budget (max 2 restarts per room) has remaining uses.
  - Always include a concise, specific `"plan"` string in `act` explaining what
    will be played differently on the next attempt (e.g. `"第2回合先叠格挡保血，不再贪攻击"`).
  - After restarting, review `restart_summary` and `previous_plan`. If a past action
    matters, use `observe({"detail":"history","history_attempt":1})` for the previous
    attempt in this room, and follow `next_offset` only as needed.

## Recovery Commands (Only When Requested by the User)

In-game `F8` pauses automation safely. If a run is paused, stopped, or stuck on
an unknown settlement (`action_status: "unknown"`), only run recovery commands
when the user asks to inspect or resume:

```powershell
# Inspect ledger status
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py status

# Resume after F8 pause or player review
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py resume

# Resolve an unknown request (>30s) after the player verifies the in-game outcome
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py resolve --request <request_id> --outcome executed|rejected

# Explicitly start/rebind a task or release bridge ownership
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py start
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py release
```
