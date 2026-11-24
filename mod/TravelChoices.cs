using System.Collections.Generic;
using System.Linq;
using Godot;
using MegaCrit.Sts2.Core.Map;
using MegaCrit.Sts2.Core.Multiplayer.Game;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Nodes.Events;
using MegaCrit.Sts2.Core.Nodes.Rooms;
using MegaCrit.Sts2.Core.Nodes.Screens;
using MegaCrit.Sts2.Core.Nodes.Screens.Map;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;

namespace HelloSpire;

internal static class TravelChoices
{
    private static object Coord(MapCoord c) => new { col = c.col, row = c.row };

    public static object Read(string attempt)
    {
        var map = NMapScreen.Instance;
        bool mapOpen = map?.IsOpen == true;
        var room = NEventRoom.Instance;
        // Proceed can open an interactive map while the reward screen remains on the stack.
        if (mapOpen && NOverlayStack.Instance?.Peek() is { } overlay && !ReferenceEquals(overlay, map) &&
            !(overlay is NRewardsScreen && map.IsTravelEnabled))
            return new { scene = "modal_waiting", type = overlay.GetType().Name };
        if (!mapOpen && (room == null || !room.IsVisibleInTree())) return null;
        var run = RunManager.Instance;
        var state = run?.DebugOnlyGetState();
        if (state?.Players.Count != 1 || run.NetService?.Type != NetGameType.Singleplayer) return null;
        if (NModalContainer.Instance?.OpenModal != null) return new { scene = "modal_waiting" };
        if (!mapOpen && (NOverlayStack.Instance?.Peek() != null || state.CurrentRoom is not EventRoom))
            return null;

        var player = state.Players[0];
        var context = new
        {
            character = player.Character.Title.GetFormattedText(), ascension = state.AscensionLevel,
            hp = player.Creature.CurrentHp, max_hp = player.Creature.MaxHp, gold = player.Gold,
            relics = player.Relics.Select(r => r.Title.GetFormattedText()).ToArray(),
            deck = player.Deck.Cards.Select(c => c.Title).ToArray(),
            potions = player.PotionSlots.Select(p => p?.Id.ToString()).ToArray()
        };
        var options = new List<object>();
        if (mapOpen)
        {
            var nodes = new List<object>();
            foreach (var button in map.FindChildren("*", "", true, false).OfType<NMapPoint>())
            {
                if (!button.IsVisibleInTree() || button.IsQueuedForDeletion() || button.Point == null) continue;
                var point = button.Point;
                var coord = Coord(point.coord);
                nodes.Add(new { coord, type = point.PointType.ToString(),
                    children = point.Children.OrderBy(p => p.coord).Select(p => Coord(p.coord)).ToArray() });
                if (!map.IsTravelEnabled || map.IsTraveling || !button.IsEnabled ||
                    button.State != MapPointState.Travelable) continue;
                var id = button.GetInstanceId();
                RewardChoices.Register(id, "choose_map_node", button.ForceClick);
                options.Add(new { option_id = id, action = "choose_map_node", coord, type = point.PointType.ToString() });
            }
            return new { scene = "map", attempt_id = attempt, context, act = state.CurrentActIndex + 1,
                current = state.CurrentMapCoord is MapCoord c ? Coord(c) : null, nodes, options };
        }

        var buttons = room.FindChildren("*", "", true, false).OfType<NEventOptionButton>()
            .Where(b => b.IsVisibleInTree() && !b.IsQueuedForDeletion() && b.Option != null).ToArray();
        var dialogue = room.FindChildren("*", "", true, false).OfType<NAncientDialogueHitbox>()
            .FirstOrDefault(b => b.IsVisibleInTree() && b.IsEnabled && !b.IsQueuedForDeletion());
        foreach (var button in buttons)
        {
            var option = button.Option;
            var id = button.GetInstanceId();
            bool enabled = dialogue == null && button.IsEnabled && !option.IsLocked;
            if (enabled) RewardChoices.Register(id, "choose_event_option", button.ForceClick);
            options.Add(new { option_id = id, action = "choose_event_option", enabled,
                key = option.TextKey, title = option.Title?.GetFormattedText(), description = option.Description?.GetFormattedText(),
                relic = option.Relic?.HoverTip.Description, is_proceed = option.IsProceed });
        }
        if (dialogue != null)
        {
            var id = dialogue.GetInstanceId();
            RewardChoices.Register(id, "advance_dialogue", dialogue.ForceClick);
            options.Add(new { option_id = id, action = "advance_dialogue", enabled = true });
        }
        var model = buttons.FirstOrDefault()?.Event;
        return new { scene = "event_choice", attempt_id = attempt, context, options,
            dialogue_text = dialogue == null ? null : BridgeScreens.Field(room.Layout, "_currentDialogueLine")?.ToString(),
            visible_dialogue = dialogue == null ? null : room.FindChildren("*", "", true, false).OfType<RichTextLabel>()
                .Where(text => text.IsVisibleInTree()).Select(text => text.GetParsedText()).Where(text => text.Length > 0).ToArray(),
            title = model?.Title.GetFormattedText(), description = model?.Description?.GetFormattedText() };
    }
}
