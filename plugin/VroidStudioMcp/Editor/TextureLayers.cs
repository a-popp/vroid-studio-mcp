using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
using UnityEngine;
using static VroidStudioMcp.Interop;
using UColor = UnityEngine.Color;

namespace VroidStudioMcp;

/// <summary>
/// Editable texture layers of the native model: discovery, PNG export/import, in-place recolor and
/// layer properties. Mirrors the editor's own Export/Import texture buttons without the dialogs.
/// Every mutation is a native history command (Ctrl+Z-undoable). Addressing is the triplet
/// transferable + image + node reported by <see cref="Layers"/>; ids are session-local and change
/// when a preset is reimported, so clients must relist rather than cache them.
/// All members must run on the main thread.
/// </summary>
internal static class TextureLayers
{
    // Native auto-properties surface in IL2CPP as their backing fields; interop proxies may expose
    // either spelling depending on generation, so reads try both.
    private static object GetAny(object o, params string[] names)
    {
        foreach (var n in names)
        {
            var v = Get(o, n);
            if (v != null) return v;
        }
        return null;
    }

    // ---------- discovery ----------

    /// <summary>Active leaf transferable groups: {id, type, resource}. Ids are session-local.</summary>
    internal static object Groups()
    {
        if (!NativeCommands.TryContext(out var context, out _, out var error)) throw new InvalidOperationException(error);
        var list = new List<object>();
        foreach (var kv in NativeCommands.EnumerateNative(NativeCommands.Call(context, "GetActiveLeafTransferableGroups")))
        {
            var id = Get(kv, "Key") as string;
            if (string.IsNullOrEmpty(id)) continue;
            object info = null;
            try { info = NativeCommands.Call(context, "GetActiveTransferableGroupInfo", id); } catch { }
            list.Add(new Dictionary<string, object>
            {
                ["id"] = id,
                ["type"] = Get(info, "Type") as string ?? SafeStr(GetAny(kv, "Value")),
                ["resource"] = Get(info, "ResourceName") as string,
            });
        }
        return list;
    }

    /// <summary>Transferable entries of one group: each active leaf transferable whose GroupId matches.</summary>
    private static List<(string id, object info)> TransferablesOf(object context, string groupId)
    {
        var result = new List<(string, object)>();
        foreach (var kv in NativeCommands.EnumerateNative(NativeCommands.Call(context, "GetActiveLeafTransferables")))
        {
            var info = Get(kv, "Value");
            if (info == null) continue;
            if (Get(info, "GroupId") as string != groupId) continue;
            var id = Get(kv, "Key") as string;
            if (!string.IsNullOrEmpty(id)) result.Add((id, info));
        }
        return result;
    }

    /// <summary>True when the image is already editable (vs asset-backed, which needs begin edit).</summary>
    internal static bool Prepared(object model, object image)
    {
        model = RealObj(model);
        var method = model.GetType().GetMethods().FirstOrDefault(m =>
            m.Name == "TryGetEditableImage" && m.GetParameters().Length == 2 && m.GetParameters()[1].ParameterType.IsByRef);
        if (method == null) return false;
        var args = new object[] { image, null };
        try { return method.Invoke(model, args) is true && args[1] != null; }
        catch { return false; }
    }

    /// <summary>Inventory of one group's editable images and raster layers. An empty images list on a
    /// clothing group means the preset has not been converted yet (texture_begin_edit).</summary>
    internal static object Layers(string groupId)
    {
        if (!NativeCommands.TryContext(out var context, out var model, out var error)) throw new InvalidOperationException(error);
        var transferables = TransferablesOf(context, groupId);
        if (transferables.Count == 0) throw new ArgumentException($"no active item in group '{groupId}'; check texture_groups for active ids");
        var result = new List<object>();
        foreach (var (id, info) in transferables)
        {
            var images = new List<object>();
            foreach (var ip in NativeCommands.EnumerateNative(NativeCommands.Query("GetEditableImagePathsForTransferableQuery", model, id)))
            {
                var imageId = GetAny(ip, "ImageId", "_ImageId_k__BackingField") as string;
                images.Add(new Dictionary<string, object>
                {
                    ["image"] = imageId,
                    ["editable"] = Prepared(model, ip),
                    ["layers"] = LayersOfImage(model, ip),
                });
            }
            result.Add(new Dictionary<string, object>
            {
                ["transferable"] = id,
                ["type"] = Get(info, "Type") as string,
                ["images"] = images,
            });
        }
        return result;
    }

