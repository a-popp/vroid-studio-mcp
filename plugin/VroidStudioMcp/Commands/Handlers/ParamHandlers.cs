using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using static VroidStudioMcp.Interop;

namespace VroidStudioMcp;

/// <summary>set_param/set_params: address parameters of a category by index/path/name and apply them.</summary>
public static class ParamHandlers
{
    public const string HairGlobalWarning = "Global hair Main/Emission overrides the corresponding colors across non-Base hair, including custom per-material colors. Use per-material editing to preserve distinct hair colors.";

    // Address a parameter by index or name. section/category are REQUIRED on purpose: a shorter form
    // that reuses the "last entered category" was deliberately removed - hidden state makes correctness
    // depend on call history and can silently write to the wrong category after a rebuild/re-enter.
    public static IEnumerator Set(CommandDispatcher.Context ctx)
    {
        var section = CommandUtil.ResolveSectionArg(ctx, 0, "usage: set_param <section> <category> <index|name> <value>"); var tab = CommandUtil.Arg(ctx, 1); var sel = CommandUtil.Arg(ctx, 2); var value = CommandUtil.Arg(ctx, 3);
        if (section == null) yield break;
        if (tab == null || sel == null || value == null)
        { ctx.Error = "usage: set_param <section> <category> <index|name> <value>"; yield break; }
        yield return CommandUtil.EnterSection(section);
        var category = CommandUtil.EnterCategory(section, tab);
        if (category == null) { ctx.Error = $"no tab '{tab}'{CommandUtil.TabHint(section)}"; yield break; }
        yield return CommandUtil.Pause(0.6f);
        var list = Parameters.Build(section, tab, category);

        if (!ResolveParam(list, sel, section, tab, out var param, out var resolveError))
        { ctx.Error = resolveError; yield break; }
        if (!PrepareValue(param, value, out var invokeArg, out var echoValue, out var clamped, out var valueError))
        { ctx.Error = valueError; yield break; }

        Signals.Arm();
        Invoke(param.Target, param.Kind == "color" ? param.Setter ?? "set_Color" : param.Kind == "combined" ? "set_CombinedValue" : "set_Value", invokeArg);
        yield return CommandUtil.Settle(1.5f);
        var result = new Dictionary<string, object> { ["index"] = param.Index, ["label"] = param.Label, ["value"] = echoValue };
        if (clamped) result["clamped"] = true;
        if (param.ColorId == "Hair|Main" || param.ColorId == "Hair|Emission") result["warning"] = HairGlobalWarning;
        ctx.Result = result;
    }

