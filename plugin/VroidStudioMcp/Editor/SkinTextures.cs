using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using Il2CppInterop.Runtime.InteropTypes;
using static VroidStudioMcp.Interop;

namespace VroidStudioMcp;

/// <summary>
/// Face/body skin texture preparation. Stock skin is asset-backed: the generic layer inventory
/// stays empty until the skin image is explicitly converted to editable (the same conversion the
/// texture editor's Edit flow performs). Ported from upstream PR #9's reflection implementation,
/// reduced to the resolve + prepare flow — once prepared, the generic texture_* tools cover skin.
/// All members must run on the main thread.
/// </summary>
internal static class SkinTextures
{
    private const string Common = "VRoidCore.Editing.Query.AdvancedEdit.GetCommonQuery";
    private const string Begin = "VRoidCore.Editing.History.Command.AdvancedEdit.BeginAdvancedEditCommand";
    private const string TextureVm = "VRoid.Studio.TextureEditor.ViewModel";

    internal sealed class Target
    {
        public object Info, Image;
        public string GroupType, GroupId, TransferableId;
    }

    /// <summary>Group type string -> skin target name, or null when the group is not skin.</summary>
    internal static string SkinTargetOfType(string groupType)
    {
        if (string.IsNullOrEmpty(groupType)) return null;
        if (groupType.EndsWith(".FaceSkin", StringComparison.Ordinal)) return "face";
        if (groupType.EndsWith(".BodySkin", StringComparison.Ordinal)) return "body";
        return null;
    }

    private static IEnumerable<object> Sections(object parent)
    {
        foreach (var child in NativeCommands.EnumerateNative(Get(parent, "sections") ?? Get(parent, "childSections")))
        {
            var real = RealObj(child);
            yield return real;
            foreach (var descendant in Sections(real)) yield return descendant;
        }
    }

    private static List<string> NativeStrings(object source)
    {
        var enumerable = RewrapTo(source, typeof(Il2CppSystem.Collections.Generic.IEnumerable<string>))
            as Il2CppSystem.Collections.Generic.IEnumerable<string>
            ?? throw new NotSupportedException("native string collection is unavailable");
        var copy = new Il2CppSystem.Collections.Generic.List<string>(enumerable);
        if (copy.Count > 512) throw new InvalidOperationException("native skin inventory exceeds its bounded limit");
        var result = new List<string>();
        for (int i = 0; i < copy.Count; i++)
        {
            var key = copy[i];
            if (string.IsNullOrEmpty(key) || result.Contains(key)) throw new InvalidOperationException("native texture category metadata contains missing or duplicate keys");
            result.Add(key);
        }
        return result;
    }

    private static object NativeAs(object source, string typeName)
    {
        if (source is not Il2CppObjectBase) return null;
        var type = FindType(typeName) ?? throw new NotSupportedException($"native type {typeName} is unavailable");
        var cast = typeof(Il2CppObjectBase).GetMethods().Single(m => m.Name == "TryCast" && m.IsGenericMethodDefinition && m.GetParameters().Length == 0);
        return cast.MakeGenericMethod(type).Invoke(source, null);
    }

