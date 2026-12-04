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
