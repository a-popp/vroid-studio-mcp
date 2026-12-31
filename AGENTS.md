# AGENTS.md — working in the `vroid-studio-mcp` repository

<!-- BEGIN MANAGED WORKSPACE BLOCK v1 -->

## Unified workspace control plane

- This block and the `.devin` shims are generated from `E:\Developer\.devin`: change the canon there and regenerate, never the copies. This project's own instructions own its architecture and workflow.
- Never commit, print or casually read secrets, dotenv files, private keys, machine-local MCP files or token-bearing KitWright URLs.
- Get explicit approval before destructive filesystem or git operations, cloud/email/DNS mutations, purchases or publishing. Never claim verification you did not perform.

<!-- END MANAGED WORKSPACE BLOCK -->

Entry point for developers and AI agents working on this repository.

## What this is

`vroid-studio-mcp` is a BepInEx plugin that reverse-engineers and programmatically controls the
**VRoid Studio 2.14.0 / Unity 6000.0.62f1** IL2CPP build. It hooks the editor's internal API through BepInEx + Harmony +
Il2CppInterop and exposes it to clients as an MCP server (plus a raw line protocol for debugging and
scripting). We never rewrite or automate the GUI: we only call existing engine methods and read
state, which is why editing is designed to keep working with the window unfocused or minimized
(platform-specific caveats are documented in `docs/quirks.md`).

## Documentation

- [`README.md`](README.md) — end-user documentation.
- [`docs/internal-api.md`](docs/internal-api.md) — reverse-engineered internal API: terminology, key
  classes, hook map (RVA), events, VRM-export entry points.
- [`docs/external-api.md`](docs/external-api.md) — the client-facing contract (MCP): sections →
  categories → presets/parameters, colors, camera, screenshots, batch, transports.
- [`docs/architecture.md`](docs/architecture.md) — plugin layers and how to add code/tests.
- [`docs/quirks.md`](docs/quirks.md) — engine behaviours that are easy to get wrong (read before
  editing the plugin).
- [`docs/macos.md`](docs/macos.md) — macOS status.
- [`docs/artist-agent-prompt.md`](docs/artist-agent-prompt.md) — an example agent system prompt.
- `output/il2cpp/index/` — generated dump index (`types.jsonl`, `methods.tsv`), not in git.

**Documentation language.** All documentation in this fork is written in **English**. Do not add
Russian prose or other parallel translation files.

## Repository layout

