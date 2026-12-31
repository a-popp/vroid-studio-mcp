# External API

This document defines how VRoid Studio is exposed to clients. It is the client-facing contract: the
model of the editor (sections → categories → presets/parameters), the semantics of each operation,
and the transport details a client must respect.

## Transports

Editor control is offered over MCP (Streamable HTTP), with a raw line protocol as a
debugging/scripting companion. Both dispatch shared editing operations to the same `CommandDispatcher`
on the Unity main thread. The raw protocol additionally exposes development commands and MCP adds the
`help`/`status` meta-tools, so the full surface is not identical. Both listeners are loopback-only.

| Transport | Default address | Purpose | Authentication |
|---|---|---|---|
| MCP (Streamable HTTP) | `http://127.0.0.1:17891/mcp/` | primary client interface (`initialize` / `tools/list` / `tools/call`) | `Authorization: Bearer <machine-local token>` |
| Raw line protocol | `tcp://127.0.0.1:17890` | debugging/scripting; text line or JSON-RPC 2.0 | first line: `auth <machine-local token>` |

Configuration is stored in `<BepInEx>/config/com.kokokoshka.vroidstudiomcp.servers.json`; only the
enabled flag and listener addresses are editable from the in-app Settings dialog, section **Programmatic
Control (MCP)**. `dev_tools`, security-critical values, render-quality settings, and limits are file-only.

### Wire framing

- MCP accepts one JSON-RPC object per HTTP POST. Top-level JSON-RPC batch arrays are rejected; use the
  MCP `batch` tool for ordered operations. Requests without an `id` are notifications and receive an
  empty HTTP 202 response. In addition to the MCP methods, the JSON-RPC method `ping` is answered
  directly without entering the editor's main-thread queue. Tool results are MCP content blocks;
  ordinary results are serialized JSON in a text block, image operations add image blocks, and tool
  failures use `isError:true` with a readable message.
- After the raw-protocol `auth` handshake, each input line produces one JSON response line. A line
  starting with `{` is parsed as a JSON-RPC request whose `params` are positional; a line starting
  with `[` is a sequential batch whose items are command strings or `{method, params|args}` objects;
  any other line is parsed as whitespace-separated text with double-quoted grouping. Text responses
  use `{"ok":true,"result":...}` or `{"ok":false,"error":"..."}`.

For raw-protocol optional boolean/enum flags, both the historical bare positional spelling (`true`,
`now`) and the documented `name=value` spelling (`discard=true`, `wear=now`) are accepted. MCP uses
ordinary named JSON properties instead.

## Transport security and authentication

The control surface can write model files, so this fork is secure-by-default even though it is a
loopback service:

- `require_auth` defaults to `true`. On first run the plugin generates a random 256-bit hexadecimal
  `auth_token` in `servers.json` when one is absent. The token is machine-local configuration; it is
  never written to logs, status responses, tool output, or the settings UI.
- MCP clients must send `Authorization: Bearer <token>`. Missing or incorrect credentials receive
  HTTP 401 with a Bearer challenge. Token comparison is constant-time.
- Raw TCP clients must send `auth <token>` as the first line. Until authentication succeeds, every
  command is rejected.
- Bind addresses must be loopback (`127.0.0.1`, `localhost`, or `::1`). A non-loopback listener
  configuration prevents the affected server from starting and is rejected by the settings UI. Both
  services additionally reject non-loopback remote endpoints at request/connection time as defence in depth.
- HTTP `Host` validation is enabled as a DNS-rebinding defence. The request URL host and port must
  match the configured loopback listener.
- Browser origins are denied by default. There is no wildcard CORS. A request carrying an `Origin`
  header is rejected unless it case-insensitively matches a complete `allowed_origins` entry;
  `Origin: null` is not accepted. Native clients normally do not send `Origin` and are unaffected.
  CORS preflight is
  answered only for an explicitly allowed origin and includes `Authorization` in the allowed headers.
- Request and connection bounds are enforced: `max_request_body_bytes` (default 1 MiB, HTTP 413),
  `max_tcp_line_chars` (default 64 KiB), `max_http_connections` (default 32, HTTP 429 when exceeded),
  and `max_tcp_connections` (default 16). These are availability guardrails, not a complete DoS
  solution.

