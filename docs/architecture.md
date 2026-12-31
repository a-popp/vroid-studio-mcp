# Plugin architecture

The plugin is split by responsibility. `Plugin` is a plain (not `partial`) entry class: the entry
point and wiring. Domain layers are standalone static classes (`Runtime/`, `Interop/Hooks`,
`Editor/`, `Commands/`, `MCP/`, `Tests/`), each in its own file. This keeps state and helpers
grouped, without dumping everything into one class.

## Tree

```
plugin/VroidStudioMcp/
  Plugin.cs                 // entry: Load(), patch registration, wiring, OnTick (once per frame)
  VroidTicker.cs            // MonoBehaviour → main thread → OnTick
  MiniJson.cs
  Runtime/
    Interop.cs              // Get/Set/Invoke/Enumerate/RealObj/RealType/TypeName/... (Il2Cpp)
    VroidState.cs           // captured VM/camera + readiness flags (_modelReady/_modelUpdating/_inEdit)
    Signals.cs              // Arm/Ready/Version — rebuild and model readiness signal
    CustomItemSignals.cs    // registry Save/Notify versions (import/export/rename completion)
    Registries.cs           // Selectors, ColorRegistry, Utf8
    Logging.cs              // WriteJson, TransferableGroupDisplayName
    DialogTrace.cs          // debug trace of every engine dialog (un-intercepted windows → dialog_trace.log)
    PresetLabels.cs         // overlay of preset labels (labels/*.json → resourceName→label)
    ServerSettings.cs       // config of loopback addresses/auth/limits/flags + live restart
    RenderQuality.cs        // preview RT recreation for MSAA/SSAA/aniso settings
    WindowBackground.cs     // minimized-window vsync/frame-rate workaround
    BuildInfo.cs            // canonical plugin version constant
    WinePaths.cs            // host↔app path translation (Wine)
    InteropLogFilter.cs     // log filter for Il2CppInterop ("Failed to init ... backend")
    Perf.cs, PluginLog.cs, NullablePolyfill.cs
  Interop/
    Hooks.cs                // Targets + patches + all static postfix/prefix (+ Patch* helpers)
  Editor/                   // facade of the private API (the only layer that knows internal types)
    Sections.cs             // section switching (EditMode)
    Categories.cs           // tabs, search, counters
    Presets.cs              // preset selection/reset, preset display name, custom-item (Custom tab) list
    CustomItems.cs          // custom-item import/export (*.vroidcustomitem) + import-dialog answer
    Parameters.cs           // ParamRef + assembly/serialization of category parameters and colors (enter payload)
    ParamCodec.cs           // color/numbers: Hex/TryParseColor/TryParseFinite/TryDbl/SafeNum
    Colors.cs               // color registry, universal setter
    Camera.cs               // AvatarCameraPosition + region and angle presets (frame)
    Screenshot.cs           // 3D-viewport RT (NormalLayerCamera), PNG, ShotHash
    Thumbnails.cs           // engine thumbnail/preset-preview capture helpers
    Files.cs                // Open/Save/QuitClean + dirty flag/current model path
    NativeCommands.cs       // reflection construction/execution of engine history commands (undoable)
    TextureLayers.cs        // texture group/layer inventory, begin-edit dispatch, export/import/recolor
    SkinTextures.cs         // face/body skin prepare flow (asset-backed -> editable 'Original skin')
    Catalog.cs              // catalog dumps (dump_artifacts)
    MessagesI18n.cs         // overlay for engine string substitution + message table dump
    SettingsUi.cs           // injection of the MCP section into the standard settings dialog
    Icons.cs                // preset previews, texture conversion to PNG
  Commands/
    CommandServer.cs        // authenticated loopback TCP command socket, main-thread queue + response
    CommandDispatcher.cs    // thin router: queue, watchdog, method→handler registry, Test* hooks
    CommandUtil.cs          // common helpers: WaitUntil/Pause/Settle/Arg/ResolveSection/EnterSection
    ArgParse.cs             // strict shared argument parsing (int/float/bool flags/choices + errors)
    CoroutineDriver.cs      // drives a managed iterator (one step per frame), shared by server/tests
    Handlers/               // one file per domain; each command is a static method Context→IEnumerator
      SessionHandlers.cs    // state/open/create/save/exit/main_menu/test
      CategoryHandlers.cs   // categories/enter (+ auto-framing of the camera)
      PresetHandlers.cs     // presets/presets_full/select_preset/preset_preview_*
      CustomItemHandlers.cs // import_custom_preset/export_custom_preset
      ParamHandlers.cs      // set_param/set_params (validate-first batch)
      BodyHandlers.cs       // body_height
      HistoryHandlers.cs    // undo/redo
      TextureHandlers.cs    // texture_groups/layers/begin_edit/export/import/recolor/set_layer
      CameraHandlers.cs     // camera
      RenderHandlers.cs     // renderprobe/rendermaasa/renderscale developer probes
      ScreenshotHandlers.cs // screenshot/ui_screenshot
      LabelHandlers.cs      // labels/label_set
      I18nHandlers.cs       // i18ndump/i18nreload/i18nlang
      SettingsHandlers.cs   // settingsprobe/dump/state/toggle/edit
      DebugHandlers.cs      // hook/unhook/hooks (runtime method logger)
  MCP/
    McpHost.cs              // authenticated loopback Streamable HTTP JSON-RPC (127.0.0.1:17891/mcp/)
  Tests/                    // one file per test; they call Editor + the shared harness
    VroidTest.cs            // base: Open/SwitchSection/EnterCategory/WaitUntil/Pause/Settle/Shot/Report
    TestRunner.cs           // drives the test iterator (one step per frame), name→factory registry
    TestSupport.cs          // test-only helpers over internal VMs (not part of the production Editor facade)
    SelfTest, ScopeTest, CatTest, CatWalk, PresetTest, PresetWalk, ParamWalk, ColorTests,
    BaseHairTest, EyeTest, CameraTests, IconTest, ExitTest, LabelTest, CreateTest, PreviewTest,
    RenderChangeTest, SidebarTest, ThumbnailDirectTest, CustomItemTest, CustomCollectionTest, ArgParseTest,
    EnumerationTest, ...
```