| Path | Contents |
|---|---|
| `plugin/VroidStudioMcp/` | plugin sources (C#, .NET 6, BepInEx 6 Unity.IL2CPP) |
| `config/BepInEx.cfg` | production BepInEx config with console/disk logging disabled |
| `data/i18n/`, `data/labels/` | shipped overlays: corrected labels and preset names |
| `tools/index_dump.py`, `tools/q.py` | dump indexing / search |
| `tools/api-tests/` | external protocol/queue/render test harness |
| `tools/vlm-labeler/` | standalone VLM preset-labeling harness |
| `run/` | local app sandbox (app + BepInEx + artifacts), not in git |
| `output/` | Il2CppDumper output, not in git |

The plugin is a regular (not `partial`) `Plugin` entry class; layers are standalone static classes.
See [`docs/architecture.md`](docs/architecture.md) for the full tree and layering rules.

## Build and run

Prerequisites: the .NET SDK, and a VRoid Studio installation with **BepInEx 6 (Unity.IL2CPP)** and
its generated `BepInEx/interop/` assemblies. The build takes its BepInEx references from a prepared
app directory (`GameDir`, default `run/game`; override with `-p:GameDir=<path>`).

```bash
dotnet build plugin/VroidStudioMcp/VroidStudioMcp.csproj -c Release
```

Deploy and run:

```bash
# deploy (paths relative to the app directory)
cp plugin/VroidStudioMcp/bin/Release/VroidStudioMcp.dll <app>/BepInEx/plugins/
cp -r data/i18n data/labels <app>/                   # required data overlays
cp config/BepInEx.cfg <app>/BepInEx/config/          # optional: keeps logs off

# run
#   Windows          -> launch VRoidStudio.exe
#   Linux Wine        -> wine VRoidStudio.exe
```

BepInEx does not reload plugins, so **restart the app after every build**. The shipped
`config/BepInEx.cfg` disables logging (`[Logging.Console]` and `[Logging.Disk]` `Enabled=false`) — no
log file, no extra output window.

**Background launch (Linux/Wine, for debugging and screenshots).** A plain `wine … &` from a
non-interactive session may block or be killed with the shell. Detach fully and redirect all fds:

```bash
setsid bash -c 'cd <app> && DISPLAY=<DISPLAY> XAUTHORITY=<XAUTH> \
  WINEDEBUG=-all exec wine VRoidStudio.exe' >/tmp/vroid_run.log 2>&1 </dev/null & disown
```

`DISPLAY`/`XAUTH` are host values (find them with `pgrep -a Xwayland` and the `/tmp/.X11-unix/X*`
socket). Without an X connection the engine still runs but the UI is not drawn; an invalid auth
crashes the process (`xcb_connection_has_error`). On Windows these are not needed.

## The control interface

- **MCP (Streamable HTTP): `http://127.0.0.1:17891/mcp/`** — the primary client surface
  (`initialize` / `tools/list` / `tools/call`), authenticated with a bearer header by default.
- **Raw line protocol: `127.0.0.1:17890`** — text / JSON-RPC 2.0, intended for debugging and
  scripting (e.g. `telnet`/`nc` or a small Python client), with an `auth` handshake by default.

Both dispatch ordinary editing operations to the same main-thread command queue (MCP liveness/meta probes can bypass it). The complete command/tool reference, argument
semantics, formats and transport details are in [`docs/external-api.md`](docs/external-api.md) — do
not duplicate them elsewhere. Start from `state` / `sections` / `categories` / `enter`; section and
category names are case-sensitive, and `enter` returns a single list of numeric and color parameters
with stable `path`s.

Configuration lives in `<app>/BepInEx/config/com.kokokoshka.vroidstudiomcp.servers.json`: loopback
addresses, `require_auth`/`auth_token`/`allowed_origins`, request/connection limits, `dev_tools`,
`param_trace` (per-setter `param_trace.log` trace; also logs at `Debug`, expensive),
`dump_artifacts` (diagnostic file dumps; off unless re-verifying a new editor build), `dialog_trace`
(dialog-window tracing; see [`docs/quirks.md`](docs/quirks.md)), `max_batch_ops`, and preview-quality flags
(`msaa_samples`, `render_scale`, `aniso_filtering`). Only the enabled flag and listener addresses can
be changed from the in-app Settings dialog, section **Programmatic Control (MCP)**. The token is machine-local:
never print it, commit it, or copy it into chat; load it programmatically when a test or client needs it.


## Development pipeline

### Hygiene gate

`python3 tools/check_hygiene.py` is the canonical publication gate (stdlib only): secret-pattern
scan, Cyrillic scan (the fork publishes English-only — no Cyrillic may enter publishable files),
machine-local path leak scan, merge-marker detection, JSON validity, and large-file tracking.
`tools/check_hygiene_selftest.py` plants violations and proves the gate catches them; run both.
They must pass before every push. `tools/install-hooks.ps1` installs git hooks that enforce this:
`pre-commit` scans staged files, `pre-push` runs the full gate plus a plugin compile (the compile
step needs a game directory — set `GAME_DIR` in the environment or prepare `run/game`; it skips
with a notice otherwise). PowerShell scripts in this repo are ASCII-only: without a BOM,
PowerShell 5.1 misreads UTF-8 punctuation as cp1252, whose smart-quote bytes are string
delimiters and break parsing.

### Local verification

`tools/verify_local.ps1` is the one-command full gate: hygiene, plugin build, labeler build, and —
when the app is running — in-plugin smoke tests plus the complete external harness. Use it before
release pushes. `tools/tcp_cmd.py` sends one command to the live raw protocol (useful for tests and
debugging); the harness and the TCP client read the machine-local token from the plugin
configuration themselves.

### CI (GitHub Actions)

`.github/workflows/ci.yml` runs on every push/PR: the hygiene gate and its self-test, Python/shell
syntax checks, the harness PNG-codec self-test, a gitleaks scan, and the VLM labeler build.
**The plugin itself cannot compile on hosted runners** — it references IL2CPP interop assemblies
generated from the proprietary VRoid Studio installation, which are never committed and must not be
redistributed. Full compile + runtime validation is therefore a documented local gate
(`verify_local.ps1`), not a CI step. Do not commit interop assemblies or game files to enable CI
compilation. Dependabot keeps the workflow's actions current (`.github/dependabot.yml`); the plugin
and tools have no third-party package dependencies, so there is nothing else to monitor.

### Releases

Releases are assembled locally with `tools/package-release.sh` (builds the plugin, stages the DLL,
config, i18n and labels, writes `dist/vroid-studio-mcp-<version>.zip`). The version is the single
constant in `plugin/VroidStudioMcp/Runtime/BuildInfo.cs` — bump it there. Publish only after
`verify_local.ps1` passes completely, including the full harness.

## Testing

### In-plugin tests

Tests are classes `Tests/<Name>.cs : VroidTest` with a linear `IEnumerator Run()` driven on the main
thread by `TestRunner` (not Unity coroutines). Run them over the command channel:

```
test <name> <path.vroid>
```

They write their own `*_result.json` reports. Registered names are `apitest`, `argparsetest`, `basehairtest`,
`camstate`, `camtest`, `camwalk`, `cattest`, `catwalk`, `colorparse`, `colormap`, `colortest`,
`colortestall`, `createtest`, `customcollectiontest`, `customitemtest`, `enumerationtest`, `exittest`,
`eyetest`, `hairclear`, `haircolortest`, `hairglobal`, `hairrestore`, `icons`, `labeltest`, `mcptest`,
`paramwalk`, `pathtest`, `presettest`, `presetwalk`, `previewtest`, `renderchange`, `scopetest`,
`selftest`, `sidebar`, `thumbnaildirect`, and `timescalefuzz`.

`apitest`, `argparsetest`, `colorparse`, `enumerationtest`, `labeltest`, `pathtest`, and `timescalefuzz` do not open a
model. `createtest` creates its own temporary models instead of using the path as an input file. Most
other tests open the supplied model; `customitemtest` and `customcollectiontest` require one. The
`test` command accepts the path argument even when a model-free test ignores it.

### Testing rules

- **Deterministic runs only.** Do not rely on external `sleep`; tests wait for engine signals. Tests
  do not automatically quit the app unless the individual test explicitly does so.
- **New tests should go through production handlers**, not manual `Invoke`. `CommandDispatcher.TestEnter/
  TestSelectPreset/TestSetParam/TestPreview*` arm the signal (`Signals.Arm()`) and settle; a raw
  `Invoke(..., "set_IsSelected", true)` with a fixed pause is a race and can mask real bugs.
- **Model readiness** is `IsUpdatingModel true→false`, not a timer. Add timeouts and a non-empty
  render fallback (the engine is occasionally slow).
- **Screenshots:** compare hashes only after **3 consecutive identical frames** to avoid flicker
  false-positives. Confirm a parameter change by a hash difference before/after, then restore.
- **Never patch `.ctor` of proxies/base classes or async methods** — see `docs/quirks.md`.

The `renderchange` test drives the production handlers and requires that valid number/color/preset
changes alter the stable preview hash, while invalid commands error without changing it. `sidebar`
switches sections and compares fixed window-region hashes.

### External harness

`tools/api-tests/api_tests.py` (stdlib only) runs against an already-running app and covers what an
in-plugin test cannot (an in-process MCP call would deadlock on the shared queue): protocol
negotiation, concurrency/batch queue semantics, guards, the end-to-end "change → screenshot
changed" render check, argument stress and error handling. The `textures` suite covers the
texture-layer pipeline (inventory, begin-edit conversion, export/import roundtrip, undo/redo
restoration, skin prepare) plus `body_height` and `set_params` batch validation; texture facts are
documented in `docs/texture-validation.md` and `docs/texture-pipeline.md`.

```bash
python3 tools/api-tests/api_tests.py --model <absolute-path.vroid>   # all suites
python3 tools/api-tests/api_tests.py --suite protocol --list
```

`--model` is required (pass `''` to skip model-dependent suites/checks). Use an absolute host path: `open` is
resolved by the app process, not by the harness's working directory. Exit code is non-zero on failure.

The hardened server requires authentication. Pass `--token <token>` or set `VROID_MCP_TOKEN`; when
neither is present the harness reads the machine-local plugin configuration itself (search order:
`$GAME_DIR`, `run/game` in the checkout, then the standard Steam install path) and never prints the
value. `tools/tcp_cmd.py` resolves the credential the same way. Do not print or commit the value.
For TCP probes the harness performs the explicit `auth` handshake with the same credential, and the
`security` suite additionally verifies wrong and missing credentials with generated invalid values.

## Nuances that most often break things

- **Selecting a preset** only via `PresetOptionViewModel.set_IsSelected(true)`; it invokes the stock
  `_presetSelectAction`. Do not call `Context.LoadAndReplaceTransferableGroup` manually.
- **Synchronization by event:** after any change (preset/parameter) wait for `UpdateSelectedPresets`
  or `IsUpdatingModel true→false` before taking a frame or moving on. Polling screenshots during
  application throttles the async rebuild. Make API setters resolve on a signal, not a timer.
- The preview is the RT of the 3D camera **`NormalLayerCamera`** (clean, size-stable viewport);
  cropping the center of `MainCamera.targetTexture` is only a fallback.
- `CategoryViewModel.UpdateIsSelectedCategory` is a bulk update — not a signal of the current
  category.
- Quitting blocks on the unsaved-changes dialog; save (or discard) first.

## Provenance

Most of the upstream reverse engineering and initial implementation were produced with AI coding agents
(**DeepSeek V4.1 Flash** in **OpenCode**), and upstream reports that those changes were manually reviewed
and runtime-verified before acceptance. This fork preserves that provenance; fork changes should be
reviewed and validated against the running app with the same determinism standards.

## Conventions

- Comments only where they add value (the project keeps a minimum of comments).
- Command arguments are parsed through `Commands/ArgParse.cs` (strict, actionable errors); do not add a
  per-handler boolean/switch parser or a silent fallback.
- Refer to VRoid Studio as the **app** (a 3D editor), not a "game", in documentation and comments.
- **Documentation language:** all docs in English.
- Code and identifiers are English.
- Not committed to git: the app, BepInEx, dumps, `run/`, and binary tools (see `.gitignore`).