    // Validate-then-apply batch of same-category parameter changes. ALL selectors and values are
    // validated before the first setter runs, so a bad entry never produces a partial batch; a
    // setter that fails mid-apply reports the honest applied prefix. While the setters run the
    // native VRoidCoreModelUpdater is held disabled so the engine coalesces the batch into one
    // rebuild instead of N (mcjo79-style); the hold scope contains no yields, so the updater is
    // re-enabled deterministically even when the coroutine is abandoned afterwards. The result
    // reports native_rebuilds_suppressed honestly (false when no updater was found to hold).
    public static IEnumerator SetMany(CommandDispatcher.Context ctx)
    {
        const string usage = "usage: set_params <section> <category> <changes_json>";
        var section = CommandUtil.ResolveSectionArg(ctx, 0, usage);
        var tab = CommandUtil.Arg(ctx, 1);
        var json = CommandUtil.Arg(ctx, 2);
        if (section == null) yield break;
        if (tab == null || json == null || ctx.Args.Length != 3) { ctx.Error = usage; yield break; }
        if (!ParseChanges(json, out var changes, out var parseError)) { ctx.Error = parseError; yield break; }
        yield return CommandUtil.EnterSection(section);
        var category = CommandUtil.EnterCategory(section, tab);
        if (category == null) { ctx.Error = $"no tab '{tab}'{CommandUtil.TabHint(section)}"; yield break; }
        yield return CommandUtil.Pause(0.6f);
        var list = Parameters.Build(section, tab, category);

        var prepared = new List<PreparedChange>();
        var seen = new HashSet<int>();
        for (int n = 0; n < changes.Count; n++)
        {
            if (!ResolveParam(list, changes[n].selector, section, tab, out var param, out var resolveError))
            { ctx.Error = $"change {n}: {resolveError}; no parameter setters called"; yield break; }
            if (!seen.Add(param.Index))
            { ctx.Error = $"change {n}: duplicate parameter '{param.Path}'; no parameter setters called"; yield break; }
            if (!PrepareValue(param, changes[n].value, out var invokeArg, out var echoValue, out var clamped, out var valueError))
            { ctx.Error = $"change {n}: {valueError}; no parameter setters called"; yield break; }
            var echo = new Dictionary<string, object> { ["index"] = param.Index, ["label"] = param.Label, ["value"] = echoValue };
            if (clamped) echo["clamped"] = true;
            if (param.ColorId == "Hair|Main" || param.ColorId == "Hair|Emission") echo["warning"] = HairGlobalWarning;
            prepared.Add(new PreparedChange { Param = param, InvokeArg = invokeArg, Echo = echo });
        }

        yield return CommandUtil.WaitUntil(() => !VroidState._modelUpdating, 8f);
        if (VroidState._modelUpdating || !VroidState._modelReady)
        { ctx.Error = "model is not ready; no parameter setters called"; yield break; }

        var applied = new List<object>();
        int rebuildBaseline = Signals.ModelRebuildCount;
        bool held;
        // No yields inside the hold scope: the updater is re-enabled in the same MoveNext call,
        // so an abandoned coroutine can never leave the editor's updater disabled.
        using (var hold = UpdaterHold.TryAcquire())
        {
            held = hold.Held;
            for (int n = 0; n < prepared.Count; n++)
            {
                var change = prepared[n];
                var setter = change.Param.Kind == "color" ? change.Param.Setter ?? "set_Color" : change.Param.Kind == "combined" ? "set_CombinedValue" : "set_Value";
                if (!TryInvoke(change.Param.Target, setter, out _, out var error, change.InvokeArg))
                {
                    ReleaseSilent(hold);
                    ctx.Result = new Dictionary<string, object> { ["applied"] = applied, ["failed_index"] = n, ["native_rebuilds_suppressed"] = held };
                    ctx.Error = $"change {n} setter failed after {applied.Count} successful setter calls; failed change may have applied: {error}; successful prefix: {JsonSerializer.Serialize(applied)}";
                    yield return CommandUtil.Settle(1.5f);
                    yield break;
                }
                applied.Add(change.Echo);
            }
        }
        Signals.Arm();
        yield return CommandUtil.Settle(1.5f);
        ctx.Result = new Dictionary<string, object>
        {
            ["applied"] = applied,
            ["count"] = applied.Count,
            ["native_rebuilds_suppressed"] = held,
            ["model_rebuild_observed"] = Signals.ModelRebuildCount != rebuildBaseline,
            ["model_updating"] = VroidState._modelUpdating,
        };
    }

    private static void ReleaseSilent(UpdaterHold hold)
    {
        try { hold.Dispose(); } catch { }
    }

    // Shared selector resolution for set_param/set_params. True when resolved; error is actionable.
    private static bool ResolveParam(List<Parameters.ParamRef> list, string sel, string section, string tab, out Parameters.ParamRef param, out string error)
    {
        param = null; error = null;
        if (int.TryParse(sel, System.Globalization.NumberStyles.Integer, System.Globalization.CultureInfo.InvariantCulture, out var i))
        {
            if (i < 0 || i >= list.Count) { error = "index out of range"; return false; }
            param = list[i];
            return true;
        }
        var matches = list.Where(p =>
            string.Equals(p.Path, sel, StringComparison.OrdinalIgnoreCase) ||
            string.Equals(p.Label, sel, StringComparison.OrdinalIgnoreCase) ||
            string.Equals(p.Name, sel, StringComparison.OrdinalIgnoreCase) ||
            string.Equals(p.Id, sel, StringComparison.OrdinalIgnoreCase) ||
            string.Equals(p.Key, sel, StringComparison.OrdinalIgnoreCase)).ToList();
        if (matches.Count == 0)
        {
            // A near-miss on the global hair colours gets a targeted hint: either the tab is empty
            // (no preset) or the caller used a tab-prefixed path instead of the stable one.
            if (section == "HairEditor" && tab != "Base Hair" && IsHairGlobalSelector(sel))
                error = list.Count == 0
                    ? $"no parameter '{sel}' in '{tab}': select a preset first; global hair colours are shared across non-Base tabs"
                    : $"no parameter '{sel}' in '{tab}'; global hair colours are addressed as 'Hairstyle/Main' / 'Hairstyle/Emission'";
            else error = $"no parameter '{sel}' in '{tab}'";
            return false;
        }
        if (matches.Count > 1) { error = $"ambiguous parameter '{sel}' ({matches.Count} matches)"; return false; }
        param = matches[0];
        return true;
    }