`require_auth=false` is an explicit compatibility escape hatch for trusted local automation. It does
not weaken the loopback, Host, or Origin checks; disabling authentication is not recommended.

### Migration from unauthenticated clients

Clients written for upstream versions must be updated before connecting to this fork:

1. Read the machine-local token through the client platform's secret mechanism or use
   `tools/local_setup.py` to write ignored client-local configuration; do not hard-code it.
2. Send it as `Authorization: Bearer <token>` on every MCP HTTP request. For the raw protocol, send
   `auth <token>` as the first line and wait for the handshake result before sending commands.
3. Use an exact loopback URL/host matching the configured listener. Do not rely on wildcard CORS:
   browser clients need an exact entry in `allowed_origins` and should generally use a native local
   companion instead.
4. Handle explicit file-operation errors: save-as overwrite now needs `overwrite=true`, leaving a
   dirty session needs `discard=true`, and `exit` requires an explicit mode while unsaved changes exist.

Wire protocol shapes, tool names, JSON-RPC methods, and ordinary command arguments are otherwise
unchanged unless noted in this document.

## Design principles

- The interface mirrors the editor's UI structure rather than exposing a flat list of every editable
  parameter: a client navigates section → category → (presets / parameters).
- Only stable `id`/`label`/`value` leave the plugin; Il2Cpp handles, RVAs, marshaling and
  event-based synchronization stay internal.
- Every mutating call is **blocking for the client**: the request enters the main-thread queue, the
  client waits, and the operation resolves on an engine event (`UpdateSelectedPresets` /
  `IsUpdatingModel true→false`), with a timeout as fallback. Screenshots are captured only after
  resolution (capturing during a rebuild throttles it).
- `initialize.instructions` returns the workflow, semantics and formats, and section labels are
  listed in the tool descriptions, so `sections` is not required as the first call.

## Threat model

The service targets a **local client on loopback** and now includes baseline resistance to the two
most important local confused-deputy cases: browser drive-by requests and accidental exposure on a
non-loopback interface. It is still not a hardened multi-tenant network service and must not be
exposed to a LAN or the Internet.

- Authentication, loopback binding, Host validation, exact-origin CORS, request-size limits, and
  connection limits are described in **Transport security and authentication**. They are covered by
  the external `security` suite.
- For any invalid, missing or wrong-typed argument the client receives a clear error; the server does
  not return HTTP 500 and does not leave the session ambiguous — `ping` (MCP, bypassing the queue)
  and `state` must keep responding. This is covered by the `misuse` test suite.
- Large-request behaviour is bounded by transport and batch limits, but a local process that already
  has the token can still consume editor resources. Treat the token as a machine-local secret and do
  not expose it to untrusted clients.
- Guards against mistakes: `open` rejects non-files and non-regular files (directories,
  special files); save-as is constrained to `.vroid`; overwrite and unsaved-discard operations require
  explicit opt-in; the camera rejects non-finite and absurd magnitudes (`|v| > 1e6`); numbers, colors,
  indexes and preview ranges are range-checked.
- File commands operate on paths of the machine running the app. The API intentionally remains a
  powerful local automation surface: the bearer token is the access boundary, not a sandbox.

## Session state

`state` → `{ready, updating, selectors, in_edit, section}`.

- `in_edit` — a model is being edited (true after `open` or activation of the edit root; false on the
  model-select screen and before the first open). Tracked by the `EditRootScreen.OnScreenActivate` /
  `BackToModelSelect` hooks with a plugin-owned `_inEdit` flag, because `IsEditModelActive` is not
  reset when returning to the menu.
- `ready = modelReady && in_edit`; `updating` — a rebuild is in progress (`IsUpdatingModel
  true→false`); `section` — the current section, or `null` outside the editor.
- `open` returns once `in_edit` and `ready` are true (model built, camera reset).

## Sections

- Exposed sections: `Face`, `Hairstyle`, `Body`, `Outfit` (UI labels; the enum mapping stays internal,
  `*Editor` is neither returned nor accepted).
- **Case-sensitive** (`Ordinal`): section and category must match the labels returned by
  `sections`/`categories` (`face`, `irises` → `unknown section`, `no tab`). The errors are
  actionable: `unknown section` lists the valid labels, `no tab` lists the tabs of the section.
  Parameter `label`/`key`/`path` matching is case-insensitive. Category labels can vary with editor
  version and UI language (for example iris editing may appear as `Irises` or `Eyes`); always use the
  exact labels returned by the running editor instead of hard-coding examples.
