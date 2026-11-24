---
name: play-slay-the-spire
description: >-
  Use this skill whenever the user asks to observe, play, resume, or troubleshoot
  a Slay the Spire 2 singleplayer run through the HelloSpire v4 MCP bridge
  (e.g. 接手杀戮尖塔、自动打牌、只读查看局面、打到商店、通关、恢复任务状态).
---

# Play Slay the Spire 2 via MCP

This skill governs how to play standard singleplayer Slay the Spire 2 runs using
the plugin's MCP server `slay-the-spire_bridge` (`observe` and `act`).
In Antigravity, call the registered `act` directly when available. Invoke lazy
`observe` through `call_mcp_tool` with `ServerName: "slay-the-spire_bridge"`.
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
  every `observe` and `act` result before choosing again. If the goal is already
  reached, stop and report immediately.
- **Single-controller safety**: Use one bridge controller per game (`service.lock`).
  Never call `act` while a `spire-combat` subagent is running.

## Primary vs. Combat Subagent Split

Keep the primary conversation focused on macro strategy (deck direction, card
rewards, relics, shops, rest sites, events, map routing). Isolate **all whole
fights (normal, elite, and boss)** in a fresh `spire-combat` subagent so
per-turn combat payloads do not bloat the primary context:

1. When `scene == "combat_hand"` and the user wants to play through the fight,
   launch `spire-combat` with `Model: "inherit"` (use `"flash_lite"` only if the
   user explicitly asks for a lighter model on weak fights). Include only a brief
   tactical note (e.g. encounter difficulty, whether potions/SL are allowed, HP
   priority).
2. **End your turn immediately after `invoke_subagent` and wait for the
   subagent's reply.** Do not call `observe` or `act` while it is running.
3. After `spire-combat` reports back, call `observe({})` to pick up the post-combat
   screen (`card_reward`, `rewards`, `map`, `victory`, or `defeat`) and continue.
4. Keep short tactical goals (e.g. one card, one turn, or resuming an unusual
   paused combat state) with the primary agent directly.

## Standard Play Loop

1. Call `observe` with `{}` (via `call_mcp_tool` on `slay-the-spire_bridge`).
   `observe({})` returns a compact snapshot and refreshes cached map/deck/relic
   descriptions; use `detail: "full"` when full details are needed.
2. Inspect `task_status`, `scene`, `view`, `context`, and `choices`. Each choice
   has an `id` next to its name.
3. Handle `task_status` using the table below, and check the user's stop condition
   before choosing any action.
4. If `task_status == "running"` and `choices` is non-empty, pick one valid
   choice `id` from the latest observation and call `act` with
   `{"choice_ids":["<id>"]}` (plus `"plan"` when using `restart_room`).
5. Use the new observation returned by `act` directly. Call `observe({})` to
   reconcile a pending request, after a subagent finishes, or when fresh choices
   are missing. Each call waits up to 20 seconds.
6. Unless `auto_rewards: false` is passed, the bridge automatically handles
   mechanical steps: opening ordinary chests, collecting gold and a sole
   directly claimable relic, opening a sole `CardReward` (or proceeding when
   only unclaimable full-slot potions or an already-skipped sole card remain),
   auto-confirming exact-count selections (`confirm_upgrade`, `confirm_removal`,
   `min == max` `confirm_selection`), advancing sole event dialogue/proceed,
   walking single-path map nodes, and opening/leaving shops (`open_shop`,
   auto-`proceed` after `close_shop`). For supported stop points, pass `stop_at`
   with scene names or `stop_floor` with a floor number. For a stop point
   requiring judgment (e.g. one-card or boss-only stops), pass `auto_rewards: false`.
7. When playing combat directly, use `combat_plan` with the latest `combat_id`
   and ordered `plays` to queue distinct cards from the observed hand. Every
   `slot` and optional `select_slots` uses the **original** `slot` before any
   cards are played—never shift indices or repeat a `slot`. Include
   `"select_slots":[<slot>,...]` for hand exhaust/discard/upgrade cards to
   resolve selection and confirmation in the same call. Use `expect_after` only
   for exact post-play values later plays depend on. The server stops on draws,
   unexpected hand additions/removals, enemy death (unless final card +
   `end_turn: true` with no playable cards left), enemy spawns, unhandled
   selection, or expectation mismatch; discard-pile generation (e.g. Anger) and
   self-exhaust do not interrupt. Set `end_turn: true` to finish the turn.

Report at requested milestones or when handing over. Keep `update_focus` calls
sparse (e.g. act transitions or major milestones). Start a new run from
`observe({})` and omit plans and history from earlier runs.

## Handling `task_status` and `action_status`

| Returned state | Required behavior |
|---|---|
| `task_status: "running"` with `choices` | Copy the selected `id` into `choice_ids` and call `act` when play should continue. |
| `task_status: "waiting"` or `action_status: "pending"` | Do **not** submit a new `act`. Call `observe({})` again to reconcile the in-flight request. |
| `action_status: "needs_choice"` | A nested `card_selection` modal is open (discard/exhaust/upgrade/removal/etc.). Complete the selection from current `choices`; the controller tracks the parent action automatically. |
| `action_status: "stale"` or `"rejected"` | Re-decide from the returned choices, or call `observe({})` if choices are missing. On repeated rejections, stop and report the reason. |
| `task_status: "stopped"` | Report the run result or `requested_boundary` and stop calling `act`. |
| `task_status: "paused"`, `"needs_player"`, `"offline"`, or `action_status: "unknown"` | Stop calling `act` immediately. Report the current `scene`, `reason`, and any `request_id` to the user and hand over control. |

## Tactical & Scene Guidelines

- **Deckbuilding & Rewards (`rewards`, `card_reward`)**:
  - **Do not pick a card from every card reward.** Keep the deck focused and lean: evaluate each offer against the current core strategy, energy curve, draw consistency, and upcoming elites/bosses. Actively **skip (`跳过`)** mediocre, off-archetype, or redundant cards that would dilute draw quality—especially once Act 1 front-loaded damage is solved.
  - Only skip remaining rewards intentionally (`放弃剩余奖励`).
- **Map (`map`)**:
  - Use `nodes` and connections to plan ahead (e.g. routing to `Shop`, balancing elites/rest sites vs. HP). Repeated visits in the same act omit unchanged `nodes` (`map_unchanged: true`); call `observe({})` or `detail: "full"` if you need the full graph again.
  - Wait until `scene == "shop"` or `"shop_inventory"` before reporting shop arrival.
- **Events, Rest Sites, Treasure, Shops**:
  - Read event text and option descriptions carefully before committing.
  - Upgrade and removal confirmations (`confirm_upgrade` / `confirm_removal`) are auto-confirmed by the bridge unless `auto_rewards: false`.
  - Entering a shop automatically opens the shelf (`shop_inventory`); closing the shelf (`close_shop`) or spending down to no affordable items automatically leaves the shop.
- **Save-Scum / Room Restart (`restart_room`)**:
  - **SL is explicitly allowed** (and may be authorized for `spire-combat` in its tactical note) when a fight or event goes badly—e.g. avoidable heavy HP loss, fatal misplay, or a clearly superior opening line—within the per-room budget (max 2 restarts per room when QuickRestart is supported and the scene is restartable).
  - Always include a concise, specific `"plan"` string in `act` explaining what will be played differently on the next attempt.
  - After restarting, review `restart_summary` and `previous_plan`, and use `observe({"detail":"history","history_attempt":1})` only if needed.

## Recovery Commands (Only When Requested by the User)

In-game `F8` pauses automation safely. Only run recovery commands when the user asks to inspect or resume:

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
