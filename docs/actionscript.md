# ActionScript translation

`swf2rom` imports art, `as2.py` imports behaviour. A Flash game without its
scripts is a slideshow, so the importer translates the subset that changes what
the player sees or what the game remembers, and reports the rest per block.

```sh
python3 tools/swf/swf2rom.py game.swf -o rom
python3 tools/swf/as2.py     game.swf -o rom/src/logic.c
```

## What is translated

| Flash | Becomes |
|---|---|
| `gotoAndStop(n)` / `gotoAndPlay(n)` / `stop()` / `play()` / `nextFrame()` | `ms_goto(n, play)` — the frame bank already exists in `assets/frames/` |
| `var score = 0` (timeline variable) | file-scope `msv` in `logic.c`, so state survives the frame |
| `[...]` array literals | `ms_arr(n, (const msv[]){...})` |
| `a + b`, `-`, `*`, `/`, `%`, comparisons, `&&`, `\|\|`, `!` | `ms_add` … — typed, because `+` concatenates when either side is a string |
| `_x`, `_y`, `_rotation`, `_alpha`, `_visible`, `_width` … | `ms_prop(clip, MS_X)`; the module maps those onto `.ppv` path matrices |
| `new Tween(clip, prop, ease, a, b, n)` | `ms_tween(clip, prop, a, b, n)` |
| `if (c) { }` | C `if` via labels; `Jump`/`If` offsets are preserved, so loops work |
| frame `DoAction` | `swf_frame_N()` called from `swf_on_frame(int f)` |
| `onClipEvent(rollOver/press/…)` | `swf_on_clip(depth, ev)` — the hover/select path |
| user functions | `ms_call(name, argc)` stub, reported by name |

## What cannot be translated, and says so

Bitmaps, fonts, morph shapes and sound are art, not logic. Beyond that, the
honest gaps are:

- **`eval`, `with`, dynamic property names** — the target has no object model
  to resolve them against.
- **Arrays are borrowed for one tick.** Compound-literal lifetimes keep the
  generated code heap-free; a game that stores an array across frames must use
  the module's own pool.
- **String concatenation caps at 127 bytes**, in a four-slot ring.
- **Library classes (`TweenLite`, `mx.*`, game frameworks)** are `ms_call`
  stubs: the name is reported so the port can decide, but the body is not
  imported.

Every block's function name, statement count and unsupported opcode histogram
land in `report.json` under `actionscript`, so a port cannot silently lose a
mechanic. A block that fails to decode emits a comment in `logic.c` instead of
aborting the import.

## Generated code

`logic.c` is self-contained C99: a ~90-line tagged-value runtime, one static
function per action block, and two entry points. The runtime calls that the
module must supply (`ms_goto`, `ms_prop`, `ms_tween`, …) are weak symbols with
inert defaults, so `logic.c` compiles and links before the game module exists.
It builds clean under `-Wall -Wextra -Werror`; the sandbox verifies that, not
device behaviour.