- `Accessories` is not exposed yet; it uses a different UI rather than this preset-selector surface.
- `Look` (light/shadow) is not exposed; it is outside the current automation surface.
- `sections` → `[{id, title}]`; available offline.

## Categories

`categories(section)` → `{section, categories:[…]}`. The call switches the editor to `section` and
returns it; each entry is `{name, kind, params, colors, presets, has_clear_preset}`:

- `kind` — `parametric` if the category has its own adjustable parameters (numeric/colors), otherwise
  `preset-only`. Rules: Face/Body — by the presence of parameters; Hair — all tabs are `preset-only`
  except `Base Hair` (which has its own color); Outfit — `preset-only` at the tab level, because the
  sliders belong to the applied item (`enter` after selecting an item reports `parametric`).
- `params` / `colors` — the number of numeric / color parameters.
- `presets` — the number of presets; `has_clear_preset` — whether the tab has an empty (Clear) slot
  that removes the item entirely.

`has_clear_preset` semantics:

- `true` — the tab has a Clear slot selecting "nothing". While the tab is empty, `enter` returns an
  empty list and `needs_preset:true`. Outside Outfit, once any real preset is selected the parameter
  schema is the same for every preset in that category; Outfit remains item-specific. This flag is not
  equivalent to `needs_preset` (a tab with a Clear slot may already be filled).
- `false` — no Clear slot; a preset is always applied and **replaces** all parameter values.

Kind and counters are read from the eager VM collection and are correct immediately, without warming
up by entering. Outfit is the exception: its sliders belong to the applied item, so its tabs always
report `preset-only`/`0` and the authoritative source is `enter` after selecting an item.

**`Expression Editor` is masked.** The node exists in the engine tree but is not exposed: it is not
listed by `categories`, and `enter`/`presets` respond `no tab`. Its data lives in
`FaceEditor.ViewModel`, not in the category tree (see `internal-api.md` §7).

**Preset names.** VRoid provides no human-readable names. `presets` returns a single `name` field per
preset: a human-readable label when known, otherwise the internal identifier; the empty/Clear preset
is named `"(clear)"`. The label source and maintenance are internal (see `internal-api.md`).

### Layers and overlap

- **Face: one key — one parameter.** `enter` returns a stable `key` (transferable key) for numeric
  parameters. The same `key` in different tabs is the same parameter: `Face Sets` aggregates
  eye-shape/contour/ears and shares keys with `Eyeliner`/`Eyebrows`/`Eyelids`/`Skin`. Selecting a
  preset in any such tab overwrites all keys it owns, including those visible in other tabs. There is
  no per-tab isolation; use the specific tab when editing a specific element, and expect a preset to
  overwrite shared keys.
- **Whole Sets (Outfit)** is `preset-only` with no own parameters: selecting a set applies items into
  other slots (`Tops`/`Bottoms`/`Dresses`/…). Fit is adjusted with sliders in those slot tabs
  afterwards.
- Clothing: `Tops` and `Bottoms` coexist; `Dresses` (Onepiece) is mutually exclusive with them —
  selecting a dress clears the top/bottom, and selecting a top or bottom removes the dress. Each slot
  remembers its item; no hidden/overlapped element is left behind.
- Parameters/colors of an overlapped or invisible element still apply, but are not visible until the
  element is uncovered (the upper layer removed). Likewise for an iris hidden by hair: the effect
  cannot be judged from the frame while the eye is not visible. This is correct engine behavior, not a
  plugin bug.

## Category and parameters

`enter(section, category, view?)` → `{category, kind, has_clear_preset, parameters[], globals?, item?, needs_preset?, view}`.

- `parameters` is a **single list** of the category's own parameters, numeric and color alike. Every
  entry carries `{index, path, kind: "float"|"combined"|"color", label, value, min, max}`; `min`/`max`
  are `null` for colors. Color entries additionally carry `{name, group, id}`; `key` is included when
  non-empty and `global:true` only when the color is a shared/global value.
- `path` is stable across repeated `enter` calls (`Section/Category/Name`; for global colors
  `Section/Name`); `index` is short-lived and valid only until the next `enter` or model change.
