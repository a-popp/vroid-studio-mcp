using System;
using System.Collections;
using System.Collections.Generic;
using static VroidStudioMcp.Interop;

namespace VroidStudioMcp;

/// <summary>undo/redo: drive the native editing history. Every plugin mutation already goes through
/// VRoid history commands, so these step the same stack Ctrl+Z/Ctrl+Y use. The history is shared
/// with the user's manual edits — undoing steps back whatever is on top, not just plugin changes.</summary>
public static class HistoryHandlers
{
    public static IEnumerator Undo(CommandDispatcher.Context ctx) => Step(ctx, redo: false);
    public static IEnumerator Redo(CommandDispatcher.Context ctx) => Step(ctx, redo: true);

    private static IEnumerator Step(CommandDispatcher.Context ctx, bool redo)
    {
        var name = redo ? "redo" : "undo";
        if (ctx.Args.Length != 0) { ctx.Error = $"usage: {name}"; yield break; }
        if (!NativeCommands.TryContext(out var context, out _, out var error)) { ctx.Error = error; yield break; }

        var canKey = redo ? "CanRedo" : "CanUndo";
        if (Get(context, canKey) is not true)
        {
            ctx.Result = new Dictionary<string, object> { ["ok"] = false, ["message"] = $"nothing to {name}" };
            yield break;
        }

        var done = false;
        string failure = null;
        try
        {
            var successType = typeof(Il2CppSystem.Action);
            var errorType = typeof(Il2CppSystem.Action<>).MakeGenericType(typeof(Il2CppSystem.Exception));
            System.Action onSuccess = () => done = true;
            Action<Il2CppSystem.Exception> onError = e => { failure = e?.Message ?? $"native {name} failed"; done = true; };
            var successNative = NativeCommands.NativeDelegate(successType, onSuccess);
            var errorNative = NativeCommands.NativeDelegate(errorType, onError);
            NativeCommands.Call(context, redo ? "RedoAsync" : "UndoAsync", successNative, errorNative);
        }
        catch (Exception e)
        {
            ctx.Error = $"native {name} invocation failed: {NativeCommands.Unwrap(e).Message}";
            yield break;
        }

        // UndoAsync is genuinely asynchronous; pump frames until a callback fires. Guarded so a
        // never-completing native call cannot stall the command queue.
        float t = 0f;
        while (!done && t < 10f) { t += UnityEngine.Time.unscaledDeltaTime; yield return null; }
        if (!done) { ctx.Error = $"native {name} did not complete within 10s; the editor may be busy"; yield break; }
        if (failure != null) { ctx.Error = failure; yield break; }

        // The undo/redo itself triggers a model rebuild; settle before returning so a following
        // screenshot or edit sees the reverted state.
        Signals.Arm();
        yield return CommandUtil.Settle(1f);
        ctx.Result = new Dictionary<string, object>
        {
            ["ok"] = true,
            ["can_undo"] = Get(context, "CanUndo") is true,
            ["can_redo"] = Get(context, "CanRedo") is true,
        };
    }
}
