using Godot;
using MegaCrit.Sts2.Core.Modding;

namespace HelloSpire;

[ModInitializer(nameof(Initialize))]
public static class HelloSpireMod
{
    public static void Initialize() => Callable.From(CombatSnapshot.Start).CallDeferred();
}
