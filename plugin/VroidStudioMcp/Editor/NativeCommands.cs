using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using Il2CppInterop.Runtime;
using Il2CppInterop.Runtime.InteropTypes;
using static VroidStudioMcp.Interop;

namespace VroidStudioMcp;

/// <summary>
/// Reflection plumbing for the app's native editing engine (VRoidCore): resolve the editing
/// <c>Context</c>/<c>ActiveModel</c>, construct native queries and undoable history commands, and
/// execute them through <c>Context.ExecuteSyncCommand</c> so every mutation enters the editor's
/// own undo history. Consolidated here once instead of duplicated per feature area.
/// All members must run on the main thread.
/// </summary>
internal static class NativeCommands
{
    private const string QueryPrefix = "VRoidCore.Editing.Query.";
    private const string CommandPrefix = "VRoidCore.Editing.History.Command.";
    private const BindingFlags Instance = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance;

    /// <summary>Resolve the native editing context and active model. The engine Model object is
    /// captured by the VRoid.Studio.Engine.Model hook; its Context property is the editing context.</summary>
    internal static bool TryContext(out object context, out object model, out string error)
    {
        context = null; model = null; error = null;
        if (!VroidState._inEdit || VroidState._engineModel == null)
        { error = "no model open; call open or create first"; return false; }
        context = Get(VroidState._engineModel, "Context");
        if (context == null) { error = "native editing context is unavailable"; return false; }
        model = Get(context, "ActiveModel");
        if (model == null) { error = "native active model is unavailable"; return false; }
        return true;
    }

    /// <summary>Context present, executable, and no rebuild/modification in flight.</summary>
    internal static bool IsEngineReady()
    {
        try
        {
            if (!TryContext(out var context, out _, out _)) return false;
            if (Get(context, "IsCommandExecutable") is false) return false;
            if (Get(context, "IsModifyingEditingModel") is true) return false;
            if (Get(context, "IsModifyingCheckingModel") is true) return false;
            if (Get(context, "NeedsUpdate") is true) return false;
            return true;
        }
        catch { return false; }
    }

    private static bool Matches(ParameterInfo[] ps, object[] args)
        => ps.Length == args.Length && ps.Select((p, i) => args[i] == null
            ? !p.ParameterType.IsValueType
            : p.ParameterType.IsInstanceOfType(args[i])
              || args[i] is Il2CppObjectBase && typeof(Il2CppObjectBase).IsAssignableFrom(p.ParameterType) && RewrapTo(args[i], p.ParameterType) != null
              || p.ParameterType.IsValueType && args[i].GetType() == p.ParameterType).All(v => v);

    private static object[] Coerce(ParameterInfo[] parameters, object[] args)
        => parameters.Select((p, i) =>
        {
            var a = args[i];
            if (a == null || p.ParameterType.IsInstanceOfType(a)) return a;
            if (a is Il2CppObjectBase && typeof(Il2CppObjectBase).IsAssignableFrom(p.ParameterType))
                return RewrapTo(a, p.ParameterType) ?? a;
            try { return Convert.ChangeType(a, p.ParameterType, System.Globalization.CultureInfo.InvariantCulture); }
            catch { return a; }
        }).ToArray();

    /// <summary>Construct a native type by full name, matching constructor arity and argument types.</summary>
    internal static object New(string typeName, params object[] args)
    {
        var t = FindType(typeName) ?? throw new NotSupportedException($"native type {typeName} is unavailable in this app build");
        RuntimeHelpers.RunClassConstructor(t.TypeHandle);
        var ctor = t.GetConstructors().FirstOrDefault(c => Matches(c.GetParameters(), args));
        if (ctor == null) throw new NotSupportedException($"native constructor {typeName}({args.Length} args) is unavailable");
        return ctor.Invoke(Coerce(ctor.GetParameters(), args));
    }

    /// <summary>Invoke a native instance method by name, matching arity and argument types.</summary>
    internal static object Call(object target, string method, params object[] args)
    {
        target = RealObj(target) ?? throw new InvalidOperationException($"native target for {method} is absent");
        var m = target.GetType().GetMethods(Instance)
            .Where(x => x.Name == method && !x.IsGenericMethodDefinition)
            .FirstOrDefault(x => Matches(x.GetParameters(), args));
        if (m == null) throw new NotSupportedException($"native method {target.GetType().FullName}.{method} is unavailable for these arguments");
        return m.Invoke(target, Coerce(m.GetParameters(), args));
    }

    /// <summary>Run a VRoidCore editing query: new Query(args).Execute(model).</summary>
    internal static object Query(string name, object model, params object[] args)
        => Call(New(QueryPrefix + name, args), "Execute", model);

