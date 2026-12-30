using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace VroidStudioMcp;

/// <summary>
/// Persisted configuration for the two control services (raw TCP command socket + MCP HTTP
/// endpoint). Stored as JSON in the BepInEx config folder. Changes are applied live by
/// restarting the affected listener.
/// </summary>
public static class ServerSettings
{
    public const string DefaultTcp = "127.0.0.1:17890";
    public const string DefaultMcp = "127.0.0.1:17891";

    internal static bool Enabled { get; private set; } = true;
    internal static string TcpAddress { get; private set; } = DefaultTcp;
    internal static string McpAddress { get; private set; } = DefaultMcp;
    // Exposes developer-only MCP tools (currently ui_screenshot: full window incl. native UI).
    internal static bool DevTools { get; private set; } = false;
    // Per-setter trace: writes <app root>/param_trace.log (EDIT/REFRESH lines) and, when Debug is in
    // the BepInEx LogLevels, logs the same lines at Debug. It reflects on every value setter, so it is
    // expensive; off by default.
    internal static bool ParamTrace { get; private set; } = false;
    // Writes diagnostic artifacts to the app root (catalog_*.json, category_catalog.json,
    // catalog_params.json, ui_events.jsonl). Only needed when re-verifying a new editor build; off by
    // default so the working folder stays clean.
    internal static bool DumpArtifacts { get; private set; } = false;
    // Devtool for dialog tracking: traces every engine dialog the plugin sees (DialogProviderViewModel
    // Show/ShowNotification/Dismiss) and every custom-item save prompt that was NOT intercepted, to
    // <app root>/dialog_trace.log. Independent of the artifact flags (it is neither a catalog dump
    // nor a param trace); off by default.
    internal static bool DialogTrace { get; private set; } = false;
    // Hard upper bound on one `batch` call's operation count (0 = unlimited). A guard against absurd
    // requests; the tight bound for the MCP client's request timeout is chunking + status, not this.
    internal static int MaxBatchOps { get; private set; } = 200;
    // Anti-aliasing for the 3D preview: MSAA samples on the preview RenderTexture (0/1 = off,
    // 2/4/8 = MSAA). The engine builds these RTs single-sampled, so the plugin rebuilds them.
    internal static int MsaaSamples { get; private set; } = 4;
    // Force anisotropic filtering on all textures (fixes the shimmering on the collar/zipper/etc.).
    internal static bool AnisoFiltering { get; private set; } = true;
    // Supersampling factor for the preview RenderTexture (1 = off, 2 = 2x2). The compositor stretches
    // the RT onto the UI panel, so rendering larger and letting it downscale antialiases thin features
    // (the MToon outline) that MSAA alone leaves shimmering.
    internal static float RenderScale { get; private set; } = 2f;

    // Local transport security. Both services are loopback-only. The bearer token is machine-local
    // and is never logged or exposed through the settings UI/status surface.
    internal static bool RequireAuth { get; private set; } = true;
    internal static string AuthToken { get; private set; } = "";
    internal static string[] AllowedOrigins { get; private set; } = Array.Empty<string>();
    internal static int MaxRequestBodyBytes { get; private set; } = 1024 * 1024;
    internal static int MaxTcpLineChars { get; private set; } = 64 * 1024;
    internal static int MaxHttpConnections { get; private set; } = 32;
    internal static int MaxTcpConnections { get; private set; } = 16;

    // Live updates from the settings UI (validated; apply/restart the affected listener on change).
    internal static void SetEnabled(bool value) { Enabled = value; Apply(); }
    // Runtime MSAA switch (dev command). New RenderTextures use the new sample count; the engine
    // recreates the preview RT on retarget/resize, so the change lands without a restart.
    internal static void SetMsaaSamples(int value) { MsaaSamples = Math.Clamp(value, 0, 8); Save(); }
    internal static void SetRenderScale(float value) { RenderScale = Math.Clamp(value, 1f, 4f); Save(); }
    internal static bool SetTcpAddress(string value)
    {
        if (!TryParse(value, out _, out _) || !IsLoopbackBinding(value, out _, out _)) return false;
        TcpAddress = value.Trim(); Apply(); return true;
    }
    internal static bool SetMcpAddress(string value)
    {
        if (!TryParse(value, out _, out _) || !IsLoopbackBinding(value, out _, out _)) return false;
        McpAddress = value.Trim(); Apply(); return true;
    }

