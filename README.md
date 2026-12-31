# vroid-studio-mcp

[![CI](https://github.com/a-popp/vroid-studio-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/a-popp/vroid-studio-mcp/actions/workflows/ci.yml)

![vroid-studio-mcp promo](docs/media/promo.gif)

`vroid-studio-mcp` is an adapter between the **VRoid Studio 2.14.0 / Unity 6000.0.62f1 editor** and AI agents. It lets an MCP client
(Claude Desktop, OpenCode, …) create and edit characters in the real editor: pick presets, move
sliders, change colors, frame the camera, inspect the result, and save — all under the agent's
control, while you keep working in VRoid Studio as usual.

This repository is the security-hardened fork maintained at
[`a-popp/vroid-studio-mcp`](https://github.com/a-popp/vroid-studio-mcp), derived from
[`brainrom/vroid-studio-mcp`](https://github.com/brainrom/vroid-studio-mcp). The fork preserves the
upstream editor-automation surface while changing the local transport default to authenticated,
loopback-only operation. The reverse-engineered hook map is build-specific: do not assume later VRoid
Studio versions are compatible until their assemblies have been re-dumped and the runtime suites pass.
See [SECURITY.md](SECURITY.md) and the migration notes in [docs/external-api.md](docs/external-api.md)
before updating existing clients. The BepInEx plugin GUID and configuration filename retain the upstream
`com.kokokoshka.vroidstudiomcp` identifier for compatibility; that identifier is not a statement of
current maintenance.

## Features

- **Character creation and editing** — create or open a character, let the agent build it, and save
  it (`.vroid`).
- **Structured editor control** — work through the supported editing surface: sections (`Face`,
  `Hairstyle`, `Body`, `Outfit`), categories, presets, and individual sliders/colors.
- **Live visual feedback** — the agent receives rendered previews of the model and preset
  thumbnails, so it decides by looking instead of guessing.
- **High-quality preview render** — configurable MSAA and supersampling (SSAA) plus anisotropic
  filtering keep the preview clean and crisp for the agent to judge.
- **Readable preset names** — VRoid ships no human-friendly names; the plugin supplies them, so
  presets are told apart by meaning rather than an internal id.
- **Corrected English labels** — the editor's English translation gives different sliders the same
  name; the plugin fixes these in the interface.
- **Secure-by-default local control** — loopback-only listeners, a generated machine-local bearer
  credential, browser Origin/CORS rejection, Host validation, and request/connection limits.
- **Texture-layer editing** — export clothing and skin texture layers as lossless PNGs, reimport them
  after editing in any external tool, recolor in place with shading preserved, and manage layer
  visibility/opacity. Face/body skin converts to editable layers through the editor's own prepare
  flow. Designed for agentic paint pipelines (see `docs/texture-pipeline.md`).
- **Native undo/redo** — texture edits, parameter changes and conversions are ordinary entries of the
  editor's own history, so undo/redo roll them back exactly like manual work.
- **Batch parameter edits** — `set_params` validates a whole batch before touching the model, so a
  malformed entry never produces a half-applied edit; `body_height` exposes the editor's own height
  readout.

## How it works

- The plugin attaches to VRoid Studio's **own internal API** and calls it directly. It does **not**
  synthesize mouse/keyboard input or scrape pixels to operate controls, so it is precise and reliable.
  Rendered frames are captured only as explicit inspection output.
- Because editing operations do not depend on window focus or synthesized input, the plugin is designed
  to **keep working while the window is in the background or minimized** — start a long edit, switch
  to another app, and the agent keeps going.
- **The inherited Linux/Wine workflow is documented.** If you run VRoid Studio through Wine on Linux,
  paths are translated in both directions automatically, so agents and scripts on your computer can use
  normal Linux paths for open/save. This fork's release validation was performed on native Windows;
  treat Wine behavior as inherited upstream support rather than a freshly revalidated release target.

## Requirements

- **VRoid Studio 2.14.0 for Windows** — [official website](https://vroid.com/en/studio). Native Windows
  is this fork's validated release target; the inherited Wine workflow is documented but not a validated
  release target here.
- **BepInEx 6 for Unity IL2CPP** — download
  [BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.788](https://builds.bepinex.dev/projects/bepinex_be/788/BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.788%2B5b766a3.zip)
  (SHA-256 `f4cc496bd098a0df4164b81e3737297707f13a47c2478dba2f60eefab784817a`).
  BepInEx bundles everything else the plugin needs.

## Installation

1. Install the BepInEx build from **Requirements** into your VRoid Studio folder, then launch the app
   once so BepInEx finishes setting itself up.
2. Copy the plugin file into BepInEx's plugin folder, so you end up with:
   ```
   <VRoidStudio>/BepInEx/plugins/VroidStudioMcp.dll
   ```
3. Copy the two data folders into the VRoid Studio folder (the one containing `VRoidStudio.exe`):
   ```
   <VRoidStudio>/i18n/      # corrected English labels
   <VRoidStudio>/labels/    # readable preset names
   ```
4. Optional: copy the included BepInEx config to keep log files off:
   ```
   <VRoidStudio>/BepInEx/config/BepInEx.cfg
   ```
5. Start VRoid Studio. The plugin is now serving an authenticated MCP endpoint at
   `http://127.0.0.1:17891/mcp/`. On first run it creates a machine-local bearer credential in
   `BepInEx/config/com.kokokoshka.vroidstudiomcp.servers.json`. Do not copy that value into chat,
   logs, screenshots, or committed files.

### What's in the release

The archive ships **only this plugin and its data** — never VRoid Studio itself and never BepInEx
(both are things you install separately):

```
BepInEx/plugins/VroidStudioMcp.dll   the plugin
BepInEx/config/BepInEx.cfg      BepInEx config with logging turned off
i18n/                           corrected English labels
labels/                         readable preset names
README.md  SECURITY.md  LICENSE
```

## Getting started

Point your MCP client at the local endpoint and configure it to send the machine-local bearer
credential as an `Authorization` header. The exact client syntax varies; for Devin CLI this repository
includes an explicit helper that writes only ignored project-local configuration and never prints the
credential:

```powershell
python tools/local_setup.py --game-dir "C:\Program Files (x86)\Steam\steamapps\common\VRoid Studio" --write-devin-config .
```

For a source checkout, the same helper can also perform explicitly requested local setup steps such as
`--install-bepinex`, `--build`, `--deploy`, `--ensure-auth`/`--rotate-auth`, and `--start`; run
`python tools/local_setup.py --help` for exact usage. Every mutation is opt-in.

The resulting ignored `.devin/mcp_config.local.json` has this shape (the real value is intentionally
not shown here):

```json
{
  "mcpServers": {
    "vroid-studio-mcp": {
      "url": "http://127.0.0.1:17891/mcp/",
      "transport": "http",
      "headers": { "Authorization": "Bearer <machine-local-token>" }
    }
  }
}
```

For other MCP clients, use the same URL and static bearer header in whatever local secret mechanism
that client provides. If a client cannot send headers, it cannot use the hardened default
configuration; do not disable authentication merely to accommodate a client on an untrusted machine.

Then just ask the agent for what you want, for instance: *"Create a female character, give her a
short bob and green eyes, then save it to my Documents."* The agent inspects the current sections,
presets and parameters, applies changes, and checks the result on the rendered preview.

## Configuration

Settings live in `<VRoidStudio>/BepInEx/config/com.kokokoshka.vroidstudiomcp.servers.json`. The defaults
are sensible; the ones you might care about:

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `true` | turn the control server on/off |
| `require_auth` | `true` | require the machine-local bearer credential on MCP and TCP |
| `allowed_origins` | `[]` | browser origins allowed by CORS (case-insensitive exact matches); empty means no browser access |
| `max_request_body_bytes` | `1048576` | maximum MCP JSON body size |
| `max_tcp_line_chars` | `65536` | maximum raw-protocol line length |
| `max_http_connections` | `32` | concurrent MCP connection limit |
| `max_tcp_connections` | `16` | concurrent raw-protocol connection limit |
| `msaa_samples` | `4` | smooths the preview (applied on restart) |
| `render_scale` | `2` | renders the preview at higher resolution for a crisper image |
| `aniso_filtering` | `true` | sharper textures at an angle |

`auth_token` is generated automatically when absent. Treat it as a machine-local secret. Both listener
addresses must remain loopback; a non-loopback value prevents the affected listener from starting.

If the preview feels slow, set `render_scale` to `1`.

The enabled flag and listener addresses can also be edited inside VRoid Studio: open **Settings** from
the account icon and look for the **Programmatic Control (MCP)** section at the top. Render-quality,
developer, authentication, and limit settings remain file-only.

## Documentation for developers

- [docs/internal-api.md](docs/internal-api.md) — the reverse-engineered internal API of VRoid Studio.
- [docs/external-api.md](docs/external-api.md) — the control surface exposed to clients (MCP).
- [docs/architecture.md](docs/architecture.md) — how the plugin is built and how to extend it.
- [SECURITY.md](SECURITY.md) — security posture, credential handling, and reporting.
- [docs/quirks.md](docs/quirks.md) — engine behaviours that are easy to get wrong.
- [docs/texture-pipeline.md](docs/texture-pipeline.md) — the external texture-pipeline contract
  (roundtrip guarantees, session-local ids, UV probing, generator integration).
- [docs/texture-validation.md](docs/texture-validation.md) — validation evidence for the texture
  tools, undo/redo, batch parameters and skin prepare.
- [docs/macos.md](docs/macos.md) — macOS status.
- [AGENTS.md](AGENTS.md) — build/test workflow and conventions.

[docs/artist-agent-prompt.md](docs/artist-agent-prompt.md) is an example system prompt for an agent
that acts as a character artist.

## macOS

macOS is **not part of this release**. Upstream research notes describe a separate native Apple-Silicon
BepInEx/Il2CppInterop stack on which the plugin was once brought up, but that stack is not included,
standardly distributed, or revalidated by this fork. Treat macOS support as experimental research, not
a supported installation target. See [docs/macos.md](docs/macos.md).

## AI disclosure

Most of the upstream reverse engineering and initial implementation were produced with AI coding
agents: **DeepSeek V4.1 Flash** running in **OpenCode**. Upstream reports that AI-generated results were
manually reviewed and verified against the running app before acceptance. Fork hardening changes are
likewise expected to be reviewed and validated with deterministic in-plugin and external runtime tests.

## Legal

This is an interoperability and automation project. VRoid Studio, BepInEx and other third-party
components belong to their owners and are not included. Use at your own risk.

## License

[MIT](LICENSE) © Ilya Chelyadin and vroid-studio-mcp contributors.
