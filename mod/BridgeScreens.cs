using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using Godot;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Nodes;
using MegaCrit.Sts2.Core.Nodes.Cards.Holders;
using MegaCrit.Sts2.Core.Nodes.Combat;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Nodes.GodotExtensions;
using MegaCrit.Sts2.Core.Nodes.Screens.CharacterSelect;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Runs;

namespace HelloSpire;

internal static class BridgeScreens
{
    private static readonly ConditionalWeakTable<CardModel, string> Instances = new();
    public static string Instance(CardModel card) => Instances.GetValue(card, _ => Guid.NewGuid().ToString("N"));

    internal static object Field(object obj, string name)
    {
        for (var type = obj?.GetType(); type != null; type = type.BaseType)
        {
            var field = type.GetField(name, BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public | BindingFlags.DeclaredOnly);
            if (field != null) return field.GetValue(obj);
        }
        return null;
    }

    public static object Context()
    {
        var manager = RunManager.Instance;
        var run = manager?.DebugOnlyGetState();
        if (run?.Players.Count != 1) return null;
        var player = run.Players[0];
        return new {
            run_id = $"{Field(manager, "_startTime")}/{run.Rng.StringSeed}/{player.Character.Id}",
            floor = run.TotalFloor, act = run.CurrentActIndex, coord = run.CurrentMapCoord?.ToString(),
            position = run.CurrentMapCoord is { } pos ? new { col = pos.col, row = pos.row } : null,
            room = run.CurrentRoom?.GetType().Name,
            hp = player.Creature.CurrentHp, gold = player.Gold,
            deck = player.Deck.Cards.Select(c => new { instance = Instance(c), id = c.Id.ToString(), name = c.Title, level = c.CurrentUpgradeLevel }).ToArray(),
            potions = player.PotionSlots.Select(p => p?.Id.ToString()).ToArray(),
            relics = player.Relics.Select(r => r.Id.ToString()).ToArray(),
            relic_details = player.Relics.Select(r => {
                var tip = r.HoverTip;
                return new { id = r.Id.ToString(), name = tip.Title, description = tip.Description };
            }).ToArray()
        };
    }

