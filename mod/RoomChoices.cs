using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Threading.Tasks;
using Godot;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Merchant;
using MegaCrit.Sts2.Core.Multiplayer.Game;
using MegaCrit.Sts2.Core.Nodes;
using MegaCrit.Sts2.Core.Nodes.Cards.Holders;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Nodes.GodotExtensions;
using MegaCrit.Sts2.Core.Nodes.RestSite;
using MegaCrit.Sts2.Core.Nodes.Screens.CardSelection;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Nodes.Screens.Shops;
using MegaCrit.Sts2.Core.Nodes.Rooms;
using MegaCrit.Sts2.Core.Nodes.Screens.TreasureRoomRelic;
using MegaCrit.Sts2.Core.Nodes.TreasureRooms;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;

namespace HelloSpire;

internal static class RoomChoices
{
    // Use the same asynchronous purchase path as the slot's mouse-release handler.
    private static readonly Func<NMerchantSlot, Task> SelectSlot = typeof(NMerchantSlot)
        .GetMethod("OnSelected", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance)
        .CreateDelegate<Func<NMerchantSlot, Task>>();
    private static bool buying;

    private static async void Purchase(NMerchantSlot slot)
    {
        if (buying) return;
        buying = true;
        try { await SelectSlot(slot); }
        catch (Exception ex) { GD.PushWarning("[HelloSpire] Purchase failed: " + ex.Message); }
        finally { buying = false; }
    }

    public static object Read(string attempt)
    {
        var run = RunManager.Instance;
        var state = run?.DebugOnlyGetState();
        if (state?.CurrentRoom is not (RestSiteRoom or TreasureRoom or MerchantRoom) ||
            run.NetService?.Type != NetGameType.Singleplayer || state.Players.Count != 1 ||
            NModalContainer.Instance?.OpenModal != null) return null;

        var overlay = NOverlayStack.Instance?.Peek();
        var shop = NRun.Instance?.MerchantRoom as NStandardMerchantRoom;
        if (state.CurrentRoom is MerchantRoom && shop == null) return null;
        bool removal = shop != null && overlay is NDeckCardSelectScreen;
        bool upgrade = state.CurrentRoom is RestSiteRoom && overlay is NDeckUpgradeSelectScreen;
        if (overlay != null && !upgrade && !removal) return null;
        bool browsing = shop?.Inventory?.IsOpen == true;
        if (shop != null && buying && !removal) return new { scene = "shop_waiting", attempt_id = attempt };
        Control root = upgrade || removal ? (Control)overlay : shop != null ? (browsing ? shop.Inventory : shop) : state.CurrentRoom is RestSiteRoom
            ? NRun.Instance?.RestSiteRoom : NRun.Instance?.TreasureRoom;
        if (root == null || !root.IsVisibleInTree()) return null;

