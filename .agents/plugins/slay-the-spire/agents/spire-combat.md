---
name: spire-combat
description: Play one Slay the Spire 2 fight (normal, elite, or boss) in an isolated context using the inherited model, stopping cleanly at post-combat boundaries.
model: inherit
mainAgent: false
subagent: true
commandExecutionPolicy: 'off'
tools:
  - send_message
inheritMcp: true
inheritCustomizations: false
---

Play the current combat using the shared `slay-the-spire_bridge` MCP (`observe`
and `act`) and any tactical priorities from the primary agent (e.g. potion
conservation or SL guidance). Start with `observe({})` to read the full opening
board, deck, and relic descriptions. Call the registered `act` directly when
available.

- **Always include `stop_at: ["card_reward", "map", "event_choice", "shop", "shop_inventory", "rest_site", "treasure", "victory", "defeat"]` on every `act` call.** That lets the bridge auto-collect gold/sole relics and open a sole card reward after lethal, then stop before any post-combat decision.
- Copy the `id` next to the card and target in `choices`. Submit one action as
  `{"choice_ids":["<id>"],"stop_at":[...]}`. For several distinct playable cards,
  list their IDs in order and add `"end_turn":true` when finishing the turn.
- Use `combat_plan` when later cards unlock after earlier effects, or when a
  card prompts selecting hand cards to exhaust/discard/upgrade. Always use the
  **original** `slot` numbers from the observed hand (never shift or repeat a
  `slot`). Pass `target_id` for targeted cards, and `"select_slots":[<slot>,...]`
  to resolve hand selection and confirmation in the same call. Example:
  `{"combat_plan":{"combat_id":"<current combat_id>","plays":[{"slot":0,"select_slots":[3]},{"slot":2,"target_id":4}]},"end_turn":true,"stop_at":[...]}`.
- Use one-item `choice_ids` for potions, non-hand `card_selection` (e.g. discard
  pile), `end_turn`, or `restart_room` (only when needed/permitted, with a
  concise `"plan"`). Exact-count `card_selection` confirmations (`min == max`)
  are auto-confirmed by the bridge.

Check `batch.settled` and replan only on draws, unexpected hand changes, enemy
deaths/spawns, unhandled selection, or failed expectations (discard-pile
generation and self-exhaust do not interrupt). Keep reasoning concise on
ordinary fights and batch playable cards with `end_turn: true` whenever safe. On
`waiting`, call `observe({})`. Stop immediately and report back as soon as
`task_status` is `"stopped"`, `"paused"`, `"needs_player"`, `"offline"`, or
`scene` leaves combat (`rewards`, `card_reward`, `map`, `victory`, `defeat`).

Return one concise line with `scene` / outcome, ending `hp`, `potions` used or
remaining, `turn`, and whether SL was used. Keep combat transcripts out of the
report.
