# Texture pipeline contract

How to build an external texture pipeline on top of the texture-layer API:
`VRoid layer export -> external image processing -> VRoid layer import`. This document is the
contract; nothing here is implemented inside the plugin beyond the tools themselves.

## The roundtrip guarantee

Validated live on VRoid Studio 2.14.0 (see `docs/texture-validation.md`):

- Exporting a raster layer produces a lossless RGBA PNG of the exact layer dimensions.
- Re-exporting an unmodified layer is **bit-identical** — the export path neither re-encodes nor
  resamples pixels.
- Importing a same-size PNG replaces the layer's pixels exactly; what you import is what a later
  export returns.
- All mutations are native history entries. `undo` after an import restores the previous pixels —
  visually exact (zero differing pixels in the validated capture).

Because the roundtrip is lossless, external tools can treat the PNG as the layer. There is no
hidden color-space conversion step: the PNG channels are the layer's linear byte values as the
editor composes them.

## Session-local identifiers

`transferable`, `image` and `node` ids are stable within one open-model session and are regenerated
when the model is reopened. The export sidecar (`<path>.json`) records them so a pipeline can match
an edited PNG back to its source layer **within the same session**. Across sessions the sidecar ids
are a hint, not an address: re-resolve through `texture_groups`/`texture_layers`, match by group
type and layer name, and treat a mismatch as a hard stop rather than writing to the wrong layer.
The validation harness exercises the stale-id error path: it tells the caller to refresh
`texture_layers`.

## Dimensions and layout

Layer sizes are powers of two, commonly 1024x1024 or 1024x2048 depending on the texture. Replace
mode requires exact dimensions; pipelines that generate at a different size must resample before
import or use `as_new_layer` (which accepts any size within the input limits but changes the layer
stack). Alpha is significant: empty layer regions are transparent, and blend modes compose layers
in order — `texture_layers` reports `blend_mode`, `opacity` and `visible` per layer.

## UV layout and the probe technique

The plugin does not currently expose UV maps or mesh correlation. The layout of VRoid textures is
the de-facto standard one (face textures front-and-center, clothing atlases roughly matching the
garment's panels), but a pipeline that needs precise correlation should establish it empirically:

1. Export the layer.
2. Import a probe: paint small saturated colored dots at known pixel coordinates on a copy,
   `as_new_layer=true` so the original is preserved underneath.
3. `camera frame` the region of interest, take a `screenshot`, and observe where the dots land on
   the model.
4. `undo` to drop the probe layer.

This costs one history entry and a few seconds per probe and needs no engine internals. Iterating a
few probes triangulates the UV region of interest (e.g. "chest panel of the Tops atlas"). A future
mesh/UV export surface would replace this technique; it is intentionally not reverse-engineered yet.

## Suggested external-tool contract (e.g. ComfyUI inpainting)

A generation/inpainting integration is deliberately **not** part of this plugin — it is a separate
concern implemented in the pipeline that drives this API. The intended contract:

```
1. inventory    texture_groups / texture_layers         (resolve group + layer, this session)
2. convert      texture_begin_edit                      (once per asset-backed group, undoable)
3. export       texture_export meta=true                (layer PNG + sidecar)
4. generate     external tool edits the PNG             (inpaint region, style transfer, ...)
                  - must output the SAME dimensions for replace mode
                  - must preserve alpha where the layer is transparent
5. import       texture_import as_new_layer=true        (keeps the original underneath)
6. inspect      camera frame + screenshot               (visual verification loop)
7. iterate      texture_set_layer visibility/opacity    (compare variants non-destructively)
                  undo / redo                           (safety net, exact)
8. consolidate  when satisfied: save                    (layers persist in the .vroid file)
```

Discipline that makes the loop safe:

- Always import generated output as a **new layer** until the result is final; the original stays
  intact underneath and `texture_set_layer visibility` A/B-compares variants without further
  history noise.
- Keep generated PNGs next to their `.json` sidecars; the sidecar is the join key back to the
  layer within the session.
- Never assume pixel-perfect alignment of generated content with UV seams without probing first
  (see above) — inpainting across a seam produces visible discontinuities that no amount of
  re-importing fixes.
- Generation is slow relative to the API; the texture commands themselves settle in seconds. Do
  not poll with screenshots while a mutation is applying (see `docs/quirks.md` — screenshot
  polling starves the rebuild); take frames once after each blocking call returns.

## What is deliberately out of scope

- Mesh/UV export, 3D projection painting, and any geometry correlation beyond the probe technique.
- ComfyUI (or any generator) workflow implementation inside the plugin.
- Batch texture operations across groups; each command addresses one layer of one image.
- Session-persistent layer addressing (the ids are the engine's; stable naming is the pipeline's
  job, matchable through layer `name` and group `type`).
