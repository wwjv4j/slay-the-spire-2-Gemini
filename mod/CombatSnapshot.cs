using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Encodings.Web;
using System.Text.Json;
using Godot;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.HoverTips;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.MonsterMoves.Intents;
using MegaCrit.Sts2.Core.Multiplayer.Game;
using MegaCrit.Sts2.Core.Nodes.Combat;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Nodes.Screens.Map;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Runs;

namespace HelloSpire;

internal static class CombatSnapshot
{
    private const string Folder = @"G:\code\slaythespire\bridge";
    private const double CommandPollSeconds = 0.1;
    private const ulong SnapshotIntervalMs = 500;
    private static readonly string Session = Guid.NewGuid().ToString("N");
    private static readonly JsonSerializerOptions Json = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };
    private static string previous;
    private static CardModel[] previousHand = Array.Empty<CardModel>();
    private static string lastCommandJson;
    private static string lastError;
    private static int sequence;
    private static CombatState currentCombat;
    private static string attempt;
    private static bool canAct;
    private static bool canRestart;
    private static ulong nextSnapshot;
    private static bool refreshAfterCommand;
    private static bool awaitingCombatDecision;
    private static DateTime nextHeartbeat;
    private static bool takeoverKeyDown;
    private static FileStream instanceLock;

    public static void Start()
    {
        Directory.CreateDirectory(Folder);
        try { instanceLock = new FileStream(Path.Combine(Folder, "instance.lock"), FileMode.OpenOrCreate, System.IO.FileAccess.ReadWrite, FileShare.None); }
        catch (IOException ex) { GD.PushWarning("[HelloSpire] Bridge unavailable: " + ex.Message); return; }
        var timer = new Timer { WaitTime = CommandPollSeconds, ProcessMode = Node.ProcessModeEnum.Always };
        var tree = (SceneTree)Engine.GetMainLoop();
        tree.Root.AddChild(timer);
        tree.ProcessFrame += CheckTakeover;
        timer.Timeout += Poll;
        timer.Start();
        Poll();
    }

    private static void CheckTakeover()
    {
        bool down = Input.IsKeyPressed(Key.F8);
        if (down && !takeoverKeyDown)
        {
            try
            {
                Directory.CreateDirectory(Path.Combine(Folder, "control"));
                WriteJson("control/pause.json", new { reason = "player_takeover" });
            }
            catch (IOException ex) { GD.PushWarning("[HelloSpire] Pause failed: " + ex.Message); }
        }
        takeoverKeyDown = down;
    }

    private static void Poll()
    {
        try
        {
            ulong now = Time.GetTicksMsec();
            CardModel[] cards = null;
            if (now >= nextSnapshot || refreshAfterCommand || (awaitingCombatDecision && CombatDecisionChanged()))
                cards = RefreshSnapshot(now);

            if (DateTime.UtcNow >= nextHeartbeat)
            {
                var probe = Path.Combine(Folder, "control", "probe");
                WriteJson("heartbeat.json", new { session_id = Session, state_id = sequence, time = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
                    probe = File.Exists(probe) ? File.ReadAllText(probe) : null });
                nextHeartbeat = DateTime.UtcNow.AddSeconds(1);
            }
            string command = ReadChangedCommand();
            // Rebuild action registrations from the live scene before validating a new request.
            if (command != null)
                HandleCommand(command, cards ?? RefreshSnapshot(now));
            lastError = null;
        }
        catch (Exception ex)
        {
            if (ex.Message != lastError) GD.PushWarning("[HelloSpire] " + ex.Message);
            lastError = ex.Message;
        }
    }

    private static CardModel[] RefreshSnapshot(ulong now)
    {
        object state;
        CardModel[] cards;
        try
        {
            RoomJournal.Observe(Folder, Session);
            attempt = RoomJournal.Attempt;
            state = Read(out cards);
        }
        catch (Exception ex)
        {
            canAct = false;
            RewardChoices.Reset();
            cards = Array.Empty<CardModel>();
            state = new { scene = "snapshot_error", error = ex.Message };
        }

        var scene = JsonSerializer.SerializeToElement(state, Json);
        string sceneName = scene.GetProperty("scene").GetString();
        var context = sceneName == "snapshot_error" ? null : BridgeScreens.Context();
        canRestart = sceneName is ("combat_hand" or "event_choice" or "card_reward" or "rewards")
            && RoomJournal.CanRestart;
        var replay = RoomJournal.Info(canRestart);
        string content = JsonSerializer.Serialize(new { state = scene, replay, context }, Json);
        if (content != previous || !Enumerable.SequenceEqual<CardModel>(cards, previousHand, ReferenceEqualityComparer.Instance))
        {
            var snapshot = new
            {
                bridge_version = 4, session_id = Session, state_id = sequence + 1,
                captured_at = DateTimeOffset.Now, state, replay, context
            };
            WriteJson("state.json", snapshot);
            RoomJournal.Record("snapshot", snapshot);
            sequence++;
            previous = content;
            previousHand = cards;
        }

        nextSnapshot = now + SnapshotIntervalMs;
        awaitingCombatDecision = (refreshAfterCommand || awaitingCombatDecision) && sceneName == "combat_waiting";
        refreshAfterCommand = false;
        return cards;
    }

    private static bool CombatDecisionChanged()
    {
        var manager = CombatManager.Instance;
        var combat = manager?.DebugOnlyGetState();
        return combat == null || !manager.IsInProgress || !ReferenceEquals(combat, currentCombat) ||
            combat.Players.Count != 1 || CanPlay(manager, combat);
    }

    private static void WriteJson(string fileName, object value)
    {
        Directory.CreateDirectory(Folder);
        string path = Path.Combine(Folder, fileName);
        string temp = path + "." + Session + ".tmp";
        File.WriteAllText(temp, JsonSerializer.Serialize(value, Json));
        File.Move(temp, path, true);
    }

    private static string ReadChangedCommand()
    {
        string path = Path.Combine(Folder, "action.json");
        if (!File.Exists(path)) return null;
        try
        {
            using var stream = new FileStream(path, FileMode.Open, System.IO.FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var reader = new StreamReader(stream);
            string content = reader.ReadToEnd();
            return content == lastCommandJson ? null : content;
        }
        catch (FileNotFoundException) { return null; }
    }

    private static void HandleCommand(string content, CardModel[] cards)
    {
        lastCommandJson = content;

        PlayCardCommand command = null;
        string error;
        try
        {
            command = JsonSerializer.Deserialize<PlayCardCommand>(content);
            error = command == null || string.IsNullOrWhiteSpace(command.request_id)
                ? "invalid_command"
                : TryAct(command, cards);
        }
        catch (JsonException)
        {
            error = "invalid_command";
        }
        catch (Exception ex)
        {
            GD.PushWarning("[HelloSpire] Error submitting card: " + ex.Message);
            error = "game_error";
        }

        refreshAfterCommand = error == null;
        var result = new
        {
            request_id = command?.request_id, session_id = Session,
            requested_state_id = command?.state_id, state_id = sequence,
            status = error == null ? "queued" : "rejected", reason = error
        };
        if (command?.controller != null && Guid.TryParseExact(command.request_id, "N", out var id) && error != "already_submitted")
        {
            string name = "control/" + id.ToString("N") + ".result.json";
            if (!File.Exists(Path.Combine(Folder, name))) WriteJson(name, result);
        }
        WriteJson("action_result.json", result);
        RoomJournal.Record("command", new { command, error });
    }

    private static string TryAct(PlayCardCommand command, CardModel[] cards)
    {
        if (command.session_id != Session || command.state_id != sequence || command.attempt_id != attempt)
            return "stale_state";
        var control = Path.Combine(Folder, "control");
        var owner = Path.Combine(control, "owner");
        if (File.Exists(Path.Combine(control, "pause.json"))) return "player_takeover";
        if (command.controller != null || File.Exists(owner))
        {
            if (command.controller == null || !File.Exists(owner) || File.ReadAllText(owner) != command.controller ||
                command.expires_ms < DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()) return "control_expired";
            if (!Guid.TryParseExact(command.request_id, "N", out var request)) return "invalid_command";
            var marker = Path.Combine(control, request.ToString("N") + ".seen");
            if (File.Exists(marker)) return "already_submitted";
            using var claimed = new FileStream(marker, FileMode.CreateNew, System.IO.FileAccess.Write, FileShare.Read);
        }
        if (command.action == "restart_room")
        {
            if (!canRestart || !RoomJournal.CanRestart) return "restart_unavailable";
            previous = null;
            _ = RoomJournal.Restart();
            return null;
        }
        if (command.action is "claim_reward" or "choose_card" or "choose_alternative" or "proceed"
            or "choose_map_node" or "choose_event_option" or "advance_dialogue"
            or "open_chest" or "take_chest_relic" or "choose_rest_option" or "choose_upgrade" or "confirm_upgrade"
            or "open_shop" or "buy" or "close_shop" or "choose_removal" or "confirm_removal"
            or "singleplayer" or "standard_run" or "continue_run" or "select_character" or "change_ascension"
            or "embark" or "select_card" or "confirm_selection" or "use_potion")
            return RewardChoices.Act(command.action, command.option_id);
        if (!canAct) return "not_player_decision";
        if (command.action == "end_turn")
        {
            previous = null;
            PlayerCmd.EndTurn(currentCombat.Players[0], canBackOut: false);
            return null;
        }
        if (command.action != "play_card") return "unknown_action";
        if (command.slot < 0 || command.slot >= cards.Length) return "invalid_slot";

        CardModel card = cards[command.slot];
        if (command.card_id != card.Id.ToString()) return "card_changed";

        Creature target = null;
        if (command.target_id is uint targetId)
        {
            target = currentCombat.Creatures.FirstOrDefault(c => c.CombatId == targetId);
            if (target == null || !IsSelectableTarget(card, target)) return "invalid_target";
        }
        else if (!card.IsValidTarget(null))
        {
            return "target_required";
        }

        // Retire this snapshot even if an attempted enqueue fails or leaves the hand unchanged.
        previous = null;
        return card.TryManualPlay(target) ? null : "cannot_play";
    }

    private static object Read(out CardModel[] cards)
    {
        canAct = false;
        RewardChoices.Reset();
        cards = Array.Empty<CardModel>();
        if (BridgeScreens.Read(attempt, RunManager.Instance?.NetService?.Type == NetGameType.Singleplayer) is object screen) return screen;
        if (TravelChoices.Read(attempt) is object travel) return travel;
        if (RewardChoices.Read(attempt) is object rewards) return rewards;
        if (RoomChoices.Read(attempt) is object room) return room;
        var manager = CombatManager.Instance;
        var combat = manager?.DebugOnlyGetState();
        if (combat == null || !manager.IsInProgress)
        {
            currentCombat = null;
            return new { scene = "outside_combat" };
        }
        currentCombat = combat;
        var run = RunManager.Instance;
        if (combat.Players.Count != 1 || run.NetService?.Type != NetGameType.Singleplayer)
            return new { scene = "unsupported_multiplayer" };
        var player = combat.Players[0];
        var pcs = player.PlayerCombatState;
        if (!CanPlay(manager, combat))
            return new { scene = "combat_waiting", attempt_id = attempt, turn = pcs?.TurnNumber,
                side = combat.CurrentSide.ToString(), phase = pcs?.Phase.ToString(), can_end_turn = false };

        cards = pcs.Hand.Cards.ToArray();
        canAct = true;
        var potionOptions = new List<object>();
        for (int potionSlot = 0; potionSlot < player.PotionSlots.Count; potionSlot++)
        {
            var potion = player.PotionSlots[potionSlot];
            if (potion == null || potion.IsQueued || !potion.PassesCustomUsabilityCheck ||
                potion.Usage.ToString() == "Automatic") continue;
            bool chooseTarget = !potion.IsValidTarget(null);
            IEnumerable<Creature> targets = !chooseTarget ? new Creature[] { null } :
                combat.Creatures.Where(c => c.IsAlive && potion.IsValidTarget(c) && (potion.TargetType != TargetType.AnyEnemy || c.IsHittable));
            foreach (var target in targets)
            {
                ulong key = (ulong.MaxValue - (ulong)potionOptions.Count);
                var boundPotion = potion;
                var boundTarget = target;
                RewardChoices.Register(key, "use_potion", () => boundPotion.EnqueueManualUse(boundTarget));
                potionOptions.Add(new { option_id = key, action = "use_potion", potion_slot = potionSlot,
                    name = potion.Title.GetFormattedText(), potion_id = potion.Id.ToString(),
                    target = target?.Name, target_id = chooseTarget && target != null && target != player.Creature ? target.CombatId : null,
                    description = potion.HoverTip.Description, enabled = true });
            }
        }
        return new
        {
            scene = "combat_hand", attempt_id = attempt,
            turn = pcs.TurnNumber, side = combat.CurrentSide.ToString(), phase = pcs.Phase.ToString(),
            can_end_turn = true,
            seed = combat.RunState.Rng.StringSeed, floor = combat.RunState.TotalFloor,
            ascension = combat.RunState.AscensionLevel,
            encounter = combat.Encounter.Id.ToString(), round = combat.RoundNumber,
            player = Describe(player.Creature), gold = player.Gold,
            energy = pcs.Energy, max_energy = pcs.MaxEnergy, stars = pcs.Stars,
            options = potionOptions,
            relics = player.Relics.Select(DescribeRelic).ToArray(),
            allies = combat.Allies.Where(c => c != player.Creature).Select(Describe).ToArray(),
            enemies = combat.Enemies.Where(c => c.IsAlive).Select(c => new
            {
                creature = Describe(c),
                intents = c.Monster?.NextMove?.Intents.Select(i => DescribeIntent(i, combat, c)).ToArray()
            }).ToArray(),
            hand = cards.Select((card, slot) => DescribeCard(card, slot, combat)).ToArray(),
            draw_count = pcs.DrawPile.Cards.Count, discard_count = pcs.DiscardPile.Cards.Count
        };
    }

    private static bool CanPlay(CombatManager manager, CombatState combat)
    {
        var player = combat.Players[0];
        var pcs = player.PlayerCombatState;
        var hand = NPlayerHand.Instance;
        var run = RunManager.Instance;
        return run != null && pcs != null && hand != null && player.Creature.IsAlive && hand.CurrentMode == NPlayerHand.Mode.Play &&
            pcs.Phase == PlayerTurnPhase.Play && !manager.PlayerActionsDisabled && !manager.IsPaused &&
            !manager.IsExecutingCardOrPotionEffect(player) && !manager.IsPlayerReadyToEndTurn(player) &&
            !hand.IsInCardSelection && !hand.InCardPlay &&
            !run.ActionExecutor.IsRunning && !run.ActionQueueSet.AreAnyPlayerDrivenActionsBeingExecuted(false) &&
            NMapScreen.Instance?.IsOpen != true && NModalContainer.Instance?.OpenModal == null &&
            !(NOverlayStack.Instance?.ScreenCount > 0);
    }

    private static object Describe(Creature c) => new
    {
        id = c.CombatId, name = c.Name, hp = c.CurrentHp, max_hp = c.MaxHp, block = c.Block,
        powers = c.Powers.Select(p => new
        {
            id = p.Id.ToString(),
            name = p.Title.GetFormattedText(),
            amount = p.Amount,
            display_amount = p.IsVisible ? (int?)p.DisplayAmount : null,
            description = p.HoverTips.OfType<HoverTip>().FirstOrDefault().Description
        }).ToArray()
    };

    private static object DescribeRelic(RelicModel relic)
    {
        var tip = relic.HoverTip;
        return new
        {
            id = relic.Id.ToString(), name = tip.Title, description = tip.Description,
            counter = relic.ShowCounter ? (int?)relic.DisplayAmount : null,
            stack_count = relic.IsStackable ? (int?)relic.StackCount : null,
            used_up = relic.IsUsedUp, melted = relic.IsMelted
        };
    }

    private static object DescribeIntent(AbstractIntent intent, CombatState combat, Creature owner)
    {
        HoverTip? tip = intent.HasIntentTip ? intent.GetHoverTip(combat.PlayerCreatures, owner) : null;
        var attack = intent as AttackIntent;
        return new
        {
            type = intent.IntentType.ToString(),
            label = intent.GetIntentLabel(combat.PlayerCreatures, owner)?.GetFormattedText(),
            title = tip?.Title, description = tip?.Description,
            damage_per_hit = attack?.GetSingleDamage(combat.PlayerCreatures, owner),
            hits = attack?.Repeats
        };
    }

    private static object DescribeCard(CardModel card, int slot, CombatState combat)
    {
        bool chooseTarget = !card.IsValidTarget(null);
        var targets = chooseTarget
            ? combat.Creatures.Where(c => IsSelectableTarget(card, c)).Select(c => c.CombatId.Value).ToArray()
            : Array.Empty<uint>();
        return new
        {
            slot, id = card.Id.ToString(), instance = BridgeScreens.Instance(card), name = card.Title,
            description = card.GetDescriptionForPile(PileType.Hand),
            energy_cost = card.EnergyCost.GetWithModifiers(CostModifiers.All), costs_x = card.EnergyCost.CostsX,
            star_cost = card.GetStarCostWithModifiers(), stars_x = card.HasStarCostX,
            playable = chooseTarget ? targets.Length > 0 : card.CanPlayTargeting(null),
            target_type = card.TargetType.ToString(), target_ids = targets
        };
    }

    private static bool IsSelectableTarget(CardModel card, Creature target) =>
        target.CombatId.HasValue &&
        (card.TargetType != TargetType.AnyEnemy || target.IsHittable) &&
        card.CanPlayTargeting(target);

    private sealed record PlayCardCommand
    {
        public required string request_id { get; init; }
        public required string session_id { get; init; }
        public required int state_id { get; init; }
        public required string attempt_id { get; init; }
        public string action { get; init; } = "play_card";
        public ulong option_id { get; init; }
        public int slot { get; init; } = -1;
        public string card_id { get; init; }
        public uint? target_id { get; init; }
        public string controller { get; init; }
        public long expires_ms { get; init; }
    }
}