    public static string FilePath => Path.Combine(BepInEx.Paths.ConfigPath, "com.kokokoshka.vroidstudiomcp.servers.json");

    public static void Load()
    {
        try
        {
            if (!File.Exists(FilePath))
            {
                EnsureAuthToken();
                Save();
                LogLoaded();
                return;
            }
            using var doc = JsonDocument.Parse(File.ReadAllText(FilePath));
            var root = doc.RootElement;
            if (root.TryGetProperty("enabled", out var en) && (en.ValueKind == JsonValueKind.True || en.ValueKind == JsonValueKind.False))
                Enabled = en.GetBoolean();
            if (root.TryGetProperty("tcp", out var tcp) && tcp.ValueKind == JsonValueKind.String)
                TcpAddress = tcp.GetString();
            if (root.TryGetProperty("mcp", out var mcp) && mcp.ValueKind == JsonValueKind.String)
                McpAddress = mcp.GetString();
            if (root.TryGetProperty("dev_tools", out var dt) && (dt.ValueKind == JsonValueKind.True || dt.ValueKind == JsonValueKind.False))
                DevTools = dt.GetBoolean();
            if (root.TryGetProperty("param_trace", out var pt) && (pt.ValueKind == JsonValueKind.True || pt.ValueKind == JsonValueKind.False))
                ParamTrace = pt.GetBoolean();
            else if (root.TryGetProperty("debug_artifacts", out _))
                PluginLog.LogInfo("servers config: 'debug_artifacts' is obsolete and ignored; use 'param_trace'");
            if (root.TryGetProperty("dump_artifacts", out var dmp) && (dmp.ValueKind == JsonValueKind.True || dmp.ValueKind == JsonValueKind.False))
                DumpArtifacts = dmp.GetBoolean();
            if (root.TryGetProperty("dialog_trace", out var dtr) && (dtr.ValueKind == JsonValueKind.True || dtr.ValueKind == JsonValueKind.False))
                DialogTrace = dtr.GetBoolean();
            if (root.TryGetProperty("max_batch_ops", out var mb) && mb.ValueKind == JsonValueKind.Number && mb.TryGetInt32(out var mbi) && mbi >= 0)
                MaxBatchOps = mbi;
            if (root.TryGetProperty("msaa_samples", out var ms) && ms.ValueKind == JsonValueKind.Number && ms.TryGetInt32(out var msi) && msi >= 0 && msi <= 8)
                MsaaSamples = msi;
            if (root.TryGetProperty("aniso_filtering", out var an) && (an.ValueKind == JsonValueKind.True || an.ValueKind == JsonValueKind.False))
                AnisoFiltering = an.GetBoolean();
            if (root.TryGetProperty("render_scale", out var rs) && rs.ValueKind == JsonValueKind.Number && rs.TryGetSingle(out var rsf) && rsf >= 1f && rsf <= 4f)
                RenderScale = rsf;
            if (root.TryGetProperty("require_auth", out var ra) && (ra.ValueKind == JsonValueKind.True || ra.ValueKind == JsonValueKind.False))
                ServerSettings.RequireAuth = ra.GetBoolean();
            if (root.TryGetProperty("auth_token", out var at) && at.ValueKind == JsonValueKind.String)
                ServerSettings.AuthToken = at.GetString()?.Trim() ?? "";
            if (root.TryGetProperty("allowed_origins", out var ao) && ao.ValueKind == JsonValueKind.Array)
                AllowedOrigins = ao.EnumerateArray()
                    .Where(x => x.ValueKind == JsonValueKind.String)
                    .Select(x => x.GetString()?.Trim())
                    .Where(x => !string.IsNullOrEmpty(x))
                    .Distinct(StringComparer.OrdinalIgnoreCase)
                    .Take(32)
                    .ToArray();
            if (root.TryGetProperty("max_request_body_bytes", out var rb) && rb.ValueKind == JsonValueKind.Number && rb.TryGetInt32(out var rbi) && rbi >= 1024)
                MaxRequestBodyBytes = rbi;
            if (root.TryGetProperty("max_tcp_line_chars", out var tl) && tl.ValueKind == JsonValueKind.Number && tl.TryGetInt32(out var tli) && tli >= 256)
                MaxTcpLineChars = tli;
            if (root.TryGetProperty("max_http_connections", out var hc) && hc.ValueKind == JsonValueKind.Number && hc.TryGetInt32(out var hci) && hci >= 1 && hci <= 256)
                MaxHttpConnections = hci;
            if (root.TryGetProperty("max_tcp_connections", out var tc) && tc.ValueKind == JsonValueKind.Number && tc.TryGetInt32(out var tci) && tci >= 1 && tci <= 256)
                MaxTcpConnections = tci;
            if (!TryParse(TcpAddress, out _, out _)) TcpAddress = DefaultTcp;
            if (!TryParse(McpAddress, out _, out _)) McpAddress = DefaultMcp;
            if (!IsLoopbackBinding(TcpAddress, out _, out _))
                PluginLog.LogError("servers config: tcp address is not loopback-only; the command server will not start");
            if (!IsLoopbackBinding(McpAddress, out _, out _))
                PluginLog.LogError("servers config: mcp address is not loopback-only; the MCP server will not start");
            if (EnsureAuthToken()) Save();
            LogLoaded();
        }
        catch (Exception e) { PluginLog.LogError($"servers config load failed: {e.Message}"); }
    }