    private static List<object> LayersOfImage(object model, object imagePath)
    {
        var layers = new List<object>();
        foreach (var lp in NativeCommands.EnumerateNative(NativeCommands.Query("GetEditableImageRasterLayersQuery", model, imagePath)))
        {
            var ps = NativeCommands.Query("GetEditableImageLayerTreeParameterSetQuery", model, lp);
            layers.Add(new Dictionary<string, object>
            {
                ["node"] = GetAny(lp, "NodeId", "_NodeId_k__BackingField") as string,
                ["name"] = GetAny(ps, "Name", "_Name_k__BackingField") as string,
                ["opacity"] = GetAny(ps, "Opacity", "_Opacity_k__BackingField"),
                ["visible"] = GetAny(ps, "Visibility", "_Visibility_k__BackingField"),
                ["blend_mode"] = SafeStr(GetAny(ps, "CompositionMode", "_CompositionMode_k__BackingField")),
            });
        }
        return layers;
    }

    // ---------- paths ----------

    private static object ImagePath(string transferable, string image) =>
        NativeCommands.New("VRoidCore.Common.SpecificTypes.EditableImagePath", transferable, image);

    private static object LayerPath(string transferable, string image, string node) =>
        NativeCommands.New("VRoidCore.Common.SpecificTypes.EditableImageRasterLayerPath", ImagePath(transferable, image), node);

    // ---------- begin edit ----------

    /// <summary>Convert a group to texture-editable layers (the editor's Edit flow). Clothing uses
    /// the clothing conversion; face/body skin is asset-backed and uses the skin prepare flow.
    /// Undoable. Repeating adds history entries without further effect.</summary>
    internal static object BeginEdit(string groupId)
    {
        if (!NativeCommands.TryContext(out var context, out var model, out var error)) throw new InvalidOperationException(error);
        var transferables = TransferablesOf(context, groupId);
        if (transferables.Count == 0) throw new ArgumentException($"no active item in group '{groupId}'; check texture_groups for active ids");
        object info = null;
        try { info = NativeCommands.Call(context, "GetActiveTransferableGroupInfo", groupId); } catch { }
        var skinTarget = SkinTextures.SkinTargetOfType(Get(info, "Type") as string);
        if (skinTarget != null) return SkinTextures.Prepare(context, model, skinTarget);
        var ids = NativeCommands.NativeStringList(transferables.Select(t => t.id));
        NativeCommands.Execute(context, "AdvancedEdit.BeginClothingAdvancedEditCommand", ids, groupId, "Layer");
        return new Dictionary<string, object> { ["ok"] = true, ["group"] = groupId, ["transferables"] = transferables.Count };
    }

    // ---------- export ----------

    private sealed class RasterContent { public int W, H; public byte[] Rgba; }

    private static RasterContent ReadLayer(object model, object layerPath, string nodeForError = null)
    {
        object res;
        try { res = NativeCommands.Query("GetRasterLayerContentQuery", model, layerPath); }
        catch (Exception e)
        {
            throw new ArgumentException(
                $"layer node '{nodeForError ?? "?"}' is not readable; refresh texture_layers for current ids ({NativeCommands.Unwrap(e).Message})");
        }
        var size = Get(res, "size");
        int w = Convert.ToInt32(Get(size, "x")), h = Convert.ToInt32(Get(size, "y"));
        if (w <= 0 || h <= 0) throw new InvalidOperationException("native raster layer reported empty dimensions");
        var raw = Get(res, "rgbaBytes");
        byte[] rgba = raw as byte[] ?? (raw as Il2CppStructArray<byte>)?.ToArray();
        if (rgba == null || rgba.Length < w * h * 4) throw new InvalidOperationException("native raster layer content is unavailable");
        return new RasterContent { W = w, H = h, Rgba = rgba };
    }

    /// <summary>Export one raster layer as PNG (RGBA). Refuses to overwrite unless overwrite is set;
    /// with meta, writes a self-describing JSON sidecar for pipeline roundtrips.</summary>
    internal static object Export(object model, string transferable, string image, string node, string path, bool overwrite, bool meta)
    {
        var content = ReadLayer(model, LayerPath(transferable, image, node), node);
        var tex = new Texture2D(content.W, content.H, TextureFormat.RGBA32, false);
        try
        {
            tex.LoadRawTextureData(content.Rgba);
            tex.Apply(false);
            byte[] png = ImageConversion.EncodeToPNG(tex);
            path = ValidateExportPath(path, overwrite);
            File.WriteAllBytes(path, png);
            string metaPath = null;
            if (meta)
            {
                metaPath = path + ".json";
                File.WriteAllText(metaPath, MiniJson.Serialize(new Dictionary<string, object>
                {
                    ["transferable"] = transferable, ["image"] = image, ["node"] = node,
                    ["width"] = content.W, ["height"] = content.H,
                    ["exported_utc"] = DateTime.UtcNow.ToString("o"),
                }, false));
            }
            return new Dictionary<string, object>
            {
                ["ok"] = true, ["path"] = path, ["width"] = content.W, ["height"] = content.H, ["bytes"] = png.Length,
                ["meta_path"] = metaPath,
            };
        }
        finally { UnityEngine.Object.Destroy(tex); }
    }

