# When a SWF does not decode

`tools/swf/probe.py` answers one question before anyone edits the parser: **is the
file protected, or is our decoder wrong?** The two look identical from a failing
parse and need opposite responses.

## What a protected file looks like

A protector cannot make shape data unreadable without also shipping the code that
makes it readable again. Every runtime rewrite needs a stub, and SWF stubs are a
short list of tags:

| tag | why it appears in a protected file |
|---|---|
| `DoABC` (82) | AS3 bytecode, the usual place a decrypt loop lives |
| `DefineBinaryData` (87) | the encrypted payload as one blob |
| `SymbolClass` (76) | binds the payload to a class that decrypts it |
| `Metadata` (77) | rewritten or stripped, the generator's own string |

If none of those are present, there is no mechanism in the file that transforms
anything at load time, and "the key must be in there" has nothing to hold onto.

## What our failing file looked like

`sk2.swf` — 6.39 MB, CWS v10, 8971 tags walking to the exact last byte:

| probe | result |
|---|---|
| `DoABC` / `DefineBinaryData` / `SymbolClass` | 0 / 0 / 0 |
| `Metadata` | present, reads `Adobe Flash CS4 Professional`, xmp dates 2015-12-15 → 2017-01-02 |
| action blocks | 248, all game logic; 327 distinct strings, no keys or blobs |
| single-byte XOR sweep over every shape body | 0 of 440 decode under any of 256 keys |
| zlib / nested SWF inside shape bodies | 0 / 0 |
| bodies ending `0x00` | 393 of 440 (lengths are right) |
| bodies whose first 5 bits give a plausible RECT | 56 of 440 |

Conclusion: **not protected.** A plain CS4 export. The lengths are correct and the
tail terminator is where it should be, but the head of the body is not a RECT in
most cases — so the fault is the body layout, not a key.

## Correction, 2026-12-04

`DoABC` + `SymbolClass` are **normal in every AS3 file**. Two references sent after
this note carry both and are ordinary Animate exports, not protected ones. A stub
only means protection when it sits beside `DefineBinaryData` holding the payload —
bytecode alone proves nothing. The rule below is still right about what to probe,
but presence of a stub is not a verdict by itself.

## Rule

Run the probe first. Only build an unpacking stage when a stub tag exists. When it
does not, the bug is ours and the fix belongs in `parse_shape`.