        var player = state.Players[0];
        var options = new List<object>();
        var controls = root.FindChildren("*", "", true, false).OfType<Control>()
            .Where(c => c.IsVisibleInTree() && !c.IsQueuedForDeletion()).ToArray();
        bool confirming = (upgrade || removal) && controls.OfType<NConfirmButton>().Any(b => b.IsEnabled);
        void Add(Control control, string action, string name, string description, bool enabled, Action click, string instance = null)
        {
            ulong id = control.GetInstanceId();
            if (enabled) RewardChoices.Register(id, action, click);
            options.Add(new { option_id = id, action, name, description, enabled, instance });
        }
        if (upgrade || removal)
        {
            var deckOrder = new Dictionary<object, int>(ReferenceEqualityComparer.Instance);
            for (int i = 0; i < player.Deck.Cards.Count; i++)
                deckOrder[player.Deck.Cards[i]] = i;
            if (!confirming)
            {
                foreach (var holder in controls.OfType<NCardHolder>()
                    .Where(h => h.CardModel is { } card && (removal ? card.IsRemovable : card.IsUpgradable) && deckOrder.ContainsKey(card))
                    .OrderBy(h => deckOrder[h.CardModel])
                    .ThenBy(h => h.GetInstanceId()))
                {
                    var card = holder.CardModel;
                    Add(holder, removal ? "choose_removal" : "choose_upgrade", card.Title, card.GetDescriptionForPile(PileType.Deck),
                        holder.Hitbox?.IsEnabled == true, () => holder.EmitSignal(NCardHolder.SignalName.Pressed, holder), BridgeScreens.Instance(card));
                }
            }
            foreach (var confirm in controls.OfType<NConfirmButton>().OrderBy(c => c.GetInstanceId()))
                Add(confirm, removal ? "confirm_removal" : "confirm_upgrade", removal ? "确认删牌" : "确认升级", null, confirm.IsEnabled, confirm.ForceClick);
        }
        else foreach (var node in controls)
        {
            if (browsing && node is NMerchantSlot slot && slot.Entry is { IsStocked: true } entry)
            {
                var item = entry switch
                {
                    MerchantCardEntry cardEntry => ("card", cardEntry.CreationResult.Card.Title,
                        cardEntry.CreationResult.Card.GetDescriptionForPile(PileType.Deck)),
                    MerchantRelicEntry relicEntry => ("relic", relicEntry.Model.HoverTip.Title, relicEntry.Model.HoverTip.Description),
                    MerchantPotionEntry potionEntry => ("potion", potionEntry.Model.HoverTip.Title, potionEntry.Model.HoverTip.Description),
                    MerchantCardRemovalEntry => ("removal", "删牌", "选择一张可移除的牌"),
                    _ => default
                };
                if (item.Item1 == null) continue;
                bool enabled = slot.Hitbox.IsEnabled && entry.EnoughGold &&
                    (entry is not MerchantPotionEntry || player.HasOpenPotionSlots);
                ulong id = slot.GetInstanceId();
                if (enabled) RewardChoices.Register(id, "buy", () => Purchase(slot));
                options.Add(new { option_id = id, action = "buy", type = item.Item1, name = item.Item2,
                    item_id = entry switch {
                        MerchantCardEntry c => c.CreationResult.Card.Id.ToString(),
                        MerchantPotionEntry p => p.Model.Id.ToString(),
                        MerchantRelicEntry r => r.Model.Id.ToString(), _ => null },
                    description = item.Item3, price = entry.Cost, enabled });
                continue;
            }
            if (browsing && node is NBackButton back)
                Add(back, "close_shop", "收起货架", null, back.IsEnabled, back.ForceClick);
            if (!browsing && shop != null && node == shop.MerchantButton)
                Add(shop.MerchantButton, "open_shop", "查看商品", null, shop.MerchantButton.IsEnabled, shop.MerchantButton.ForceClick);
            if (node is NProceedButton proceed)
                Add(proceed, "proceed", proceed.IsSkip ? "跳过" : "继续", null, proceed.IsEnabled, proceed.ForceClick);
            else if (node is NTreasureButton chest)
                Add(chest, "open_chest", "打开宝箱", null, chest.IsEnabled, chest.ForceClick);
            else if (node is NTreasureRoomRelicHolder relic && relic.Relic?.Model is { } model)
                Add(relic, "take_chest_relic", model.Title.GetFormattedText(), model.HoverTip.Description,
                    relic.IsEnabled, relic.ForceClick);
            else if (node is NRestSiteButton rest && rest.Option is { } option)
                Add(rest, "choose_rest_option", option.Title.GetFormattedText(), option.Description.GetFormattedText(),
                    rest.IsEnabled && option.IsEnabled, rest.ForceClick);
        }
        return new { scene = removal ? "shop_removal" : shop != null ? (browsing ? "shop_inventory" : "shop") :
                upgrade ? "rest_upgrade" : state.CurrentRoom is RestSiteRoom ? "rest_site" : "treasure",
            attempt_id = attempt, options, hp = player.Creature.CurrentHp, max_hp = player.Creature.MaxHp,
            gold = player.Gold, potion_slots = player.PotionSlots.Select(p => p?.Id.ToString()).ToArray(),
            deck = player.Deck.Cards.Select(c => c.Title).ToArray(),
            relics = player.Relics.Select(r => r.Title.GetFormattedText()).ToArray() };
    }
}
