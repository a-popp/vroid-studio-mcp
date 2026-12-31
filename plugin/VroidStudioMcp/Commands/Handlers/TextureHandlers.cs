using System;
using System.Collections;
using System.Collections.Generic;

namespace VroidStudioMcp;

/// <summary>texture_* commands: editable texture-layer discovery, PNG export/import, recolor and
/// layer properties. All mutation goes through native history commands (undoable). Ids come from
/// texture_groups/texture_layers and are session-local: they change when a preset is reimported,
/// so clients relist instead of caching.</summary>
public static class TextureHandlers
{
    // Texture edits rebuild asynchronously like parameter changes, but the engine does not guarantee
    // the same update signals. Wait for a rebuild to start (short probe — a trivial edit may finish
    // inside the execution frame), then for the engine-ready flags to clear, then a bounded settle.
    private static IEnumerator SettleTexture()
    {
        float t = 0f;
        bool started = VroidState._modelUpdating || !NativeCommands.IsEngineReady();
        while (!started && t < 1.5f)
        {
            t += UnityEngine.Time.unscaledDeltaTime; yield return null;
            started = VroidState._modelUpdating || !NativeCommands.IsEngineReady();
        }
        float u = 0f;
        while ((VroidState._modelUpdating || !NativeCommands.IsEngineReady()) && u < 10f)
        { u += UnityEngine.Time.unscaledDeltaTime; yield return null; }
        yield return CommandUtil.Pause(1f);
    }

    private static bool Guard(CommandDispatcher.Context ctx, out object context, out object model)
    {
        if (!NativeCommands.TryContext(out context, out model, out var error)) ctx.Error = error;
        return ctx.Error == null;
    }

    private static bool Run(CommandDispatcher.Context ctx, Func<object> work)
    {
        try { ctx.Result = work(); return true; }
        catch (Exception e) { ctx.Error = NativeCommands.Unwrap(e).Message; return false; }
    }

    public static IEnumerator Groups(CommandDispatcher.Context ctx)
    {
        if (ctx.Args.Length != 0) { ctx.Error = "usage: texture_groups"; yield break; }
        if (!Guard(ctx, out _, out _)) yield break;
        Run(ctx, () => TextureLayers.Groups());
        yield break;
    }

    public static IEnumerator Layers(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: texture_layers <group>";
        var group = CommandUtil.Arg(ctx, 0);
        if (group == null || ctx.Args.Length != 1) { ctx.Error = usage; yield break; }
        if (!Guard(ctx, out _, out _)) yield break;
        Run(ctx, () => TextureLayers.Layers(group));
        yield break;
    }

    public static IEnumerator BeginEdit(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: texture_begin_edit <group>";
        var group = CommandUtil.Arg(ctx, 0);
        if (group == null || ctx.Args.Length != 1) { ctx.Error = usage; yield break; }
        if (!Guard(ctx, out _, out _)) yield break;
        if (!Run(ctx, () => TextureLayers.BeginEdit(group))) yield break;
        yield return SettleTexture();
    }

    public static IEnumerator Export(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: texture_export <transferable> <image> <node> <path> [overwrite=true|false] [meta=true|false]";
        var transferable = CommandUtil.Arg(ctx, 0);
        var image = CommandUtil.Arg(ctx, 1);
        var node = CommandUtil.Arg(ctx, 2);
        var path = CommandUtil.Arg(ctx, 3);
        if (transferable == null || image == null || node == null || path == null || ctx.Args.Length > 6) { ctx.Error = usage; yield break; }
        bool overwrite = false, meta = false;
        var overwriteArg = CommandUtil.Arg(ctx, 4);
        if (overwriteArg != null && !ArgParse.Flag(overwriteArg, "overwrite", out overwrite, out var overwriteError, ("true", true), ("false", false)))
        { ctx.Error = $"texture_export: {overwriteError}"; yield break; }
        var metaArg = CommandUtil.Arg(ctx, 5);
        if (metaArg != null && !ArgParse.Flag(metaArg, "meta", out meta, out var metaError, ("true", true), ("false", false)))
        { ctx.Error = $"texture_export: {metaError}"; yield break; }
        if (!Guard(ctx, out _, out var model)) yield break;
        Run(ctx, () => TextureLayers.Export(model, transferable, image, node, path, overwrite, meta));
        yield break;
    }