    public static object Read(string attempt, bool singleplayer)
    {
        var top = NOverlayStack.Instance?.Peek();
        var menu = NGame.Instance?.MainMenu;
        if (NModalContainer.Instance?.OpenModal is { } modal)
            return new { scene = "modal_waiting", type = modal.GetType().Name };
        if (top?.GetType().Name == "NGameOverScreen")
        {
            var history = Field(top, "_history");
            var win = history?.GetType().GetProperty("Win")?.GetValue(history) as bool?;
            return new { scene = win.HasValue ? (win.Value ? "victory" : "defeat") : "result_waiting", attempt_id = attempt };
        }
        var options = new List<object>();
        void Add(object candidate, string action, string name)
        {
            if (candidate is not NClickableControl button || !button.IsVisibleInTree() || !button.IsEnabled || button.IsQueuedForDeletion()) return;
            var id = button.GetInstanceId();
            RewardChoices.Register(id, action, button.ForceClick);
            options.Add(new { option_id = id, action, name, enabled = true });
        }
        if (menu?.IsVisibleInTree() == true && top == null && RunManager.Instance?.DebugOnlyGetState() == null)
        {
            var sub = menu.SubmenuStack?.Peek();
            if (sub == null)
            {
                Add(Field(menu, "_continueButton"), "continue_run", "继续存档");
                if (options.Count == 0) Add(Field(menu, "_singleplayerButton"), "singleplayer", "单人游戏");
                return new { scene = "main_menu", attempt_id = attempt, options };
            }
            if (sub.GetType().Name == "NSingleplayerSubmenu")
            {
                Add(Field(sub, "_standardButton"), "standard_run", "标准模式");
                return new { scene = "singleplayer_menu", attempt_id = attempt, options };
            }
            if (sub is NCharacterSelectScreen characters)
            {
                if (characters.Lobby?.NetService?.Type != MegaCrit.Sts2.Core.Multiplayer.Game.NetGameType.Singleplayer)
                    return new { scene = "unsupported_lobby" };
                foreach (var b in characters.FindChildren("*", "", true, false).OfType<NCharacterSelectButton>())
                    if (!b.IsLocked && !b.IsSelected) Add(b, "select_character", b.Character?.Id.ToString() ?? "随机");
                var panel = Field(sub, "_ascensionPanel");
                Add(Field(panel, "_leftArrow"), "change_ascension", "降低进阶");
                Add(Field(panel, "_rightArrow"), "change_ascension", "提高进阶");
                Add(Field(sub, "_embarkButton"), "embark", "出发");
                return new { scene = "character_select", attempt_id = attempt, options,
                    selected = (Field(sub, "_selectedButton") as NCharacterSelectButton)?.Character?.Id.ToString(),
                    ascension = panel?.GetType().GetProperty("Ascension")?.GetValue(panel) };
            }
            return new { scene = "menu_waiting", type = sub.GetType().Name };
        }
        if (!singleplayer) return null;
        var room = RunManager.Instance.DebugOnlyGetState()?.CurrentRoom;
        var hand = NPlayerHand.Instance;
        Control root = top as Control;
        bool handSelection = top == null && hand?.IsInCardSelection == true;
        if (handSelection) root = hand;
        else if (root == null || !root.GetType().Namespace.EndsWith(".CardSelection") ||
            root.GetType().Name == "NCardRewardSelectionScreen" ||
            (room?.GetType().Name == "MerchantRoom" && root.GetType().Name == "NDeckCardSelectScreen") ||
            (room?.GetType().Name == "RestSiteRoom" && root.GetType().Name == "NDeckUpgradeSelectScreen")) return null;
        var selected = (Field(root, "_selectedCards") as IEnumerable)?.Cast<object>().Select(c =>
            c is CardModel card ? Instance(card) : c is NCardHolder h && h.CardModel != null ? Instance(h.CardModel) : null).ToArray();
        var controls = root.FindChildren("*", "", true, false).OfType<Control>()
            .Where(c => c.IsVisibleInTree() && !c.IsQueuedForDeletion()).ToArray();
        foreach (var holder in controls.OfType<NCardHolder>().OrderBy(h => h.GetInstanceId()))
        {
            if (holder.CardModel is { } card && holder.Hitbox.IsEnabled && Field(holder, "_isClickable") is true &&
                (!handSelection || Field(root, "_currentSelectionFilter") is not Func<CardModel, bool> filter || filter(card)))
            {
                var id = holder.GetInstanceId();
                RewardChoices.Register(id, "select_card", () => holder.EmitSignal(NCardHolder.SignalName.Pressed, holder));
                options.Add(new { option_id = id, action = "select_card", name = card.Title, instance = Instance(card),
                    description = card.GetDescriptionForPile(MegaCrit.Sts2.Core.Entities.Cards.PileType.Hand), enabled = true });
            }
        }
        var selectConfirm = Field(root, "_selectModeConfirmButton");
        foreach (var control in controls.Where(c => c is NConfirmButton || ReferenceEquals(c, selectConfirm)).OrderBy(c => c.GetInstanceId()))
            Add(control, "confirm_selection", "确认选择");
        var prefs = Field(root, "_prefs");
        return new { scene = "card_selection", attempt_id = attempt, options, selected,
            prompt = (Field(root, "_selectionHeader") as RichTextLabel)?.Text ?? (Field(root, "_infoLabel") as RichTextLabel)?.Text,
            min = prefs?.GetType().GetProperty("MinSelect")?.GetValue(prefs),
            max = prefs?.GetType().GetProperty("MaxSelect")?.GetValue(prefs) };
    }
}
