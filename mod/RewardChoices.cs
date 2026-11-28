using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Godot;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Multiplayer.Game;
using MegaCrit.Sts2.Core.Nodes.Cards.Holders;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Nodes.Rewards;
using MegaCrit.Sts2.Core.Nodes.Screens;
using MegaCrit.Sts2.Core.Nodes.Screens.CardSelection;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Rewards;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;

namespace HelloSpire;

internal static class RewardChoices
{
    private static readonly Dictionary<ulong, (string Kind, Action Click)> Choices = new();
    private static readonly FieldInfo AlternativeTitle = typeof(NCardRewardAlternativeButton)
        .GetField("_optionName", BindingFlags.Instance | BindingFlags.NonPublic);
    private static readonly FieldInfo Clickable = typeof(NCardHolder)
        .GetField("_isClickable", BindingFlags.Instance | BindingFlags.NonPublic);

    public static void Reset() => Choices.Clear();

    public static void Register(ulong id, string action, Action click) => Choices[id] = (action, click);

    public static string Act(string kind, ulong id)
    {
        if (!Choices.TryGetValue(id, out var choice) || choice.Kind != kind)
            return "unavailable_reward_option";
        Choices.Clear();
        choice.Click();
        return null;
    }

    public static object Read(string attempt)
    {
        var screen = NOverlayStack.Instance?.Peek();
        if (screen is not (NRewardsScreen or NCardRewardSelectionScreen)) return null;
        var run = RunManager.Instance;
        var state = run.DebugOnlyGetState();
        if (run.NetService?.Type != NetGameType.Singleplayer || state?.CurrentRoom is not (CombatRoom or EventRoom or TreasureRoom or RestSiteRoom) ||
            state.Players.Count != 1 || NModalContainer.Instance?.OpenModal != null) return null;

        var player = state.Players[0];
        var options = new List<object>();
        ulong? proceedId = null;
        bool proceedIsSkip = false;
        bool unknownRewards = false;
        var root = (Control)screen;
        var controls = root.FindChildren("*", "", true, false).OfType<Control>()
            .Where(c => c.IsVisibleInTree() && !c.IsQueuedForDeletion()).ToArray();
        if (screen is NRewardsScreen)
        {
            foreach (var node in controls)
            {
                ulong id = node.GetInstanceId();
                if (node is NProceedButton proceed && proceed.IsEnabled)
                {
                    proceedId = id;
                    proceedIsSkip = proceed.IsSkip;
                    Register(id, "proceed", proceed.ForceClick);
                }
                else if (node is NRewardButton button && button.Reward is { } reward)
                {
                    bool known = reward is GoldReward or RelicReward or PotionReward or CardReward
                        or SpecialCardReward or CardRemovalReward or CardUpgradeReward;
                    if (!known && button.IsEnabled) unknownRewards = true;
                    bool enabled = button.IsEnabled && (reward is not PotionReward || player.HasOpenPotionSlots);
                    if (enabled) Choices[id] = ("claim_reward", button.ForceClick);
                    var specialCard = reward is SpecialCardReward ? BridgeScreens.Field(reward, "_card") as CardModel : null;
                    string description = reward.Description.GetFormattedText();
                    if (specialCard != null && !string.IsNullOrEmpty(specialCard.Title) && !description.Contains(specialCard.Title))
                        description = $"{description}（{specialCard.Title}）";
                    options.Add(new { option_id = id, action = "claim_reward", type = reward.GetType().Name,
                        name = specialCard?.Title,
                        item_id = reward is PotionReward p ? p.Potion?.Id.ToString()
                            : reward is RelicReward r ? r.Relic?.Id.ToString()
                            : specialCard?.Id.ToString(),
                        description, linked = reward.ParentRewardSet != null ? (bool?)true : null,
                        unknown = !known ? (bool?)true : null, enabled });
                }
            }
        }
        else if (screen is NCardRewardSelectionScreen)
        {
            foreach (var holder in controls.OfType<NCardHolder>().OrderBy(h => h.GetInstanceId()))
            {
                if (holder.CardModel is not { } card) continue;
                ulong id = holder.GetInstanceId();
                bool enabled = Clickable?.GetValue(holder) is true && holder.Hitbox.IsEnabled;
                if (enabled) Choices[id] = ("choose_card", () => holder.EmitSignal(NCardHolder.SignalName.Pressed, holder));
                options.Add(new { option_id = id, action = "choose_card", enabled, name = card.Title,
                    card_id = card.Id.ToString(), description = card.GetDescriptionForPile(PileType.Deck),
                    cost = card.EnergyCost.Canonical, costs_x = card.EnergyCost.CostsX, type = card.Type.ToString() });
            }
            foreach (var alternative in controls.OfType<NCardRewardAlternativeButton>().OrderBy(a => a.GetInstanceId()))
            {
                ulong id = alternative.GetInstanceId();
                string title = AlternativeTitle?.GetValue(alternative) as string;
                bool enabled = alternative.IsEnabled && !string.IsNullOrEmpty(title);
                if (enabled) Choices[id] = ("choose_alternative", alternative.ForceClick);
                options.Add(new { option_id = id, action = "choose_alternative", name = title, enabled });
            }
        }
        return new { scene = screen is NRewardsScreen ? "rewards" : "card_reward", attempt_id = attempt,
            options, unknown_rewards = unknownRewards, can_proceed = proceedId.HasValue, proceed_id = proceedId, proceed_is_skip = proceedIsSkip,
            gold = player.Gold, hp = player.Creature.CurrentHp, max_hp = player.Creature.MaxHp,
            potion_slots = player.PotionSlots.Select(p => p?.Id.ToString()).ToArray(),
            relics = player.Relics.Select(r => r.Title.GetFormattedText()).ToArray(),
            deck = player.Deck.Cards.Select(c => c.Title).ToArray() };
    }
}
