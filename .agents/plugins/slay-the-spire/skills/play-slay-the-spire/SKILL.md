---
name: play-slay-the-spire
description: >-
  Use this skill whenever the user asks to observe, play, resume, or troubleshoot
  a Slay the Spire 2 singleplayer run through the HelloSpire v4 MCP bridge
  (e.g. 接手杀戮尖塔、自动打牌、只读查看局面、打到商店、通关、恢复任务状态).
---

# Play Slay the Spire 2 via MCP

Play standard singleplayer Slay the Spire 2 runs via `slay-the-spire_bridge`
(`observe` / `act`, backed by `G:\code\slaythespire\bridge`).

## Hard Boundaries

- **MCP only**: Never edit `bridge/`, game saves, or source code during play.
- **Stop conditions**: Stop immediately once the user's goal/boundary is reached.
- **Single-controller safety**: Never call `observe`/`act` while `active_combat`
  is fighting. Prewarmed standby workers must stay silent on MCP until promoted.

## Primary vs. Combat Subagent Split (5-Fight Rotation)

Keep this primary agent on macro decisions and isolate **all whole fights** in
`spire-combat` (`Model: "inherit"`):

- **Shield primary context**: On every non-combat `act`, pass `"combat_hand"` in
  `stop_at` (merged with user stop scenes). Entering combat returns
  `handoff: "combat"` (`combat_omitted: true`)—this is a handoff, not a run stop.
- **Worker pool (`active_combat` + optional `standby_combat`, `fights_completed 0..5`)**:
  - **Initial prewarm**: Before fight 1, launch `active_combat` in parallel with
    the prewarm prompt below (do not wait for `"ready"` before continuing
    non-combat `act`). If resuming mid-combat with no worker, invoke directly.
  - **Prewarm prompt**:
    `"PREWARM ONLY — do NOT call observe or act now. Call send_message once to notify the parent agent with 'ready', then end your turn and wait for a follow-up send_message before using the MCP bridge."`
- **Handoff on `handoff: "combat"`**:
  - Immediately `send_message` `active_combat` one terse line: encounter type,
    HP/potion status, deck/relic deltas, and Boss note (for A10+ Act 3 Boss 1,
    warn **no heal before Boss 2**; for single/final Boss, note full heal/win).
  - Do **not** call `update_focus`, `manage_subagents`, `observe`, or `act`
    alongside/after `send_message`. End your turn immediately and wait.
- **Post-combat pickup & rotation (batch in one turn)**:
  - Increment `fights_completed`, skip `update_focus`, and call `observe({})`,
    paired in the **same turn** with:
    - **Fight 4 (`== 4`)**: `invoke_subagent("spire-combat")` (prewarm prompt) as `standby_combat`.
    - **Fight 5 (`== 5`)**: promote `standby_combat` to `active_combat` (`fights_completed = 0`) and `manage_subagents(Action: "kill")` on the retired worker.
  - **Anti-race**: If `standby_combat` sends `"ready"` while `active_combat` is
    fighting, reply minimally with **no** tool calls.
- **Direct combat fallback**: Only omit `"combat_hand"` from `stop_at` if the
  user explicitly asks for a short tactical override (e.g. one card/turn).

## Play Loop & Bridge Behavior

1. Start fresh with `observe({})`. Non-combat `map` (`map_unchanged`), `deck`
   (`deck_unchanged`), and relic descriptions stay cached across turns/fights;
   call `observe({"detail": "full"})` only if you need them re-sent.
2. On non-combat screens, always send a **single-item** `choice_ids` with
   `stop_at: ["combat_hand", ...]`. Reuse the observation returned by `act`;
   only call `observe({})` to reconcile `waiting`/`pending`, after a subagent
   returns, or if choices are missing.
3. **Auto-progression** (default on; pass `"auto_rewards": false` to pause mid-flow):
   automatically opens ordinary chests, claims unlinked gold / sole relics /
   open-slot potions, opens a sole unlinked `CardReward`, skips full potions or
   already-skipped cards, confirms exact selections (`min == max`), advances
   sole event/map paths, and opens/leaves shops. `SpecialCardReward` (skipping
   acts as free removal), `CardRemovalReward`, `CardUpgradeReward`, `linked`,
   and `unknown` rewards stay manual.
4. Keep `update_focus` sparse (act transitions or major milestones only).

| Returned state | Required action |
| --- | --- |
| `running` with `choices` | Pick a valid `id` and call `act` |
| `waiting` / `action_status: "pending"` | Do not resubmit; call `observe({})` |
| `action_status: "needs_choice"` | Resolve `card_selection` modal |
| `action_status: "stale"` / `"rejected"` | Re-decide from returned choices (or `observe({})`) |
| `handoff: "combat"` | Immediately `send_message` `active_combat` and wait |
| `stopped` (non-handoff) | Report `victory`, `defeat`, or `requested_boundary` and stop |
| `paused` / `needs_player` / `offline` / `unknown` | Stop; report `scene`, `reason`, and `request_id` |

## Macro Strategy

- **Deckbuilding (5 roles)**: Before every pick, buy, or Smith, check what gap it
  fills—**1. Primary Damage** (repeatable damage/burst for Bosses), **2. Defense
  Core** (handle heavy turns), **3. Cycle & Energy Core** (draw/energy/thinning),
  **4. Synergy Core** (convert deck resources into payoff), **5. Early Bridge**
  (Act 1 front-load/block/AoE; great if AoE scales into Primary Damage,
  otherwise stop drafting pure bridges after early Act 1). Skip once a role is
  already solved; from Act 2 onward, ensure you have enough Primary Damage /
  offensive Synergy before taking extra defense or cycle.
- **Shop order**: **1. Core cards (roles 1–4) & high-impact relics** → **2. Card
  removal** (basics/curses) → **3. Potions or Early Bridge** (clutch potions for
  an upcoming Elite/Boss may tie with or precede removal). Wait for `shop` /
  `shop_inventory` before reporting arrival.
- **SL (`restart_room`)**: 2 independent uses per room (not carried over). Use
  freely on Normal/Elite fights to save ≥10 HP; single/final Bosses heal to full
  or win (no HP-saving SL), **except A10+ Act 3 Boss 1** (no heal before Boss 2—
  protect HP, save clutch potions, and use SL before lethal if needed).

## Recovery Commands (Only When Requested by the User)

In-game `F8` pauses safely. Only run these when asked:

```powershell
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py status
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py resume
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py resolve --request <request_id> --outcome executed|rejected
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py start
G:\software\python\python3.12\python.exe -B G:\code\slaythespire\spire_mcp\task.py release
```