    private static string ValidateExportPath(string path, bool overwrite)
    {
        if (string.IsNullOrEmpty(path) || !string.Equals(Path.GetExtension(path), ".png", StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException("path must end in .png");
        path = Path.GetFullPath(WinePaths.ToHost(path));
        var dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir)) Directory.CreateDirectory(dir);
        if (File.Exists(path) && !overwrite)
            throw new ArgumentException("destination exists; pass overwrite=true to replace it");
        return path;
    }

    // ---------- import ----------

    /// <summary>Validate and decode a PNG for import. Bounds follow the editor's own texture sizes.</summary>
    private static Texture2D DecodePng(ref string path)
    {
        if (string.IsNullOrEmpty(path) || !string.Equals(Path.GetExtension(path), ".png", StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException("path must identify an existing PNG file");
        path = Path.GetFullPath(WinePaths.ToHost(path));
        var file = new FileInfo(path);
        if (!file.Exists) throw new FileNotFoundException("PNG does not exist", path);
        if (file.Length > 64 * 1024 * 1024) throw new ArgumentException("PNG exceeds the 64 MiB input limit");
        var bytes = File.ReadAllBytes(path);
        byte[] signature = { 137, 80, 78, 71, 13, 10, 26, 10 };
        if (bytes.Length < 33 || !bytes.Take(8).SequenceEqual(signature)
            || bytes[12] != 'I' || bytes[13] != 'H' || bytes[14] != 'D' || bytes[15] != 'R')
            throw new ArgumentException("input must contain a PNG signature and IHDR header");
        int Big(int i) => (bytes[i] << 24) | (bytes[i + 1] << 16) | (bytes[i + 2] << 8) | bytes[i + 3];
        int w = Big(16), h = Big(20);
        if (w <= 0 || h <= 0 || w > 4096 || h > 4096 || (long)w * h > 16777216)
            throw new ArgumentException("PNG dimensions must be 1..4096 pixels per side (at most 16 megapixels)");
        var tex = new Texture2D(2, 2, TextureFormat.RGBA32, false);
        if (!ImageConversion.LoadImage(tex, new Il2CppStructArray<byte>(bytes), false))
        { UnityEngine.Object.Destroy(tex); throw new ArgumentException("native PNG decoder rejected this file"); }
        if (tex.width != w || tex.height != h)
        { UnityEngine.Object.Destroy(tex); throw new ArgumentException("decoded PNG dimensions do not match its header"); }
        return tex;
    }

    /// <summary>Import a PNG into an existing layer (same dimensions) or as a new layer stacked above
    /// the existing content. Undoable.</summary>
    internal static object Import(object context, object model, string transferable, string image, string node, string path, bool asNewLayer)
    {
        var tex = DecodePng(ref path);
        try
        {
            int w = tex.width, h = tex.height;
            var pixels = new Il2CppStructArray<UColor>(tex.GetPixels());
            var size = NativeCommands.New("VRoidCore.Draw.TiledBitmap.BitmapSize", w, h);
            if (asNewLayer)
            {
                NativeCommands.Execute(context, "LoadImageAsNewRasterLayerCommand", ImagePath(transferable, image), size, pixels);
            }
            else
            {
                if (string.IsNullOrEmpty(node)) throw new ArgumentException("missing parameter: node (or as_new_layer=true)");
                var expected = ReadLayer(model, LayerPath(transferable, image, node), node);
                if (expected.W != w || expected.H != h)
                    throw new ArgumentException($"size {w}x{h} differs from layer ({expected.W}x{expected.H}); resample first or import as_new_layer");
                NativeCommands.Execute(context, "LoadImageToEditableImageRasterLayerCommand", LayerPath(transferable, image, node), size, pixels);
            }
            return new Dictionary<string, object> { ["ok"] = true, ["width"] = w, ["height"] = h, ["as_new_layer"] = asNewLayer };
        }
        finally { UnityEngine.Object.Destroy(tex); }
    }

    // ---------- recolor ----------

    /// <summary>Recolor a layer in place, alpha preserved. multiply keeps the shading of light cloth;
    /// colorize keeps the luminance but imposes the target hue/saturation. Undoable.</summary>
    internal static object Recolor(object context, object model, string transferable, string image, string node,
        float r, float g, float b, string mode, float strength)
    {
        var lp = LayerPath(transferable, image, node);
        var content = ReadLayer(model, lp, node);
        strength = Mathf.Clamp01(strength);
        mode = (mode ?? "multiply").ToLowerInvariant();
        if (mode != "multiply" && mode != "colorize") throw new ArgumentException("mode must be multiply or colorize");
        UColor.RGBToHSV(new UColor(r, g, b), out var th, out var ts, out _);

        var src = content.Rgba;
        var px = new UColor[content.W * content.H];
        int touched = 0;
        for (int i = 0; i < px.Length; i++)
        {
            int o = i * 4;
            float sr = src[o] / 255f, sg = src[o + 1] / 255f, sb = src[o + 2] / 255f, a = src[o + 3] / 255f;
            float nr, ng, nb;
            if (mode == "colorize")
            {
                float lum = 0.299f * sr + 0.587f * sg + 0.114f * sb;
                var col = UColor.HSVToRGB(th, ts, 1f);
                float cl = 0.299f * col.r + 0.587f * col.g + 0.114f * col.b;
                float k = cl > 1e-4f ? lum / cl : 0f;
                nr = Mathf.Clamp01(col.r * k); ng = Mathf.Clamp01(col.g * k); nb = Mathf.Clamp01(col.b * k);
            }
            else { nr = sr * r; ng = sg * g; nb = sb * b; }
            if (a > 0) touched++;
            px[i] = new UColor(Mathf.Lerp(sr, nr, strength), Mathf.Lerp(sg, ng, strength), Mathf.Lerp(sb, nb, strength), a);
        }
        var size = NativeCommands.New("VRoidCore.Draw.TiledBitmap.BitmapSize", content.W, content.H);
        NativeCommands.Execute(context, "LoadImageToEditableImageRasterLayerCommand", lp, size, new Il2CppStructArray<UColor>(px));
        return new Dictionary<string, object>
        { ["ok"] = true, ["width"] = content.W, ["height"] = content.H, ["mode"] = mode, ["strength"] = strength, ["opaque_pixels"] = touched };
    }

    // ---------- layer properties ----------

    /// <summary>Change one layer property (name/visibility/opacity) through native history. No-op
    /// values report changed:false.</summary>
    internal static object SetLayer(object context, object model, string transferable, string image, string node, string key, string value)
    {
        var lp = LayerPath(transferable, image, node);
        object parameters;
        try { parameters = NativeCommands.Query("GetEditableImageLayerTreeParameterSetQuery", model, lp); }
        catch (Exception e)
        {
            throw new ArgumentException(
                $"layer node '{node}' is not readable; refresh texture_layers for current ids ({NativeCommands.Unwrap(e).Message})");
        }
        string property; object parsed;
        switch ((key ?? "").ToLowerInvariant())
        {
            case "name":
                property = "Name";
                if (string.IsNullOrWhiteSpace(value) || value.Length > 128 || value.Any(char.IsControl))
                    throw new ArgumentException("name must contain 1..128 characters without control characters");
                parsed = value; break;
            case "visibility":
                property = "Visibility";
                if (!ArgParse.Flag(value, "visibility", out var visible, out var boolError, ("true", true), ("false", false)))
                    throw new ArgumentException(boolError);
                parsed = visible; break;
            case "opacity":
                property = "Opacity";
                if (!ArgParse.Float(value, "opacity", out var opacity, out var floatError, 0, 1))
                    throw new ArgumentException(floatError);
                parsed = opacity; break;
            default: throw new ArgumentException("key must be name, visibility or opacity");
        }
        var backing = GetAny(parameters, property, "_" + property + "_k__BackingField");
        if (backing != null && backing.Equals(parsed) || backing is float bf && parsed is float pf && Math.Abs(bf - pf) < 1e-6f)
            return new Dictionary<string, object> { ["ok"] = true, ["changed"] = false };

        var commandType = FindType("VRoidCore.Editing.History.Command.ModifyEditableImageLayerTreeParameterSetCommand")
            ?? throw new NotSupportedException("native layer-parameter command is unavailable in this app build");
        var ctor = commandType.GetConstructors().FirstOrDefault(c => c.GetParameters().Length == 3)
            ?? throw new NotSupportedException("native layer-parameter command constructor is unavailable");
        var backingNames = new[] { property, "_" + property + "_k__BackingField" };
        var callback = NativeCommands.NativeModifier(ctor.GetParameters()[2].ParameterType, target =>
        {
            foreach (var n in backingNames)
                if (Set(target, n, parsed)) return;
            throw new InvalidOperationException($"native layer {property} setter failed");
        });
        // The command declares EditableImageLayerTreePath (the raster path's base); construct the
        // declared type rather than relying on assignability of the raster-layer proxy.
        var treePath = NativeCommands.New("VRoidCore.Common.SpecificTypes.EditableImageLayerTreePath", ImagePath(transferable, image), node);
        NativeCommands.Call(context, "ExecuteSyncCommand", ctor.Invoke(new[] { "MCP.TextureLayer." + property, treePath, callback }));
        return new Dictionary<string, object> { ["ok"] = true, ["changed"] = true, ["key"] = key, ["value"] = value };
    }
}