    private static void LogLoaded()
    {
        PluginLog.LogInfo($"servers config: enabled={Enabled} tcp={TcpAddress} mcp={McpAddress} dev_tools={DevTools} param_trace={ParamTrace} dump_artifacts={DumpArtifacts} dialog_trace={DialogTrace} max_batch_ops={MaxBatchOps} msaa={MsaaSamples} aniso={AnisoFiltering} render_scale={RenderScale} require_auth={RequireAuth} allowed_origins={AllowedOrigins.Length}");
    }

    private static bool EnsureAuthToken()
    {
        if (!RequireAuth || !string.IsNullOrWhiteSpace(AuthToken)) return false;
        var bytes = new byte[32];
        using (var rng = RandomNumberGenerator.Create()) rng.GetBytes(bytes);
        ServerSettings.AuthToken = Convert.ToHexString(bytes).ToLowerInvariant();
        PluginLog.LogInfo("servers config: generated a machine-local auth token");
        return true;
    }

    public static void Save()
    {
        try
        {
            JsonObject root;
            try { root = File.Exists(FilePath) ? JsonNode.Parse(File.ReadAllText(FilePath)) as JsonObject ?? new JsonObject() : new JsonObject(); }
            catch { root = new JsonObject(); }

            root["enabled"] = Enabled;
            root["tcp"] = TcpAddress;
            root["mcp"] = McpAddress;
            root["dev_tools"] = DevTools;
            root["param_trace"] = ParamTrace;
            root["dump_artifacts"] = DumpArtifacts;
            root["dialog_trace"] = DialogTrace;
            root["max_batch_ops"] = MaxBatchOps;
            root["msaa_samples"] = MsaaSamples;
            root["aniso_filtering"] = AnisoFiltering;
            root["render_scale"] = RenderScale;
            root["require_auth"] = RequireAuth;
            root["auth_token"] = AuthToken;
            var origins = new JsonArray();
            foreach (var origin in AllowedOrigins) origins.Add(origin);
            root["allowed_origins"] = origins;
            root["max_request_body_bytes"] = MaxRequestBodyBytes;
            root["max_tcp_line_chars"] = MaxTcpLineChars;
            root["max_http_connections"] = MaxHttpConnections;
            root["max_tcp_connections"] = MaxTcpConnections;

            File.WriteAllText(FilePath, root.ToJsonString(new JsonSerializerOptions { WriteIndented = true }) + "\n", new UTF8Encoding(false));
        }
        catch (Exception e) { PluginLog.LogError($"servers config save failed: {e.Message}"); }
    }