- `label` and the category/path strings are **language-bound** (they mirror the editor UI, so the
  agent's terminology matches the user's); `key` (and the color `id`) are language-independent.
  Prefer `key` for language-independent addressing.
- `key` is the stable system id (transferable key) when available. Numeric parameters are
  `SingleParameterViewModel` / combined variants (`Value` / `CombinedValue`).
- Color is a parameter too (`kind="color"`, value `#RRGGBB`).
- When two parameters collide on a label within a tab, `path` is disambiguated with ` #1`, ` #2`, …
  (the full `path` is unambiguous).
- `globals` holds the section's **shared** colors (hair Main/Emission, skin base). These are single
  values addressed from several tabs via a section-level path (`Skin/Color`, `Hairstyle/Main`) and
  are therefore not duplicated into `parameters`. Their entries still carry `global:true`.

Setting: `set_param(section, category, index, value)`, where the `index` argument may be a path,
label, key, or numeric index, dispatched by `kind` (number or `#RRGGBB` / `r,g,b`). `path` is preferred; `label`/`name`, `key` and `index` are also
accepted. `r,g,b` must be in 0..1; `NaN`/`Infinity` are rejected (they send the engine into an
infinite rebuild). Numeric read-back is rounded to 3 digits as in the UI; writes are clamped to the
union of `[min,max]` and the current value; the color echo is normalized to `#RRGGBB`.

### Colors as parameters

- **Eyes (Iris)** — three separate color parameters (`Both`, `R Eye`, `L Eye`). `Both` changes both;
  `R`/`L` change one side (enables heterochromia). Verified by `eyetest`.
- **Hair** — two global colors, `Main` and `Highlight` (Emission), on Hairstyle tabs except
  `Base Hair`. The value is shared, so the path is tab-agnostic: `Hairstyle/Main`,
  `Hairstyle/Emission` (returned in `globals`), settable from any non-Base tab. The color panel
  requires the Level-0 preset `Hairstyle Sets`; while it is active the globals are available on any
  non-Base tab. The section has no numeric parameters. `Base Hair` has its own single color,
  `Hairstyle/Base Hair/Main Color`; the globals do not apply to it.
- **Skin** — the base color (Color/Dark/Light) is one value shared across `FaceSkin`/`BodySkin`/
  `NoseLighting`/`Eyelid`; it is returned once in `globals` as `Skin/Color`, `Skin/Dark Color`,
  `Skin/Light Color`, addressable from any of those tabs, with no per-group duplicates.

**Custom presets.** The user's saved items (the editor's Custom sub-tab) are part of the same preset
list, not a separate entity: `presets` returns one continuous list where custom items come **first**
(kind `custom`), then the stock presets (kind `preset`) and the Clear slot (kind `clear`). `id`
(equal to `index`) is the continuous value used everywhere, so both kinds can be listed, previewed
and selected through the same commands. Custom presets are global (saved on disk) and appear in every
model.

## Actions

The signatures below use positional shorthand. MCP `tools/call` and `batch` still require the exact
named keys from each tool schema. In particular, `select_preset` names its preset argument `index`
(the value is the `id`/`index` returned by `presets`), and `set_param` names its addressing argument
`index` even when that value is a stable path, label, or key rather than a numeric index.

- `presets(section, category, [source])` → `[{id, index, name, kind, selected}]` (`name`: label, else
  resource id; Clear: `"(clear)"`, kind `clear`; custom items kind `custom`). `id == index` is the
  continuous position. `source` (optional, default `all`) is a stateless filter: `all` (custom +
  stock), `presets` (stock only), `custom` (custom only). Filtering never renumbers entries, so a
  filtered result can contain gaps but every returned id still addresses the same item in
  `select_preset` and `preset_preview_*`. `selected` (`true`/`false`, `null` on the
  Clear slot) is the read-only applied-preset marker - the engine's `PresetOptionViewModel.IsSelected`.
  The label machinery is internal.
- `select_preset(section, category, index, [params])` — the `index` argument carries the `id`/`index` from `presets` (custom and stock share
  one id space). The Clear preset has kind `clear` (`ClearTransferableGroup()`). Returns the applied
  preset's `name` (label, else resource id) or `"cleared"`; `resourceName` is never exposed. With
  `params=true` it returns an object `{name, category, kind, has_clear_preset, parameters, item?}`
  (the same payload as `enter`), which lets an Outfit client obtain the new item's sliders without a
  second `enter`.
