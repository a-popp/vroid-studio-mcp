# Texture tools — validation evidence

Validation of the texture-layer API (`texture_groups`/`texture_layers`/`texture_begin_edit`/
`texture_export`/`texture_import`/`texture_recolor`/`texture_set_layer`), native `undo`/`redo`,
`body_height` and `set_params`, performed live against VRoid Studio 2.14.0 on Windows with the
hardened fork. Two independent layers of evidence exist: the interactive validation recorded here,
and the repeatable `textures` suite of the external harness (`tools/api-tests/api_tests.py`), which
passes 49/49 checks and re-proves the core claims on every run.

## Harness coverage (repeatable)

`python tools/api-tests/api_tests.py --model <model.vroid> --suite textures` proves, in order:

- group inventory is non-empty (34 groups on the test model) and includes both skin types;
- preset clothing starts asset-backed (`images: []`) and `texture_begin_edit` converts it;
- export dimensions, meta sidecar presence/keys, overwrite refusal, `.png` enforcement;
- re-export of an unmodified layer is bit-identical;
- import of a modified PNG applies and changes the rendered preview (screenshot hashes);
- dimension mismatch on replace is rejected (`size ... differs from layer`), nothing applied;
- a stale layer node id errors with the actionable `refresh texture_layers` message;
- import as a new layer increments the layer count exactly by one;
- undo removes the newest layer first, then reverses the import — undone vs original pixels
  differ in 0.00000 of the capture;
- redo re-applies both; `state.can_undo`/`can_redo` track the history position;
- `texture_recolor` reports real pixel counts (356,284 opaque pixels on the test layer);
- `texture_set_layer visibility` toggles the rendered preview;
- face skin prepare creates exactly one image with the `Original skin` layer, reports
  `already_prepared:false` on first use, and undoing the prepare returns skin to its
  asset-backed state (zero images);
- `texture_set_layer` `name` and `opacity` apply and read back exactly, and a no-op change is
  reported as such;
- `overwrite=true` permits re-export over an existing file, while the default still refuses;
- a malformed group id passed to `texture_begin_edit` errors cleanly;
- export, recolor and set-layer against an unprepared (asset-backed) group error without
  mutating state — the group is verified still asset-backed afterwards;
- body skin prepare mirrors face skin exactly: one image, `already_prepared:false` then `true`
  on repeat (a true no-op adding no history entry), undo returning to zero images;
- `body_height` returns a plausible value with a `cm` label;
- `set_params` rejects a batch containing one bad selector without touching any parameter
  (`no parameter setters called`), rejects duplicate selectors, applies a valid batch
  (`count:2`), and reads back the exact applied values.

## Interactive validation (recorded during implementation)

### Clothing roundtrip

- `texture_begin_edit` on a preset Bottoms group reported 2 transferables; the layer inventory
  afterwards carried node ids, names, opacity, visibility and blend modes.
- A 1024x2048 layer exported as PNG; a pixel-identical re-export was confirmed byte-for-byte
  (max channel diff 0, mean diff 0).
- A modified PNG imported as a new layer changed the visible model: crop comparison baseline vs
  imported differed exactly in the expected torso region (y 933–1416, x 1055–1351 of the capture,
  76,217 differing pixels). Baseline vs undone was exactly identical (0 differing pixels) — visual
  undo restoration, not just data-level.
- `texture_recolor` in multiply mode over the 1024x2048 layer reported 841,976 opaque pixels.

### Skin (face and body)

- Stock skin is asset-backed: `texture_layers` on FaceSkin/BodySkin lists one transferable with
  empty `images`, and the generic clothing conversion executes on skin without effect (the command
  returns success but no editable image appears). This is why the skin prepare flow exists.
- The prepare flow resolves the skin texture through the texture editor's own category metadata
  (`s_category2TextureInfo`), validates the one-group/one-image invariants before mutating, and
  converts through `BeginAdvancedEditCommand` with the `Original skin` layer. Both face and body
  validated: prepare -> exactly one editable image -> undo -> back to asset-backed (zero images)
  -> redo -> prepared again.
- Skin layers then roundtrip through the generic tools unchanged (1024x1024 RGBA export, replace
  import, new-layer import named `Layer`, undo/redo across the whole chain including the prepare
  itself).

### Updater-hold experiment (negative result, documented honestly)

`set_params` attempts the mcjo79-style updater hold (disable `VRoidCoreModelUpdater` while the
batch applies, so the engine coalesces N changes into one rebuild). On VRoid Studio 2.14.0 this
never engages: `VRoid.Studio.View.VRoidCoreModelUpdater` derives from the Mux UI framework's
`Behaviour`1`/`Component`1` chain, not from `UnityEngine.MonoBehaviour`, so no Unity scene query
can find an instance to disable. The 2.17.x lineage mcjo79 targets apparently exposes it as a
Unity object. Consequences:

- `native_rebuilds_suppressed` is always `false` on 2.14.0 — reported honestly in every result.
- The batch is still correct and useful: validate-first means a malformed batch touches nothing,
  and one settle wait covers the whole batch. Each change still costs its own native rebuild,
  so very large batches are slower than the theoretical coalesced ideal.
- The hold scope contains no yields, so even if a future runtime does expose the updater, an
  abandoned coroutine can never leave it disabled.

### Height and hair warnings

- `body_height` reads the editor's own `BodyHeightViewModel`: `{value: 159.82…, label: "159.8cm",
  unit_label: "cm"}`, tracking the model as body parameters change.
- Setting the global `Hairstyle/Main` colour carries the warning that it overrides per-material
  hair colours across non-Base hair. The per-tab Base Hair colour correctly carries no warning.

## Known limitations observed during validation

- Error messages for stale layer ids embed the engine's IL2CPP stack trace after the actionable
  message. Noisy but harmless; the actionable prefix is what clients should match on.
- Repeated `begin_edit` differs by group kind: on clothing each repeat adds a history entry with
  no further effect, exactly like the editor's own conversion flow; on already-prepared skin it
  is a true no-op (`already_prepared:true`) that executes no command and adds no history entry.
- Height values are read-only; no setter exists because the editor itself derives height from the
  skeleton proportions rather than storing it as an independent value.
