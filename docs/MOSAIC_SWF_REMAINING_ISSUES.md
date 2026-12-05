# MOSAIC — SWF path: remaining issues

Status of `f-cero/ESP-PPU` @ `main`. Written 2026-12-04 for a fresh agent.
Every number below was measured in the session that wrote this file; the
reproduction command for each is given so you can re-derive it before trusting it.

Read `docs/swf-shape-notes.md` and `MOSAIC_SWF_HANDOFF.md` first — this file only
covers what is still broken.

---

## 0. What changed in the session before this one

| item | before | after |
|---|---|---|
| `swf2rom` on the game | crashed, 0 frames written | 3 frames written, 17,840 B each |
| game contours with a resolved fill | unmeasured | **748 / 753** in frame 1 |
| vector render of the result | untested | **blank, 0 edges** |

The crash was `build_frame()` reading `fill['stops']` for every non-solid fill.
Bitmap fills have no stops, and frame 1 contains 286 of them, so the importer died
on the first frame. Fixed by branching on `fill['t']` and skipping bitmap fills
(they cannot be expressed in `.ppv` — see §2).

**The frames/contours/edges table is the important part: the pipeline is not
blocked on parsing. It is blocked on placement.** Details in §1.

Reproduce:

    python3 tools/swf/swf2rom.py /path/sk2.swf -o /tmp/r_game --max-frames 3
    gcc -O2 -I include examples/host/ppv_render.c src/*.c -o /tmp/pr -lm
    /tmp/pr /tmp/r_game/assets/scene.ppv /tmp/g.ppm 600 450 0x0000

---

## 1. BLOCKER — the top-level display list is made of sprites, and sprites are not inlined

**Symptom.** The emitted `.ppv` decodes (96 paths, 95 styles) and `ppu16_vec_build()`
returns **0 usable edges**; the render is a single flat colour.

**Measured, not guessed.** Resolving every path through `view × path.xform`:

    paths 96   on-canvas 0   off-canvas 96
    path 0   x  885..1000   y -1751..-1434
    path 1   x  928.. 993   y -1428..-1376
    path 2   x  737..1024   y -1954..-1428
    scene y range: -2604 .. -206      (canvas is 0..180)
    style kinds in the file: {solid: 95}

The matrices are *correct* — frame 1 of `sk2.swf` places `char 2` at
`(1,0,0,1,0,0)` and `char 6` at `(1.333,0,0,1.333,457,415)`, translations already in
pixels. `view` is a correct 0.4 fit (26214 in 16.16). The error is that a shape's
*local* coordinate frame is arbitrary — `sk2` defines shapes at coordinates like
`y = -1700 px` — and it is the **sprite** that contains them which supplies the
offset. `build_frame()` only draws shapes reachable as `movie['shapes'][depth.char]`;
anything whose `char` is a sprite id is silently skipped, and any shape that happens
to sit at top level is drawn at its raw local coordinates, off-stage.

**Why this was not caught earlier.** `tools/swf/preview.py` renders contours in
*normalised local space* (it auto-fits each shape to the panel). That is a decoder
check, and a good one — it is why the delivered `game-art.png` looked like finished
artwork — but it never applies placement, so it cannot see this class of bug. The two
renderers were answering different questions.

**Fix (this is the whole job, do it first).**
1. Recursive timeline flatten. Walk `place`, compose `parent_matrix × place_matrix`
   from the root down into sprites, cap recursion (8 is ample) and keep a visited set
   against looped sprite graphs.
2. **Simulate the display list, per frame — not per PlaceObject.** A SWF timeline is
   stateful, and the reporter of this doc was right that a naive flatten produces
   stale or missing sprites from frame 2 onward while looking perfect at
   `--max-frames 3`. Measured on `sk2.swf`: **3074 `PlaceObject2` (tag 26), of which
   311 are modify records (Move flag set, no character id), 2095 `RemoveObject2`
   (tag 28), 76 `DefineSprite`**. So the loop must be:

   ```
   for each ShowFrame:
       apply every tag of that frame in order:
         PlaceObject2 with char  -> set depth (replace)
         PlaceObject2 (no char)  -> MODIFY: merge matrix/cxform/ratio onto the
                                    resident record, keep its character
         RemoveObject2 (28)      -> delete depth
         RemoveObject (5)        -> delete depth  (v1: char u16 then depth u16)
         PlaceObject (4)         -> v1, no flags byte, matrix always present
       snapshot: for each depth, emit instance with composed matrix
   ```

   A modify over a depth that was never placed is malformed — log and skip, never
   crash. Corollary for `parse_place()`: `0x01` is the Move flag and must be kept;
   `0x40` is **ClipDepth**, not ratio (`0x10` is ratio, and `0x80` is clip *actions*
   — do not let the two `clip` keys collide, which is a bug I introduced and fixed
   while writing this section).
3. Emit one `ppv` path per *placed instance*, not per shape. Point arrays may be
   shared (two instances, two `xform` entries) — `write_ppv` already dedupes matrices
   by identity, extend that to points.
4. Give `preview.py` a `--placed` mode that composites at true stage coordinates and
   auto-fits the *canvas*, not each shape. Keep the normalised mode as `--check`.
   Then the two renderers agree by construction.
5. Only after that re-measure: on-canvas paths must be > 0, and the y range must
   intersect 0..180.

**Acceptance test.** Frame 1 renders recognisably (compare with Ruffle's render of the
same frame); `ppu16_vec_build()` returns > 0; no path's bounding box lies entirely
outside the canvas unless its placement says it should.

**Not present in this corpus:** `PlaceObject` v1 (tag 4), `RemoveObject` v1 (tag 5)
and `PlaceObject3` (tag 70) are all 0 in `sk2` — implemented above defensively, but
tag 70 is *not* implemented and should be treated as unsupported until a file needs it.

**Expected scale of change.** ~150 lines in `swf2rom.py` (`analyse` + `build_frame`),
~30 in `preview.py`. No engine change.

---


### §1 status after first implementation attempt (measured)

The flatten is in and sprite inlining runs. Progress on the render:

| metric | before | after |
|---|---|---|
| edges built | 0 | **512** |
| colours in frame | 1 | 5 |
| canvas coverage | 0% | **0.3%** |
| what is visible | nothing | a cropped face fragment, upper-left |

So placement now resolves *something*, but framing is still wrong and this is not
yet a picture. Two concrete leads, both measured:

1. **Content bbox is 611x743 on a 600x450 stage** (`-4,0 .. 607,743`). Roughly
   stage-sized in x, 65% too tall in y. Suspect either a residual twips/20 error on
   one axis or sprite matrices composing with the wrong b/d/c order somewhere.
2. **The 96-path cap truncates.** `flatten()` returns more instances than the cap,
   and truncation follows depth order, so the visible sliver is not representative.

Next step is not more docs: dump the per-instance bbox list, sort by area, and
compare the top 10 against Ruffle's frame-1 render.


### §1 status: edge-cap saturation was the real blocker (measured)

Raising `PPU16_MAX_VEC_EDGES` from 512 to 16384 changed the render completely:

| metric | capped (512) | uncapped |
|---|---|---|
| paths emitted | 96 | **576** |
| edges built | 512 (= cap exactly) | **4841** |
| colours | 5 | **40** |
| coverage | 0.3% | **2.1%** |
| visible | sliver | **a shaded anime character, upper-left** |

`add_edge()` returns early once `vedge_n >= vedge_cap`, so the first background
polygons consumed the entire budget and every substantive path was dropped. With 96
paths and exactly 512 edges, the cap was saturated, not merely near.

Guards added to `vec.h` (`#ifndef`) so host builds can override; defaults unchanged.

**Still open:** the character is cropped into the upper-left ~10-15%. Content bbox is
611x743 on a 600x450 canvas, dominated by two background shapes (area ~283k each)
that are themselves unfilled/invisible. Either the auto-fit view translation is not
reaching the sampler, or the bbox is measured over instances that are not the ones
drawn. Next: log the computed `view.e/f` against where the character lands.

## 2. Texture fills cannot be expressed in `.ppv` (design ready, not implemented)

The game's art is mostly bitmap fills: frame 1 has **286 bitmap fills of 753
contours** (698 solid, 4 linear, 9 radial). `.ppv` styles carry `color u16` + a
16-entry ramp and nothing else, so even a perfect parser and edge builder would draw
flat colour.

**Do not invent a sampler.** The engine already has one:
`sample_map()` in `src/affine.c` (mip chain, palette, wrap-mask/clamp) plus
`palette_for()`. A textured vector fill needs exactly a per-pixel UV walk, which is
two adds — the same shape as the existing ramp branch, and it keeps the
no-per-pixel-multiply rule.

### 2.1 Wire format — fits in the existing 56-byte style record

`PPU16_VF_TEX = 2`. The ramp block is only meaningful for `PPU16_VF_RAMP`, so
overload it:

| offset | size | field |
|---|---|---|
| 0 | u8 | kind = 2 |
| 1 | u8 | rule |
| 2 | u8 | flags |
| 4 | u16 | unused (0) |
| 8 | u16 | **texture slot** (index into the scene's bound bank) |
| 12 | 6×i32 | **uv matrix**, 16.16, screen px → texel |
| 36 | 4 | pad |
| 40 | 3×i32 | unused (0) |
| 52 | 4 | pad |

Bump the container to `.ppv` version 2 only if you want old loaders to reject files
that contain kind 2; otherwise `kind` alone is enough and the header stays 64 bytes.

### 2.2 Engine changes (small, all in existing patterns)

- `include/ppu16/vec.h`: add `PPU16_VF_TEX`; add to `ppu16_vec_style_t`
  `const ppu16_affine_t *tex;` and `ppu16_mat6_t uv;`.
- `src/affine.c` + `affine.h`: export
  `uint16_t ppu16_affine_texel(const ppu16_affine_t *L, uint8_t lod, int32_t u, int32_t v)`
  as a two-line wrapper over `sample_map()` + `palette_for()`. One sampler, no fork.
- `src/vec.c` `fill_seg()`: add the TEX branch next to the RAMP branch —
  `u = u0 + du*px0; v = v0 + dv*px0;` then per pixel `u += du; v += dv;
  span_color[x] = ppu16_affine_texel(...)`. Reuse the existing Bayer coverage path
  unchanged; coverage still gates whether the pixel is written.
- `src/ppv.c`: read slot @8 and the uv matrix @12 for kind 2; bind
  `st->tex = tex_bank[slot]`. Textures are **not** in the `.ppv` — mip pointers and
  palettes are run-time addresses. Add `ppu16_ppv_bind_tex(scene, bank, n)` and store
  `slot_count` in a free header field (38..39).
- `examples/host/ppv_render.c`: load the texture bank, call bind, then render.

### 2.3 Host pipeline

- `bitmap.py` already yields RGBA per tag (174/174 decode on `sk2`), reuse it.
- Quantise to 8bpp + one 256-entry RGB565 palette per texture (`PIL .quantize(256)`
  is the existing wheel; do not write a quantiser). Downscale to ≤64×64 or ≤128×128
  and record the choice — see the budget note.
- Build the uv matrix as **`F ∘ (view × place)⁻¹`**, where `F` is the fill matrix
  exactly as `_fill()` stores it: screen pixel → shape local → bitmap pixel.
  `F` is NOT inverted. `_fill()` keeps the raw SWF matrix (`'matrix': m`) and
  `preview.py` inverts it at sample time (`det`, `a=gy/det`, …), which is why the
  delivered previews look right — so inverting `F` again during bake would mirror and
  smear every texture. Only `(view × place)` is inverted.
  *Was wrong in the first revision of this doc as `fill_matrix⁻¹ ∘ (view × place)⁻¹`.
  Every texture would have come out mirrored; a symmetric checkerboard hides that, so
  the acceptance test must use an asymmetric marker.*
- Twips: the fill matrix's translate terms (`e,f`) are in twips, the linear terms
  (`a,b,c,d`) are unitless. Divide `e,f` by 20 before baking; do not divide the
  linear terms (note `preview.py` divides all six — it survives because it also
  auto-fits, do not copy that).
- Emit the bank as a C array or a `.tex` blob; document which.

### 2.4 Budget warning

96 paths/frame at 17,840 B → 1357 frames ≈ 24 MB. That does not fit any target in
this repo. Before textures, decide the frame strategy: keep `--max-frames`
(streaming), or drop to keyframes + `logic.c` hooks. This decision changes what the
texture bank must hold, so make it first.

### 2.5 Acceptance test

A single textured quad in a hand-written `.ppv` must render the bitmap's pixels, with
and without wrap, at 2 zoom levels; then frame 1 of `sk2` must show texture where
`preview.py --placed` shows texture. Compare images, not counts.

Use a texture with an **asymmetric marker** (an "F", an arrow, a numbered corner) —
a checkerboard or any symmetric pattern cannot distinguish `F` from `F⁻¹`, which is
the exact bug this step is guarding against.

---

## 3. 200 game shapes fail to parse

`sk2.swf` 240/440 shape tags, corpus 1149/1428. Clusters in shapes with many small
bitmap-filled pieces. Unresolved; no failure classification yet.

**Next step.** Instrument `parse_shape` to bucket failures by (tag type, offset in
shape record, last OK state, **and the fill/line style context in scope when the
desync happens**). The context bucketing is not optional: frame 1 carries 286 bitmap
fills, so a failure that only occurs inside a `LINESTYLE2`-embedded `FILLSTYLE`
(gradient or bitmap stroke fills) would be invisible in a pure per-offset histogram —
it would look like random desync at many offsets instead of one bug in one code path.
Print the first 32 bytes around the desync. Do not tune skip tables — the 41/49/65-bit table was a symptom of the shared
`NTranslateBits` bug and is deleted; do not bring it back.

**Note on the metric.** Per-tag counts are not per-contour. Frame 1 resolves
748/753 contours while only 240/440 tags parse, so tag count overstates the damage.
Report both.

---

## 4. Known gaps, unimportant until §1 is fixed

1. **Morph shapes** (`DefineMorphShape`, tags 46/84): not parsed; morph focal-point
   storage unverified.
2. **Gradient `InterpolationMode` 2–3** (linear/radial RGB): parsed as stops only;
   the mode bits are ignored.
3. **`DefineShape1` (tag 2) plus NewStyles**: tolerated, not verified.
4. **Repeating vs clamped bitmap fills**: SWF bits 0x40/0x42 repeat, 0x41/0x43 clamp,
   0x42/0x43 unsmoothed. The engine clamps and smooths everything. Recorded in
   `docs/swf-shape-notes.md`; matters only once §2 lands.
5. **NewStyles banking** — **settled; the earlier "asserted, not demonstrated" caveat
   was too weak.** Ruffle's renderer, not just its reader, implements replace:

   ```rust
   if let Some(styles) = &style_change.new_styles {
       // A new style list is also used to indicate a new drawing layer.
       self.flush_layer();
       self.fill_styles = &styles.fill_styles;
       self.fills.resize_with(self.fill_styles.len(), PendingPath::new);
       num_fill_styles = self.fill_styles.len() as u32;
   }
   // later: self.fill_style1.style_id = if new_style_id <= num_fill_styles { … } else { 0 }
   ```

   So: banks are replaced, `num_fill_styles` is reset to the new length, indices are
   validated against the new bank, and the record opens a new drawing layer. This is
   rendering semantics, i.e. exactly the question my corpus could not answer
   (`MOSAIC_SWF_HANDOFF.md` §11 shows 0 retained indexes exceed the new bank, which is
   why no file here can discriminate — Ruffle's code is the answer, the corpus was
   just silent).

   **Also worth taking from the same file:** `flush_layer()` emits fills in
   *style-id order*, then strokes on top within the layer. That is z-order ground
   truth for the inlining work in §1 too.

---

## 5. Behaviour / device side, untouched by the above

- `tools/swf/as2.py` translates all 248 DoAction blocks, 0 rejected, 1,925-line
  `logic.c`, clean under `-std=c99 -Wall -Wextra -Werror`. It has never been executed
  against a real timeline — no emulator, no device. Wire `swf_on_frame` to the frame
  bank selector and test on the first hardware that exists.
- Vector layer cost per frame (`vedge_n`, span writes) is unmeasured on device. The
  host renderer is not a proxy for cycle cost.

---

## 6. Environment constraints for whoever picks this up

No cargo/rustc/cmake/mingw/SDL2/ESP-IDF/serial in this sandbox. Ruffle sources are
readable at `/tmp/rf/src/ruffle-master/swf/src/` (ground truth for parsing).

**Renderer paths — the earlier "all 404" note was wrong.** These fetch 200 on master
and are ground truth for style banking, path linking and z-order:

| path | what it answers |
|---|---|
| `render/src/shape_utils.rs` | `ShapeConverter::into_commands` — NewStyles banking, fill-0 flip, layer flush, style-id draw order |
| `render/src/tessellator.rs` | how paths become triangles (lyon) |
| `swf/src/shapes/read.rs` | binary layout, shape records |
| `swf/src/types/matrix.rs` | matrix semantics |

`curl -s -o /dev/null -w "%{http_code}" https://raw.githubusercontent.com/ruffle-rs/ruffle/master/render/src/shape_utils.rs` → `200`. `npm swf-parser` works at `/tmp/np`. gcc 13.3,
node 22, PIL, ImageMagick, cairosvg available.

Corpus (all known-good, unprotected):

| file | md5 | notes |
|---|---|---|
| `ref.swf` | `bbd201feaa780f589bc166b55612f6f8` | CWS v7, 574 shapes, 3648 frames |
| `sk2.swf` | `57ac1f60b1ce3c69d35d54eb11439a26` | CWS v10, 440 shapes, 1357 frames, the target |
| `big.swf` | — | CWS v27, 28 shapes, bitmap/video |
| `small.swf` | — | FWS v41, AS3, 386 shapes, 0 bitmap tags |

---

## 7. Order of work

1. §1 sprite inlining + `preview.py --placed`. Nothing else can be validated before it.
2. Re-measure on-canvas paths and the per-frame byte cost; pick the frame strategy (§2.4).
3. §2 texture kind, engine wrapper, host bank. Acceptance test §2.5.
4. §3 shape failures, with failure classification.
5. §4/§5 in whatever order the target game needs.