    /// <summary>Resolve the skin image of one target through the texture editor's own category
    /// metadata, validating the one-group/one-image invariants before anything is mutated.</summary>
    internal static Target Resolve(object model, string target)
    {
        var groupType = target switch
        {
            "face" => "TransferableGroupType.N00.Level1.FaceSkin",
            "body" => "TransferableGroupType.N00.Level1.BodySkin",
            _ => throw new ArgumentException("target must be face or body"),
        };
        var vm = FindType(TextureVm) ?? throw new NotSupportedException("native texture-editor metadata is unavailable");
        RuntimeHelpers.RunClassConstructor(vm.TypeHandle);
        var map = vm.GetProperty("s_category2TextureInfo", BindingFlags.Static | BindingFlags.Public)?.GetValue(null)
            ?? throw new NotSupportedException("native texture category metadata is unavailable");
        if (!NativeStrings(Get(map, "Keys")).Contains(groupType))
            throw new NotSupportedException("the native " + target + " skin texture category is unavailable");
        var groups = NativeStrings(NativeCommands.Call(model, "GetTransferableGroupIdsOfType", groupType));
        if (groups.Count != 1)
            throw new InvalidOperationException($"expected one native {target} skin group, found {groups.Count}; no changes were made");
        var category = NativeAs(NativeCommands.Call(map, "get_Item", groupType), TextureVm + "+CategoryInfo")
            ?? throw new NotSupportedException("native skin category info could not be resolved");
        // Preserve the declared array proxy; RealObj can erase its element type.
        var infoArray = category.GetType().GetProperty("textureInfos")?.GetValue(category)
            ?? throw new NotSupportedException("native skin texture-info array is unavailable");
        var infos = IndexedRead(infoArray, BindingFlags.Public | BindingFlags.Instance)
            ?? throw new NotSupportedException("native skin texture-info array cannot be indexed");
        if (infos.Count != 1)
            throw new InvalidOperationException($"expected one native {target} skin texture descriptor, found {infos.Count}; no changes were made");
        var info = NativeAs(infos[0], TextureVm + "+SkinTextureInfo")
            ?? throw new NotSupportedException("native category did not contain a skin-specific texture descriptor");
        var textureKey = Get(info, "TextureParameterKey")
            ?? throw new NotSupportedException("native skin texture key is unavailable");
        var input = NativeCommands.New(Common + "+Input", groupType, Get(category, "translationKey"),
            NativeCommands.NativeList(Common + "+Input+IParameterKey", Array.Empty<object>()),
            NativeCommands.NativeList(Common + "+Input+IParameterKey", Array.Empty<object>()),
            NativeCommands.NativeList(Common + "+Input+TextureKey", new[] { textureKey }));
        var query = NativeCommands.Query("AdvancedEdit.GetCommonQuery", model,
            NativeCommands.NativeList(Common + "+Input", new[] { input }));
        var images = Sections(query).Select(s => Get(s, "editableImagePath")).Where(p => p != null).ToList();
        if (images.Count != 1)
            throw new InvalidOperationException($"expected one native {target} skin image, found {images.Count}; no changes were made");
        var transferableId = Get(images[0], "TransferableId") as string;
        var groupId = groups[0];
        if (string.IsNullOrEmpty(transferableId)
            || !NativeStrings(NativeCommands.Call(model, "GetAllTransferableIdsInTransferableGroup", groupId)).Contains(transferableId))
            throw new InvalidOperationException("the native skin image does not belong to its resolved transferable group");
        return new Target { Info = info, Image = images[0], GroupType = groupType, GroupId = groupId, TransferableId = transferableId };
    }

    /// <summary>Convert the asset-backed skin image to editable layers. Undoable, no-op when already
    /// prepared. Returns the prepared flag and the resolved ids clients can use after relisting.</summary>
    internal static object Prepare(object context, object model, string target)
    {
        var resolved = Resolve(model, target);
        var already = TextureLayers.Prepared(model, resolved.Image);
        if (!already)
        {
            var editable = NativeCommands.Call(resolved.Info, "CreateMakeImageEditable", false);
            editable = NativeAs(editable, Begin + "+SkinTextureKey")
                ?? throw new NotSupportedException("native skin conversion did not return the skin-specific key");
            var input = NativeCommands.New(Begin + "+OverlayInput", resolved.TransferableId, resolved.GroupId,
                NativeCommands.NativeList(Begin + "+IMakeImageEditable", new[] { editable }));
            NativeCommands.Execute(context, "AdvancedEdit.BeginAdvancedEditCommand",
                NativeCommands.NativeList(Begin + "+Input", new[] { input }), "Original skin");
        }
        return new Dictionary<string, object>
        {
            ["ok"] = true,
            ["target"] = target,
            ["already_prepared"] = already,
            ["transferable"] = resolved.TransferableId,
            ["group"] = resolved.GroupId,
        };
    }
}
