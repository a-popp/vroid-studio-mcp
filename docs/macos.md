# macOS: research status

macOS is **not a supported release target of this fork**. The notes below summarize upstream
reverse-engineering work for native Apple Silicon; they are retained as research context only. The
required BepInEx/Il2CppInterop stack is not part of standard BepInEx releases, is not bundled here,
and was not revalidated during this fork's Windows release hardening.

## Upstream research result

Upstream reported that VRoid Studio (Unity `6000.0.62f1`) could be brought up on native **arm64**
Apple Silicon using a separately maintained stack in `il2cpp-macos-reverse` (`tools/bepinex-arm64/`):

- a native arm64 BepInEx IL2CPP build loaded the plugin, applied Harmony patches, and started the
  command server (17890) and MCP listener (17891);
- interop generation used `Cpp2IL` plus `cpp2il-machofix`; managed interop was taken from the
  x86_64 slice because managed interop is architecture-independent;
- several runtime hooks were skipped on arm64 (`Class::GetDefaultFieldValue`,
  `MetadataCache::GetTypeInfoFromTypeDefinitionIndex`, and `GenericMethod::GetMethod`) because their
  target discovery was x86-specific. The plugin surface described upstream did not depend on them.

Those results should not be read as a current compatibility guarantee. Any future macOS port needs a
fresh build, fresh interop generation, and the full runtime harness on the exact editor build.

## Plugin invariant (macOS/arm64)

A managed exception **cannot** cross the native detour: coreclr goes into livelock
(`PAL_DispatchException`), and a bare Dobby detour crashes the process. Therefore the body of every
Harmony patch must be wrapped in `try/catch` and must not let an exception escape.

## Not relevant

- **Rosetta / x86_64.** Inline hooks (Dobby) did not work under Rosetta-AOT in the upstream research,
  so that platform was considered unsupported. Historical bring-up notes live in the separate
  `il2cpp-macos-reverse` repository, not in this fork.
