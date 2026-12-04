# The vector layer

PPU-16 renders tiles, sprites and affine layers by sampling. `vec.c` adds a
fourth kind: polygons filled by an edge sweep, into the same per-scanline span
the others write. Priority, windows, colour math and brightness apply to it
without special cases, because the compositor never learns it is different.

## Why it is shaped this way

A 16-bit console has no alpha channel and no per-pixel multiply. So:

* **All geometry work happens in `ppu16_vec_build()`**, once per frame: paths
  are transformed to screen space and bucketed by sub-scanline. The sweep is
  adds and comparisons.
* **Coverage is dithered, not blended.** Each pixel gets 0..16 sub-samples
  (4 sub-scanlines × 4 sub-columns); it lights up when that count beats a
  4×4 Bayer threshold. Anti-aliased edges, no multiply, and the result looks
  like the rest of the console instead of like a modern UI.
* **Curves never reach the device.** Flattening happens in the host tools, so
  the firmware has no Bezier code and no float.

## Two ways in

| Input | Tool | Notes |
|---|---|---|
| SVG | `tools/vec/svg2ppv.py` | path/rect/circle/ellipse/polygon, transforms, gradients, strokes |
| SWF (Flash) | `tools/swf/swf2rom.py` | shapes, sprites, timeline, fills; ActionScript is reported, not executed |

Both emit `.ppv` (container documented in `include/ppu16/ppv.h`) and
`ppv_render` turns one into a PPM so the result can be looked at before it goes
anywhere near a panel.

## Flash import

`swf2rom movie.swf -o rom/` walks the tag stream, converts every shape into
flattened contours, bakes one `.ppv` per movie frame, and writes:

```
rom/cart.json          engine: vector, modules: display.ppu16 + ppu.vector
rom/src/main.c         boots straight into the scene
rom/assets/scene.ppv   frame 0
rom/assets/frames/     the rest of the timeline
rom/report.json        what was compiled, what was not
```

The honest boundary: **ActionScript is not translated.** Every `DoAction` and
`DoInitAction` is counted by opcode into `report.json`, and the tool prints the
summary. A game whose logic lives in AS needs that logic re-authored against
the engine API — the art, layout and animation come across, the code does not.
Bitmaps, fonts and sounds are likewise reported rather than half-converted.

## .ppv

64-byte header (magic `PPV1`, counts, offsets, view matrix, priority), then
styles (56 B), paths (16 B), per-path matrices (24 B) and the point arrays.
All little-endian, all 4-byte aligned, so the loader binds pointers into the
blob instead of copying. `ppu16_ppv_decode()` validates every offset and count
— a corrupt cartridge is rejected before it becomes a pointer.

## Cost

One vector layer, 96 paths, 512 edges, 64 active edges. `vedge_n` after a
render is the number the build produced, which is the thing to watch: edges,
not paths, are the wall. Nothing here has been measured on target yet — the
numbers in `docs/performance.md` still govern, and a vector layer's frame cost
has to be measured per scene before it is quoted.