    // Shared value parsing/clamping. invokeArg is the object passed to the native setter, echoValue
    // the canonical client-facing form. The clamp mirrors the UI slider range widened to the current
    // value, so read-modify-write never moves an existing out-of-range default, while clearly bogus
    // input is still rejected and reported via clamped:true.
    private static bool PrepareValue(Parameters.ParamRef param, string value, out object invokeArg, out string echoValue, out bool clamped, out string error)
    {
        invokeArg = null; echoValue = null; clamped = false; error = null;
        if (param.Kind == "color")
        {
            if (!ParamCodec.TryParseColor(value, out var color)) { error = "color must be #RRGGBB or r,g,b (0-1)"; return false; }
            invokeArg = color;
            echoValue = ParamCodec.Hex(color);
            return true;
        }
        if (!ParamCodec.TryParseFinite(value, out var f)) { error = "value must be a finite float"; return false; }
        if (ParamCodec.TryDbl(param.Min, out var min) && ParamCodec.TryDbl(param.Max, out var max) && max > min)
        {
            double lo = min, hi = max;
            if (ParamCodec.TryDbl(param.Value, out var cur)) { lo = Math.Min(lo, cur); hi = Math.Max(hi, cur); }
            if (f < lo) { f = (float)lo; clamped = true; }
            else if (f > hi) { f = (float)hi; clamped = true; }
        }
        invokeArg = f;
        echoValue = Math.Round((double)f, 3, MidpointRounding.AwayFromZero).ToString(System.Globalization.CultureInfo.InvariantCulture);
        return true;
    }

    private sealed class PreparedChange
    {
        public Parameters.ParamRef Param;
        public object InvokeArg;
        public Dictionary<string, object> Echo;
    }

    // Holds the native VRoidCoreModelUpdater disabled for the scope of a setter batch so the engine
    // coalesces N parameter changes into one rebuild. Dispose re-enables it. Acquire failure (type or
    // instance unavailable) degrades to Held=false and the batch simply runs unsuppressed.
    internal sealed class UpdaterHold : IDisposable
    {
        private object _updater;
        public bool Held;

        public static UpdaterHold TryAcquire()
        {
            var hold = new UpdaterHold();
            try
            {
                object updater = null;
                foreach (var behaviour in UnityEngine.Object.FindObjectsOfType<UnityEngine.MonoBehaviour>())
                {
                    if (behaviour == null) continue;
                    if (behaviour.GetType().Name == "VRoidCoreModelUpdater") { updater = behaviour; break; }
                }
                if (updater == null) return hold;
                var prop = updater.GetType().GetProperty("enabled");
                if (prop == null || !(prop.GetValue(updater) is bool enabled) || !enabled) return hold;
                prop.SetValue(updater, false);
                hold._updater = updater;
                hold.Held = true;
            }
            catch { }
            return hold;
        }

        public void Dispose()
        {
            if (_updater == null) return;
            try { _updater.GetType().GetProperty("enabled")?.SetValue(_updater, true); } catch { }
            _updater = null;
            Held = false;
        }
    }

    private static bool ParseChanges(string json, out List<(string selector, string value)> changes, out string error)
    {
        changes = new List<(string, string)>(); error = null;
        try
        {
            using var doc = JsonDocument.Parse(json);
            if (doc.RootElement.ValueKind != JsonValueKind.Array) { error = "changes_json must be a JSON array of {selector,value}"; return false; }
            foreach (var el in doc.RootElement.EnumerateArray())
            {
                if (el.ValueKind != JsonValueKind.Object
                    || !el.TryGetProperty("selector", out var sel) || sel.ValueKind != JsonValueKind.String
                    || !el.TryGetProperty("value", out var val))
                { error = $"change {changes.Count}: each entry must be an object with string 'selector' and a 'value'"; return false; }
                string valueText = val.ValueKind == JsonValueKind.String ? val.GetString()
                    : val.ValueKind == JsonValueKind.Number ? val.GetRawText()
                    : null;
                if (string.IsNullOrEmpty(sel.GetString()) || valueText == null)
                { error = $"change {changes.Count}: selector must be a non-empty string and value a string or number"; return false; }
                changes.Add((sel.GetString(), valueText));
            }
        }
        catch (JsonException e) { error = "changes_json is not valid JSON: " + e.Message.Split('\n')[0]; return false; }
        if (changes.Count == 0) { error = "changes_json must contain at least one change"; return false; }
        if (changes.Count > 64) { error = $"at most 64 changes per call, got {changes.Count}"; return false; }
        return true;
    }

    // True when a selector clearly refers to one of the two global hair colours (stable path, label
    // or id). Used to produce a targeted hint instead of a bare "no parameter".
    private static bool IsHairGlobalSelector(string sel)
    {
        if (string.IsNullOrEmpty(sel)) return false;
        return sel.Equals("Main", StringComparison.OrdinalIgnoreCase)
            || sel.Equals("Emission", StringComparison.OrdinalIgnoreCase)
            || sel.Equals("Hair|Main", StringComparison.OrdinalIgnoreCase)
            || sel.Equals("Hair|Emission", StringComparison.OrdinalIgnoreCase)
            || sel.EndsWith("/Main", StringComparison.OrdinalIgnoreCase)
            || sel.EndsWith("/Emission", StringComparison.OrdinalIgnoreCase);
    }
}