- `set_param(...)` — the single setter for numeric/combined and color values; the global `path` from
  `enter` is preferred, `index` is short-lived.
- `set_params(section, category, changes)` — validate-then-apply batch of up to 64 same-category
  changes. `changes` is a JSON array string of `{"selector", "value"}` entries, where `selector` uses
  the same addressing as `set_param`. Every selector and value is validated before the first setter
  runs, so a malformed, unknown, or duplicate entry rejects the whole batch and no parameter is
  touched (`...; no parameter setters called`). A setter that fails mid-apply reports the honest
  applied prefix plus `failed_index`. While the setters run the plugin attempts to hold the native
  model updater so the engine coalesces the batch into one rebuild; the result carries
  `native_rebuilds_suppressed` honestly (`false` when no updater could be held — on 2.14.0 the
  updater is not a Unity scene object, so suppression is never reported there) plus
  `model_rebuild_observed`. Blocking.
- `body_height` — the editor's own height readout: `{value (centimeters), label, unit_label,
  property_label}`. Requires the model to be open and idle.
- `undo` / `redo` — the editor's native history, one entry per call. Texture-layer operations,
  preset and parameter edits are all ordinary native history entries and undo exactly like manual
  editor work. Returns `{ok, can_undo, can_redo}`; `ok:false` with `nothing to undo/redo` at the end
  of the stack. `state` carries the same `can_undo`/`can_redo` flags.
- `create_custom_preset(section, category, name)` — create a named custom preset (a Custom sub-tab
  item) in one call; `name` is applied through the dialog-free registry rename, so it gets a
  meaningful identifier immediately. Returns `{section, category, id, name, kind:"custom", renamed}`
  where `id` is the preset's continuous id in `presets` (custom items come first). A fresh item starts
  as the editor-defined empty/custom template for that category; deeper item authoring is not exposed
  as an automation surface. Creating does not apply the preset; use `select_preset` for that. Blocking.
- `import_custom_preset(section, category, path, name?, wear?)` — import a reusable custom item
  (`*.vroidcustomitem`) from a host path into the Custom tab of the matching Hairstyle or Outfit
  category. The target category comes from the file, so a file imported from another tab in the same
  section lands in its own category (`category` in the result, plus `requested_category` when they
  differ). `name` optionally renames the new item. `wear` chooses whether the imported item is applied
  to the model (`"now"`) or only added to the library (`"later"`, the default). Returns `{imported,
  section, category, id, name, file, applied, wear_requested, type, count, renamed}`. Blocking.
- `export_custom_preset(section, category, index, path, save?, overwrite?)` — export the Custom-tab
  item with the `id` from `presets` to a `*.vroidcustomitem` file (the extension is appended when the
  path has none). Hairstyle and Outfit only, and the item may be worn or not. `save=true` (default)
  includes the worn item's current design in the exported file; for an unworn item that step is
  skipped (`saved:false`) and the stored file is exported as-is. `save=false` exports the stored file
  without touching the model. `overwrite=false` refuses to replace an existing file. Returns
  `{exported, section, category, id, name, path, bytes, worn, saved, save_requested}`. Blocking.
- `save(path?, overwrite?)` — without a path, saves in place (`saved`) and requires that the model
  already has a file; a freshly created model has none, so pass a path first instead of triggering the
  editor's native Save-As dialog. With a path, performs save-as (`MainActionHandler.SaveSync(path)`,
  no dialog) and returns the resolved path. Save-as paths must end in `.vroid`. Saving over the
  model's own current file is allowed; replacing any other existing file requires explicit
  `overwrite=true` and otherwise fails. Both variants are confirmed by a signal rather than a fixed
  pause (save-as: the file appears; in-place: the dirty flag `IsUnSaved` clears); otherwise
  `{ok:false,error}`. After save-as the path is registered on the engine/plugin session, so a later
  `save` without a path writes to the new file.
- `open(path)` — open an existing `.vroid` host path. Blocking: on return the model is built and
  `state.ready=true`. Valid only from the model select; with a model open it returns the same explicit
  save/discard guidance as `create`. Directories, missing paths, and non-regular files are rejected.
  Returns the resolved host path.
- `create <female|male>` — a new character from a built-in template (the same choice as the stock
  "Create New Model" dialog). Blocking, like `open`: on return the model is built and
  `state.ready=true`. Valid only from the start screen; with a model open it returns
  "first save/main_menu", forcing the caller to resolve pending changes explicitly (`save` →
  `main_menu`, or `main_menu` with `discard=true`). Returns `{gender, variant}`.
- `preset_preview_list(section, category, indexes)` and
  `preset_preview_range(section, category, start, count)` — visual selection of presets by the same
  continuous `id` (custom items included). The list variant takes 1..12 explicit ids; the range
  variant walks consecutive ids (`count` 1..12; out-of-range is an error, not trimmed). Each result
  element carries `{id, index, name, kind}` (the same as in `presets`), plus `ok` and either
  `{file, bytes}` on success or `error` when that one preview is unavailable/clear. `b64` also adds
  `data`; the other modes return image data through MCP content blocks rather than JSON. In MCP the
  images arrive as inline image blocks; `mode` controls writing `preset_<i>.png`. `b64`
  (range only) is the raw-protocol/VLM-harness spelling and returns base64 PNG in the JSON result; it
  is not part of the MCP tool schema. Caveats: some Face overlays
  (lips/lashes/cheeks) render on a generic head rather than the current model;
  clothing/hairstyle/eyes reflect the real preset. All previews carry the editor's fixed
  light/self-shadowing (e.g. a pink shadow on the neck), which is not a parameter and cannot be
  removed (the Look section is outside the API).
- `screenshot(mode)` — preview-only PNG. On MCP, `inline` (default) returns an image content block
  without writing to disk and `both` also writes `screenshot.png`; `file` writes only that file. The
  raw protocol defaults to `file` and reports the file/status rather than embedding image bytes.
  Requires an open model. The MCP `ui_screenshot` tool is the exception and works without one, but it
  is a developer tool hidden and rejected unless `dev_tools=true` in `servers.json`.
- `main_menu(discard?)` — return to the model select. A clean model returns without extra arguments.
  With unsaved changes the call fails unless `discard=true` is passed explicitly; otherwise save first.
  Unsaved edits are never discarded implicitly.
- **`batch`** — an array of operations executed sequentially on the main thread with a per-element
  result: `{method, arguments}` objects (MCP) or an array of commands (raw protocol). MCP `batch` takes
  **named arguments only**: `arguments` is an object with exactly the same keys as that tool's
  `inputSchema` (for example `{"method":"enter","arguments":{"section":"Face","category":"Eyes"}}`;
  use the exact category returned by `categories` on the running editor build).
  A positional array in `arguments` is rejected, an unknown key or a missing required argument is an
  error, so an operation can never silently land on the wrong parameter. `method` is any tool name,
  including `help`; array-valued arguments (e.g. `preset_preview_list` `indexes`) stay JSON arrays.
  For image-returning operations (`screenshot`, `ui_screenshot`, `preset_preview_*` with
  `inline`/`both`) it appends inline image blocks, each preceded by an `[op N] <method>` text marker,
  capped at 12 images / 8 MB per batch (excess dropped). The raw protocol returns text only. Batch
  size is bounded by `max_batch_ops` (`servers.json`, default 200, 0 = unlimited); exceeding it is an
  error before the batch starts. Raw-protocol operation arguments also accept `args`/`params`.
- **`status`** (MCP) — a liveness/queue probe answered **outside the main-thread queue** (like the
  JSON-RPC `ping`), so it works during a mutation or batch. Returns `{inflight?, inflight_seconds?,
  queued, batch?}`: the current command (if running > 3 s), the queue length, and the batch position
  `{index,total,method}`. Useful to recognize that a timed-out batch is still applying and avoid
  repeating it. No model required.
- **`help(topic?)`** (MCP) — detailed client guidance for `outfit`, `presets`, `hair`, `colors`,
  `values`, `tabs`, `camera`, `sessions`, or `paths`. With no topic it returns the topic list;
  an unknown topic also returns that list rather than an error. Read-only and model-independent.

## Texture layers

Every piece of clothing and every skin/face part in a model carries its textures as transferable
resources. Stock and preset items are **asset-backed**: their pixel data lives in the shared asset
and cannot be edited in place. The editor's own texture editor converts them on first use into
**editable images** with raster layers, and this API exposes exactly that flow. All texture mutation
commands go through the native history command system, so they are ordinary undoable editor edits —
`undo`/`redo` roll them back and forward exactly like manual work.

Identifiers come from the inventory and are **session-local**: transferable/image/node ids are
stable within one open-model session but are regenerated when the model is reopened (see
`docs/quirks.md`). Never hardcode them; resolve them through `texture_groups`/`texture_layers`
each session. Layer error messages are deliberately actionable when an id goes stale.

- `texture_groups` → `[{id, type, resource}]` — every transferable group of the active model
  (clothing, hair, skin, face parts). `type` is the engine's enum path, e.g.
  `TransferableGroupType.N00.Level1.Tops`; face/body skin end in `.FaceSkin`/`.BodySkin`.
- `texture_layers(group)` → per-transferable inventory: `[{transferable, type, images: [{image,
  editable, layers: [{node, name, opacity, visible, blend_mode}]}]}]`. A group whose items are still
  asset-backed lists its transferables with empty `images`.
- `texture_begin_edit(group)` — convert the group to editable layers, the same conversion the
  texture editor's Edit flow performs. Clothing uses the clothing conversion; face/body skin are
  dispatched to the skin prepare flow automatically, which creates the single `Original skin` layer
  (resolved and validated through the texture editor's own category metadata). Undoable. Repeating
  it on clothing adds a history entry without further effect; repeating it on prepared skin is a
  true no-op (`already_prepared:true`, no history entry). Skin returns
  `{ok, target, already_prepared, transferable, group}`.
- `texture_export(transferable, image, node, path, overwrite?, meta?)` — write one raster layer as a
  PNG (RGBA). `path` must end in `.png`; the command refuses to overwrite an existing file unless
  `overwrite=true`. With `meta=true` it also writes a self-describing `<path>.json` sidecar
  (`{transferable, image, node, width, height, exported_utc}`) for pipeline roundtrips — treat the
  ids in it as session-local. Re-exporting an unmodified layer is bit-identical, so a
  paint/edit/reimport loop roundtrips losslessly. Returns `{ok, path, width, height, bytes,
  meta_path}`.
- `texture_import(transferable, image, node?, path, as_new_layer?)` — replace a layer's pixels with
  a PNG, or stack it as a new layer above the existing content (`as_new_layer=true`, no `node`).
  Replace mode requires exact dimension equality; use a resampled copy or `as_new_layer` otherwise.
  Input validation is strict: PNG signature and IHDR, dimensions 1..4096 per side and at most 16
  megapixels, 64 MiB input cap, and the decoded size must match the header. Undoable. Returns `{ok,
  width, height, as_new_layer}`.
- `texture_recolor(transferable, image, node, r, g, b, mode?, strength?)` — recolor a layer in
  place, preserving alpha: in the default `multiply` mode shading, folds and shadows survive the
  recolor. `r/g/b` are 0..1 floats, `strength` blends the effect. Reports `opaque_pixels` so a
  client can sanity-check that it touched real content. Undoable.
- `texture_set_layer(transferable, image, node, key, value)` — change one layer property through
  native history: `name` (text), `visibility` (`true`/`false`), or `opacity` (0..1). Returns
  `changed:false` when the value already matches. Undoable.

The complete validated loop for agentic texture work is: `texture_groups` → pick group →
`texture_begin_edit` → `texture_export` (with `meta`) → edit the PNG with any external tool →
`texture_import` (`as_new_layer` to keep the original) → screenshot → iterate, with `undo` as the
safety net. See `docs/texture-pipeline.md` for the external-pipeline contract this is designed for.

## Camera

Subcommands: `reset`, `frame`, `angles`, `zoom`, `pan`, `projection`, `rotate`, `view`, `probe`.
Each call is blocking, waits for application, and returns
`{angles:{yaw,pitch}, distance, position, rotation, projection, fov}`; an unknown subcommand or a
missing/non-numeric argument yields `{"ok":false,"error":…}`.

- **`frame <region> [angle]`** — the primary inspection command. `region` sets the framing and orbit
  center: `body|face|head|upper|legs|feet`. `angle` (default `front`):
  `front|back|left|right|threequarter_left|threequarter_right`. E.g. `frame face right` (profile),
  `frame legs threequarter_left`.
- **`angles x y`** rotates around the current center (`x=yaw`, `y=pitch`; model front is `yaw 180`)
  and preserves the current distance and pan — it does not reframe. For a new region or angle use
  `frame`.
- **`projection`** toggles the projection; it is "sticky" — only `projection` changes it, `reset`
  restores the projection captured at open, and `frame`/`angles`/`zoom`/`pan`/`view` leave it alone.
- `frame` and an explicit `<region>` on `enter` re-aim from the front (yaw returns to front); pass an
  `angle` or follow with `camera angles` for other views.
- `rotate` takes a `CameraRotationMode` index; the valid values are listed in the tool schema and by
  `help('camera')` (resolved from the enum at runtime). `view` (numeric) is manual calibration and
  `probe` is diagnostics.
- Requires an open model (`no model open` otherwise).

### Camera policy

The plugin uses its own category→view policy. `ThumbnailCameraConfigResolver.Resolve(tgtype)` returns
the default for every category outside preview generation, so it cannot be reused. The policy maps:
Face → `face`; back hair → `head:back`, side hair → `head:threequarter_*`;
Body/Tops/Bottoms/Dresses → `body`; Socks/Shoes → `feet`; neck/hand accessories → `upper`.

Framing uses `SetCustomView(pos, center)`, where the center (and orbit center) is a fraction of the
avatar height from the renderer bounds and the distance is a fraction of the default; `frame` also
sets the angle. Each camera command waits for the rotation coroutine and one frame
(`WaitCameraIdle`), so `camera …` followed by `screenshot` in one `batch` yields a fresh frame.

## Exit

The agent must not be left with the "unsaved changes" dialog.

- `SaveAndExit()` — save, wait, quit.
- `ExitWithoutSave()` — reset dirty (`MainActionHandler.IsUnSaved=false`), then `Application.Quit()`.
- `BackToModelSelect()` — return to the model select. The public `main_menu` wrapper requires
  explicit `discard=true` when unsaved edits exist.
- Plugin surface: `QuitClean()`, the `exit` command/tool (`mode` = `save`/`discard`), and
  `main_menu`. With unsaved changes `exit` requires an explicit mode; with a clean model the mode may
  be omitted. `exit save` uses only the existing in-place file, so a newly created model must be
  save-as'd first; it waits for the save to finish (with a timeout) before quitting. `discard` resets
  dirty and quits.

## Developer and debug surface

The raw line protocol additionally exposes commands not published over MCP. They are intended for
reverse-engineering and tooling (label overlays, i18n dumps, render-quality probes, the settings
dialog, memory probes, and raw full-window screenshots) and are documented in
[`internal-api.md`](internal-api.md). `ui_screenshot` is the one MCP developer surface and is gated by
`dev_tools=true`; the `icons` test exports preset previews keyed by `resourceName` for label tooling.
Raw `resourceName`/`itemId` stay on the developer surface (identifier parsing — `internal-api.md` §5).

## Implementation notes

- **Network:** both services bind only configured loopback endpoints (default
  `127.0.0.1:17891` and `127.0.0.1:17890`); non-loopback listener configuration is refused. The MCP
  handler additionally rejects non-loopback remote endpoints (`RemoteEndPoint` → `403`), and the raw TCP
  server applies the same loopback remote-endpoint check, as defence in depth. Host-header validation, exact-origin CORS, bearer authentication, and size/connection
  limits are applied before dispatch. Remote clients are not supported.
- **HTTP framing:** every MCP response is sent with an explicit `Content-Length` and
  `Connection: close` (`KeepAlive=false`). Otherwise the runtime uses `Transfer-Encoding: chunked`,
  whose terminator is not flushed under Wine on non-keep-alive connections — the client hangs,
  connections leak, and the listener stops accepting after roughly 140 sequential requests
  (covered by `protocol` → `sequential-300`).
- **Undo/redo** is exposed (`undo`/`redo`, with `can_undo`/`can_redo` on `state`) as one native
  history entry per call — see the texture-layer section for what that covers.
- `IsChecked` (`ColorViewModelBase`) toggles an overlay (`*_OverlayColorDisableFlag`); the UI has
  almost no explicit checkboxes, and it is not needed for the current surface.