    public static IEnumerator Import(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: texture_import <transferable> <image> <path> [node] [as_new_layer=true|false] (- for no node)";
        var transferable = CommandUtil.Arg(ctx, 0);
        var image = CommandUtil.Arg(ctx, 1);
        var path = CommandUtil.Arg(ctx, 2);
        if (transferable == null || image == null || path == null || ctx.Args.Length > 5) { ctx.Error = usage; yield break; }
        // Fixed positional slots (MCP passes nulls for unset trailing args): position 3 is the layer
        // to replace ("-" or empty = none), position 4 the as_new_layer flag. Mutually exclusive.
        var node = CommandUtil.Arg(ctx, 3);
        if (node != null && node.StartsWith("node=", StringComparison.OrdinalIgnoreCase)) node = node.Substring(5);
        if (string.IsNullOrEmpty(node) || node == "-") node = null;
        bool asNewLayer = false;
        var newArg = CommandUtil.Arg(ctx, 4);
        if (newArg != null && !ArgParse.Flag(newArg, "as_new_layer", out asNewLayer, out var newError, ("true", true), ("false", false)))
        { ctx.Error = $"texture_import: {newError}"; yield break; }
        if (asNewLayer && node != null) { ctx.Error = "texture_import: pass either a node to replace or as_new_layer=true, not both"; yield break; }
        if (!asNewLayer && node == null) { ctx.Error = "texture_import: missing node to replace (or as_new_layer=true)"; yield break; }
        if (!Guard(ctx, out var context, out var model)) yield break;
        if (!Run(ctx, () => TextureLayers.Import(context, model, transferable, image, node, path, asNewLayer))) yield break;
        yield return SettleTexture();
    }

    public static IEnumerator Recolor(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: texture_recolor <transferable> <image> <node> <r> <g> <b> [mode=multiply|colorize] [strength=0..1]";
        var transferable = CommandUtil.Arg(ctx, 0);
        var image = CommandUtil.Arg(ctx, 1);
        var node = CommandUtil.Arg(ctx, 2);
        var rs = CommandUtil.Arg(ctx, 3);
        var gs = CommandUtil.Arg(ctx, 4);
        var bs = CommandUtil.Arg(ctx, 5);
        if (transferable == null || image == null || node == null || rs == null || gs == null || bs == null || ctx.Args.Length > 8)
        { ctx.Error = usage; yield break; }
        if (!ArgParse.Float(rs, "r", out var r, out var rError, 0, 1)) { ctx.Error = $"texture_recolor: {rError}"; yield break; }
        if (!ArgParse.Float(gs, "g", out var g, out var gError, 0, 1)) { ctx.Error = $"texture_recolor: {gError}"; yield break; }
        if (!ArgParse.Float(bs, "b", out var b, out var bError, 0, 1)) { ctx.Error = $"texture_recolor: {bError}"; yield break; }
        string mode = "multiply";
        var modeArg = CommandUtil.Arg(ctx, 6);
        if (modeArg != null)
        {
            if (!ArgParse.Choice(modeArg, "mode", out var modeIndex, out var modeError, "multiply", "colorize"))
            { ctx.Error = $"texture_recolor: {modeError}"; yield break; }
            mode = new[] { "multiply", "colorize" }[modeIndex];
        }
        float strength = 1f;
        var strengthArg = CommandUtil.Arg(ctx, 7);
        if (strengthArg != null)
        {
            var s = strengthArg.StartsWith("strength=", StringComparison.OrdinalIgnoreCase) ? strengthArg.Substring(9) : strengthArg;
            if (!ArgParse.Float(s, "strength", out strength, out var strengthError, 0, 1))
            { ctx.Error = $"texture_recolor: {strengthError}"; yield break; }
        }
        if (!Guard(ctx, out var context, out var model)) yield break;
        if (!Run(ctx, () => TextureLayers.Recolor(context, model, transferable, image, node, r, g, b, mode, strength))) yield break;
        yield return SettleTexture();
    }

    public static IEnumerator SetLayer(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: texture_set_layer <transferable> <image> <node> <name|visibility|opacity> <value>";
        var transferable = CommandUtil.Arg(ctx, 0);
        var image = CommandUtil.Arg(ctx, 1);
        var node = CommandUtil.Arg(ctx, 2);
        var key = CommandUtil.Arg(ctx, 3);
        var value = CommandUtil.Arg(ctx, 4);
        if (transferable == null || image == null || node == null || key == null || value == null || ctx.Args.Length != 5)
        { ctx.Error = usage; yield break; }
        if (!Guard(ctx, out var context, out var model)) yield break;
        if (!Run(ctx, () => TextureLayers.SetLayer(context, model, transferable, image, node, key, value))) yield break;
        yield return SettleTexture();
    }
}
