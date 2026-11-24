using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Threading.Tasks;
using Godot;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Combat.History;
using MegaCrit.Sts2.Core.Combat.History.Entries;
using MegaCrit.Sts2.Core.Multiplayer.Game;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;

namespace HelloSpire;

internal static class RoomJournal
{
    private static readonly JsonSerializerOptions Json = new() { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };
    private static AbstractRoom room;
    private static CombatHistory history;
    private static CombatHistoryEntry lastEntry;
    private static string file;
    private static int initialHp;
    private static Func<bool> allowed;
    private static Func<Task> restart;
    private static bool loading;
    private static long finishedCards;
    private static string lastFinishedInstance;
    public static string Attempt { get; private set; }
    public static bool CanRestart => file != null && !loading && allowed?.Invoke() == true;

    public static void Observe(string folder, string session)
    {
        var run = RunManager.Instance;
        var state = run?.DebugOnlyGetState();
        var next = run?.NetService?.Type == NetGameType.Singleplayer && state?.Players.Count == 1
            ? state.CurrentRoom : null;
        if (next is not (CombatRoom or EventRoom)) next = null;
        if (!ReferenceEquals(next, room))
        {
            if (history != null) history.Changed -= RecordHistory;
            history = null;
            lastEntry = null;
            room = next;
            Attempt = null;
            file = null;
            finishedCards = 0;
            lastFinishedInstance = null;
            if (room != null)
            {
                var key = new { seed = state.Rng.StringSeed, act = state.CurrentActIndex, floor = state.TotalFloor,
                    coord = state.CurrentMapCoord?.ToString(), room = room.GetType().Name,
                    character = state.Players[0].Character.Id.ToString(), ascension = state.AscensionLevel };
                var hash = Convert.ToHexString(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(key)))[..24];
                string dir = Path.Combine(folder, "history", hash);
                Directory.CreateDirectory(dir);
                Attempt = Guid.NewGuid().ToString("N");
                file = Path.Combine(dir, Attempt + ".jsonl");
                initialHp = state.Players[0].Creature.CurrentHp;
                Record("room_start", new { key, session, initial_hp = initialHp });
                var type = AppDomain.CurrentDomain.GetAssemblies().Select(a => a.GetType("QuickRestart.QuickRestartCode.Restarter"))
                    .FirstOrDefault(t => t != null);
                const BindingFlags flags = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static;
                allowed = type?.GetMethod("CanRestart", flags)?.CreateDelegate<Func<bool>>();
                restart = type?.GetMethod("RestartRoomAsync", flags)?.CreateDelegate<Func<Task>>();
                if (restart == null) allowed = null;
            }
        }
        var manager = CombatManager.Instance;
        if (file != null && manager?.IsInProgress == true && history != manager.History)
        {
            if (history != null) history.Changed -= RecordHistory;
            history = manager.History;
            lastEntry = null;
            history.Changed += RecordHistory;
            RecordHistory();
        }
    }

    private static void RecordHistory()
    {
        try
        {
            var entries = history.Entries.ToArray();
            int start = Array.LastIndexOf(entries, lastEntry) + 1;
            foreach (var entry in entries.Skip(start))
            {
                if (entry is CardPlayFinishedEntry finished)
                {
                    finishedCards++;
                    lastFinishedInstance = BridgeScreens.Instance(finished.CardPlay.Card);
                }
                Record("combat_event", new { type = entry.GetType().Name, detail = entry.HumanReadableString,
                    drawn_card = (entry as CardDrawnEntry)?.Card.Id.ToString() });
                lastEntry = entry;
            }
            if (entries.Length == 0) lastEntry = null;
        }
        catch (Exception ex) { GD.PushWarning("[HelloSpire] Combat history: " + ex.Message); }
    }

    public static object Info(bool canRestart) => file == null ? null : new
    {
        file, attempt_id = Attempt, can_restart = canRestart, restarting = loading, initial_hp = initialHp,
        finished_cards = finishedCards, last_finished_instance = lastFinishedInstance,
        hp_lost = initialHp - RunManager.Instance.DebugOnlyGetState().Players[0].Creature.CurrentHp
    };

    public static void Record(string kind, object data)
    {
        if (file != null) Append(file, kind, data);
    }

    private static void Append(string path, string kind, object data) =>
        File.AppendAllText(path, JsonSerializer.Serialize(new { time = DateTimeOffset.Now, kind, data }, Json) + System.Environment.NewLine);

    public static async Task Restart()
    {
        string path = file;
        loading = true;
        try
        {
            Append(path, "restart_requested", null);
            await restart();
            Append(path, "restart_returned", null);
        }
        catch (Exception ex)
        {
            GD.PushWarning("[HelloSpire] Restart: " + ex.Message);
            Append(path, "restart_error", ex.Message);
        }
        finally { loading = false; }
    }
}