    internal static bool TokenEquals(string presented)
    {
        if (!RequireAuth) return true;
        if (string.IsNullOrEmpty(AuthToken) || string.IsNullOrEmpty(presented)) return false;
        var expected = Encoding.UTF8.GetBytes(AuthToken);
        var actual = Encoding.UTF8.GetBytes(presented);
        return expected.Length == actual.Length && CryptographicOperations.FixedTimeEquals(expected, actual);
    }

    internal static bool OriginAllowed(string origin)
    {
        if (string.IsNullOrEmpty(origin)) return true;
        return AllowedOrigins.Any(allowed => string.Equals(allowed, origin, StringComparison.OrdinalIgnoreCase));
    }

    /// <summary>Validate "host:port". Host may be an IPv4/IPv6 address or a DNS name.</summary>
    public static bool TryParse(string value, out string host, out int port)
    {
        host = null; port = 0;
        if (string.IsNullOrWhiteSpace(value)) return false;
        var s = value.Trim();
        string portStr;
        if (s.StartsWith("[", StringComparison.Ordinal))
        {
            int close = s.IndexOf(']');
            if (close <= 1 || close + 1 >= s.Length || s[close + 1] != ':') return false;
            host = s.Substring(1, close - 1);
            portStr = s.Substring(close + 2);
        }
        else
        {
            int colon = s.LastIndexOf(':');
            if (colon <= 0 || colon == s.Length - 1 || s.IndexOf(':') != colon) return false;
            host = s.Substring(0, colon).Trim();
            portStr = s.Substring(colon + 1).Trim();
        }
        if (host.Length == 0) return false;
        bool validHost = IPAddress.TryParse(host, out _) || Uri.CheckHostName(host) != UriHostNameType.Unknown;
        if (!validHost) return false;
        if (!int.TryParse(portStr, out port) || port < 1 || port > 65535) return false;
        return true;
    }

    public static bool IsLoopbackBinding(string value, out string host, out int port)
    {
        host = null; port = 0;
        return TryParse(value, out host, out port) && IsLoopbackHost(host);
    }

    public static bool IsLoopbackHost(string host)
    {
        if (string.IsNullOrWhiteSpace(host)) return false;
        if (IPAddress.TryParse(host, out var ip)) return IPAddress.IsLoopback(ip);
        try
        {
            var addresses = Dns.GetHostAddresses(host);
            return addresses.Length > 0 && addresses.All(IPAddress.IsLoopback);
        }
        catch { return false; }
    }

    public static void Apply()
    {
        Save();
        bool tcpChanged = Enabled != _appliedEnabled || TcpAddress != _appliedTcp;
        bool mcpChanged = Enabled != _appliedEnabled || McpAddress != _appliedMcp;
        if (tcpChanged) { try { CommandServer.Restart(); } catch (Exception e) { PluginLog.LogError($"tcp restart: {e.Message}"); } }
        if (mcpChanged) { try { McpHost.Restart(); } catch (Exception e) { PluginLog.LogError($"mcp restart: {e.Message}"); } }
        MarkApplied();
    }

    private static bool _appliedEnabled = true;
    private static string _appliedTcp = DefaultTcp;
    private static string _appliedMcp = DefaultMcp;

    public static void MarkApplied()
    {
        _appliedEnabled = Enabled;
        _appliedTcp = TcpAddress;
        _appliedMcp = McpAddress;
    }
}
