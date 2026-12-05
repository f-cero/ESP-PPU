# Shape body layout: what the reference file proved

`IOSYS_tohootomebayashi_loving-7DBD0.swf` is a known-good v7 file that renders in
the Flash 16 player. Our importer decoded 1 of its 574 shapes — so the fault is
the decoder, not the file. Confirmed layout facts from that file:

| field | finding |
|---|---|
| body head | `ShapeId` u16, then `RECT` — skipping the id gives bounds 480×360, the stage size |
| `RECT` | `NBits` u5 then 4 signed values; 65 bits for a 480×360 shape, so the style count is byte aligned at body+11 |
| `MATRIX` | bit packed; it must not align on entry (an align there shifts every gradient and bitmap fill) |
| `StateNewStyles` | legal mid-shape and present in 65 bodies; the inline style array must be parsed, not rejected |
| straight edge | `NumBits` u4+2 **before** `GeneralLineFlag`, then `VertLineFlag` |

Fixed so far: id handling, edge bounds (continuous with bounds, not aligned),
straight-edge bit order, matrix alignment, inline new styles. Decode went from
0 to 21 of 574; the remaining failures cascade from fill-style misalignment
(`fill type 1/110/85/128`), which points at a fill record still consuming the
wrong number of bits.

## Corrections from the audited spec (2026-12-04)

The first spec draft I worked from was wrong in three places that all cost real
decode rate; the audited revision corrected them and the fixes are in `83fc511`
and this commit:

* **MATRIX has one `NTranslateBits`.** I read a second count for TranslateY,
  desynchronising five bits at every translated matrix -- which is most
  fill-style matrices. The "exporter pad bits after bitmap fills" workaround I
  built on top of that (a 41/49/65-bit skip table, tuned per shape) was papering
  over the stray read. It is deleted; the corpus went 915 -> 1148 on the fix.
* **`FILLSTYLE` type is `UI8`.** The draft said `UI16` and then contradicted
  itself about morph fills. Reading 16 bits desynchronises the whole fill array.
* **A MoveTo writes an ABSOLUTE pen position.** The `MoveDelta` names are a spec
  wart. Parsing validity is unchanged either way (1149/1428 both), but geometry
  is not: treating it as a delta renders one shape blank and another at the wrong
  scale. Verified by A/B render.
* **LINESTYLE2 is `Width` first, then the 16 flag bits**, and the miter limit is
  one `FIXED8` (two bytes). I was consuming four. Same for a focal gradient's
  `FocalPoint` -- two bytes after the stops, not four.

Byte alignment is *not* implied after every MATRIX as the draft claimed: forcing
it changed nothing corpus-wide (893/1428 both ways). Matrices inside fill styles
sit in one continuous bit stream.

### Known gap: repeating bitmap fills

Ruffle's fill reader encodes the four bitmap fill types as two independent bits:

    is_smoothed: version >= 8 && (type & 0b10) == 0
    is_repeating: (type & 0b01) == 0

so 0x40/0x42 repeat and 0x41/0x43 clamp, and 0x42/0x43 disable smoothing. `preview.py`
and the future sampler currently ignore both bits and always clamp+smoothed. A tiled
background will therefore show one tile stretched over the whole shape instead of the
pattern. Not a parse bug -- the geometry is right -- but it is a rendering gap.

### NewStyles banking (spec edition 3)

Edition 3 states the rule: a NewStyles record **replaces** the active banks, later
indexes are 1-based into the new bank, and the record begins a new drawing layer.
`_records` already replaced the arrays and already dropped the open contour at any
style change, so the parser agreed with the new text before it was written.

Measured on the corpus (4 files, 1127 shape tags): 259 shapes carry 1428 NewStyles
records, and in 145 of them the replacement bank is *larger* than the one it replaces
-- the append-vs-replace question has a visible answer only if a later index reaches
into the old bank. It never does: 0 retained index exceeds the new bank, so this
corpus cannot distinguish replace from append. The claim rests on the document and on
Flash behaviour nobody here can execute, not on measurement.

What the corpus does settle: 15 NewStyles records carry no MoveTo, so treating the
record as a layer boundary strands no pen anywhere in these files.