    /// <summary>Execute an undoable VRoidCore history command through the editing context.
    /// Refuses while the model is busy; the caller serializes edits with its readiness waits.</summary>
    internal static void Execute(object context, string name, params object[] args)
    {
        if (Get(context, "IsCommandExecutable") is bool executable && !executable)
            throw new InvalidOperationException("the native model is busy; wait for its update-complete signal");
        Call(context, "ExecuteSyncCommand", New(CommandPrefix + name, args));
    }

    /// <summary>Construct a typed Il2CppSystem.Collections.Generic.List&lt;T&gt; populated with items.
    /// The element type may be an interface (e.g. input unions the native commands accept).</summary>
    internal static object NativeList(string elementTypeName, IEnumerable<object> items)
    {
        var element = FindType(elementTypeName) ?? throw new NotSupportedException($"native type {elementTypeName} is unavailable");
        var type = typeof(Il2CppSystem.Collections.Generic.List<>).MakeGenericType(element);
        RuntimeHelpers.RunClassConstructor(type.TypeHandle);
        var list = Activator.CreateInstance(type);
        foreach (var item in items) Call(list, "Add", item);
        return list;
    }

    /// <summary>Box a managed string array as a native list of Il2CppSystem.String elements passed as objects.</summary>
    internal static object NativeStringList(IEnumerable<string> items)
    {
        // String is a reference type in IL2CPP too; List<string> proxies accept managed strings.
        var type = typeof(Il2CppSystem.Collections.Generic.List<string>);
        RuntimeHelpers.RunClassConstructor(type.TypeHandle);
        var list = (Il2CppSystem.Collections.Generic.List<string>)Activator.CreateInstance(type);
        foreach (var item in items) list.Add(item);
        return list;
    }

    /// <summary>Build a native delegate of the given type (e.g. a command's parameter-set modifier
    /// callback or Il2CppSystem.Action) invoking a managed callback. Uses Il2CppInterop's
    /// DelegateSupport, which marshals the native argument into its proxy object.</summary>
    internal static object NativeDelegate(Type nativeType, Delegate managed)
    {
        RuntimeHelpers.RunClassConstructor(nativeType.TypeHandle);
        var converter = typeof(DelegateSupport).GetMethods(BindingFlags.Public | BindingFlags.Static)
            .First(m => m.Name == "ConvertDelegate" && m.IsGenericMethodDefinition && m.GetParameters().Length == 1);
        return converter.MakeGenericMethod(nativeType).Invoke(null, new object[] { managed });
    }

    /// <summary>Native modifier callback taking one proxy argument (the parameter set to mutate).</summary>
    internal static object NativeModifier(Type nativeType, Action<object> modify)
    {
        var argument = nativeType.GetGenericArguments().Single();
        var factory = typeof(NativeCommands).GetMethod(nameof(ManagedModifier), BindingFlags.NonPublic | BindingFlags.Static).MakeGenericMethod(argument);
        var managed = (Delegate)factory.Invoke(null, new object[] { modify });
        return NativeDelegate(nativeType, managed);
    }

    private static Delegate ManagedModifier<T>(Action<object> modify) => new Action<T>(target => modify(target));

    /// <summary>Enumerate a native collection that may only expose IEnumerable&lt;T&gt;. Interop proxies
    /// for native enumerables are not .NET IEnumerable, so index-based enumeration silently yields
    /// nothing; this walks GetEnumerator/MoveNext/Current as a fallback. Bounded against runaway natives.</summary>
    internal static List<object> EnumerateNative(object o, int cap = 10000)
    {
        var indexed = EnumerateList(o);
        if (indexed.Count > 0 || o == null) return indexed;
        var result = new List<object>();
        try
        {
            var obj = RealObj(o);
            var getEnum = obj?.GetType().GetMethods(Instance)
                .FirstOrDefault(m => m.Name == "GetEnumerator" && m.GetParameters().Length == 0);
            var enumerator = getEnum?.Invoke(obj, null);
            if (enumerator == null) return result;
            var moveNext = enumerator.GetType().GetMethods(Instance).FirstOrDefault(m => m.Name == "MoveNext");
            if (moveNext == null) return result;
            while (result.Count < cap && moveNext.Invoke(enumerator, null) is true)
                result.Add(Get(enumerator, "Current"));
        }
        catch { }
        return result;
    }

    /// <summary>ExecuteSyncCommand wraps exceptions of the native command; surface the inner one.</summary>
    internal static Exception Unwrap(Exception e)
        => e is TargetInvocationException t && t.InnerException != null ? Unwrap(t.InnerException) : e;
}