## Principles

- **Layers.** `Editor/` knows nothing about tests; tests call `Editor/` and the shared harness.
  `Interop/` attaches hooks and registers objects/signals (without domain logic), but its
  static callbacks write captured state into `Runtime/` (`VroidState`, `Colors`).
- **State.** Shared static fields are grouped in `Runtime/` (`Registries`/`VroidState`/
  `Signals`) and in test fields (inherited from `VroidTest`).
- **Synchronization.** Any change in the engine is accompanied by a signal
  (`Signals.Version` = `UpdateSelectedPresets` + model updates). Tests/commands call
  `Signals.Arm()` before mutation and wait for `Signals.Ready(...)`, and only then take a frame —
  otherwise the async rebuild is "choked".
- **Frame.** `OnTick` is called from several `Update` hooks, so it is protected by a guard on
  `Time.frameCount`: the coroutine driver steps exactly once per frame.
- **Exit.** `QuitClean()` resets the dirty flag (`MainActionHandler.IsUnSaved`) and exits without
  the Unsaved dialog. Public lifecycle commands add policy around that low-level primitive: save-as
  is constrained to `.vroid`, replacing another existing file requires `overwrite=true`, leaving a
  dirty session requires explicit `discard=true`, and `exit save` requires an existing in-place file.
- **Transport security.** `ServerSettings` owns loopback-only listener configuration, the generated
  machine-local bearer credential, exact browser-origin policy, body/line size limits, and connection
  limits. `McpHost` enforces Host, Origin/CORS, bearer auth, and HTTP limits before JSON-RPC parsing;
  `CommandServer` requires an `auth` handshake before command dispatch. The token is never logged or
  returned by APIs. Security checks are intentionally outside the main-thread command queue so they
  cannot be bypassed or delayed by editor work.

## Tests

Tests are linear coroutines (their own driver, without Unity coroutines: `StartCoroutine` waits
for the Il2Cpp enumerator). A test describes a sequence, the runner steps it one frame at a time on
the main thread, and the test itself decides whether to leave the app open or explicitly quit.

```csharp
public sealed class ExampleRenderTest : VroidTest
{
    protected override IEnumerator Run()
    {
        yield return Open();
        var enter = CommandDispatcher.TestContext("enter", "Face", "Face Sets", "keep");
        yield return CommandDispatcher.TestEnter(enter);
        yield return StableShot();
        var before = Stable;

        var set = CommandDispatcher.TestContext(
            "set_param", "Face", "Face Sets", "Face/Face Sets/Eye Size X", "1.0");
        yield return CommandDispatcher.TestSetParam(set);
        yield return StableShot();
        Report("example-render", set.Error == null && Stable != before, set.Error);
    }
}
```

## How to add

- New internal API → a method in `Editor/<domain>.cs` (return simple values/DTOs).
- New test → a class `Tests/<Name>.cs : VroidTest` + registration in `TestRunner.Factories`
  (run: `test <name> <path>` via TCP).
- New external command → a handler method in `Commands/Handlers/<domain>Handlers.cs` (calls the `Editor` API)
  + a `name → methods` entry in `CommandDispatcher.BuildHandlers`.
- Do not patch anything in hot getters (see `docs/quirks.md`).
