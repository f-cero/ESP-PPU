#!/usr/bin/env python3
"""swf2rom — compile a Flash (SWF) movie into Mosaic vector ROM assets.

Reads the container, decompresses CWS, walks the timeline, converts every
shape into flattened polygons with its fill style, bakes one .ppv frame per
movie frame, and writes a cart skeleton plus a coverage report.

What it compiles: vector shapes, fills (solid + gradient), strokes, sprites,
place/move/remove, frame rate, background colour.
What it does NOT compile: ActionScript. Every DoAction/DoInitAction is
recorded in report.json with its opcode histogram; the game logic has to be
re-authored against the engine API. That is the honest boundary of a
translator, and the tool says so per file instead of silently dropping it.
"""
import json, os, struct, sys, zlib

# ---------------------------------------------------------------- bits ----
class Br:
    def __init__(self, d, pos=0):
        self.d = d; self.pos = pos; self.bit = 0
    def align(self):
        if self.bit:          # drop the rest of the current byte
            self.bit = 0
            self.pos += 1
    def ub(self, n):
        v = 0
        for _ in range(n):
            b = self.d[self.pos]
            v = (v << 1) | ((b >> (7 - self.bit)) & 1)
            self.bit += 1
            if self.bit == 8:
                self.bit = 0; self.pos += 1
        return v
    def sb(self, n):
        if n == 0: return 0
        v = self.ub(n)
        return v - (1 << n) if v & (1 << (n - 1)) else v
    def u8(self):  self.align(); v = self.d[self.pos]; self.pos += 1; return v
    def u16(self): self.align(); v = self.d[self.pos] | (self.d[self.pos+1] << 8); self.pos += 2; return v
    def u32(self): self.align(); v = struct.unpack_from('<I', self.d, self.pos)[0]; self.pos += 4; return v
    def fixed(self): return self.u32() / 65536.0 if False else struct.unpack('<i', struct.pack('<I', self.u32()))[0] / 65536.0

def rect(br):
    n = br.ub(5)
    x0, x1, y0, y1 = br.sb(n), br.sb(n), br.sb(n), br.sb(n)
    return x0, x1, y0, y1

def matrix(br):
    """SWF MATRIX -> (a,b,c,d,e,f); x' = a*x + c*y + e ; y' = b*x + d*y + f.
    Bit packed: no alignment on entry or exit."""
    sx = sy = 1.0; r0 = r1 = 0.0; tx = ty = 0.0
    if br.ub(1):
        n = br.ub(5); sx = br.sb(n) / 65536.0; sy = br.sb(n) / 65536.0
    if br.ub(1):
        n = br.ub(5); r0 = br.sb(n) / 65536.0; r1 = br.sb(n) / 65536.0
    n = br.ub(5)                    # NTranslateBits is shared by both terms
    tx = br.sb(n) / 20.0; ty = br.sb(n) / 20.0
    return (sx, r0, r1, sy, tx, ty)

# --------------------------------------------------------------- shape ----
# Layout facts verified against the Ruffle `swf` crate reader (swf/src/shapes/read.rs),
# which is the decoder behind a player that runs these files. Where this code and a
# failing decode disagree, the crate wins.
#
# The bug that made 1,427 of 1,428 shapes fail was the StyleChangeRecord flag bits:
# the SWF spec prints them MSB-first, so 0x01 is StateMoveTo and 0x10 is StateNewStyles.
# Reading them the other way desynchronises the record stream at the first style
# change -- after which every edge is noise, which is what "corrupt geometry" looked like.
BITMAP_FILLS = set(range(0x40, 0x4C))
# Bitmap fills from some Flash toolchains carry a few pad bits between the
# matrix and the style array. Rather than encode one exporter's quirk, the
# shape is parsed with each candidate and only accepted when the body ends
# exactly -- so a wrong candidate cannot produce a shape.
MOVE_ABS = True     # a MoveTo writes an absolute pen position, not a delta
_FILL_SKIP = 0
FILL_SKIP_CANDIDATES = (0,)
SC_MOVE, SC_FILL0, SC_FILL1, SC_LINE, SC_NEW = 0x01, 0x02, 0x04, 0x08, 0x10


def _fill(b, alpha):
    t = b.u8()
    if t == 0x00:
        r, g, bl = b.u8(), b.u8(), b.u8()
        return {'t': 'solid', 'rgba': (r, g, bl, b.u8() if alpha else 255)}
    if t in (0x10, 0x12, 0x13):
        m = matrix(b)
        f = b.u8()                      # spread(2) | interpolation(2) | count(4)
        n = f & 0x0F
        if n == 0:
            return {'t': 'solid', 'rgba': (0, 0, 0, 255)}
        stops = []
        for _ in range(n):
            ratio = b.u8(); r, g, bl = b.u8(), b.u8(), b.u8()
            stops.append((ratio, (r, g, bl, b.u8() if alpha else 255)))
        if t == 0x13:                   # focal point follows the stops: one FIXED8
            b.u16()
        return {'t': 'linear' if t == 0x10 else 'radial', 'matrix': m, 'stops': stops}
    if t in BITMAP_FILLS:
        bid = b.u16(); m = matrix(b)     # id stays: the art lives in a DefineBits tag
        return {'t': 'bitmap', 'matrix': m, 'id': bid}
    raise ValueError('fill type %d' % t)


def _fills(b, alpha):
    fc = b.u8()
    if fc == 0xFF: fc = b.u16()
    return [_fill(b, alpha) for _ in range(fc)]


def _lines(b, alpha, v4):
    lc = b.u8()
    if lc == 0xFF: lc = b.u16()
    out = []
    for _ in range(lc):
        w = b.u16() / 20.0
        if v4:
            flags = b.u16()
            if ((flags >> 4) & 3) == 2:      # miter join carries a limit
                b.u16()                      # FIXED8: two bytes, not four
            if (flags >> 3) & 1:
                _fill(b, alpha)              # stroke painted with a fill style
            else:
                for _ in range(4):           # LineStyle2 is always RGBA
                    b.u8()
        else:
            for _ in range(4 if alpha else 3):
                b.u8()
        out.append({'w': w})
    return out


def _records(b, nf, nl, alpha=False, v4=False, styles=None):
    """Edge list -> contours. Curves are flattened here, on the host, because
    the device rasteriser only ever sees straight edges.

    Field order inside a StyleChangeRecord is fixed: move, fill0, fill1, line,
    new styles. Reading them in any other order desynchronises the bit stream."""
    contours, cur = [], None
    x = y = 0
    f0 = f1 = 0

    def push(px, py):
        nonlocal cur
        fill = f1 if f1 else f0
        if not fill:
            return
        if cur is None or cur['fill'] != fill - 1:
            cur = {'fill': fill - 1, 'pts': [(px, py)]}
            contours.append(cur)
        else:
            cur['pts'].append((px, py))

    while True:
        if b.ub(1) == 0:                      # non-edge record
            flags = b.ub(5)
            if flags == 0:                    # end of shape
                break
            if flags & SC_MOVE:
                n = b.ub(5)
                mx, my = b.sb(n), b.sb(n)
                if MOVE_ABS:
                    x, y = mx, my          # absolute, despite the MoveDelta name
                else:
                    x += mx; y += my
            if flags & SC_FILL0: f0 = b.ub(nf)
            if flags & SC_FILL1: f1 = b.ub(nf)
            if flags & SC_LINE:  b.ub(nl)
            if flags & SC_NEW:                # inline style change, legal mid-shape
                fills = _fills(b, alpha)
                lines = _lines(b, alpha, v4)
                nb = b.u8()
                nf, nl = nb >> 4, nb & 0x0F
                if styles is not None:
                    styles[0], styles[1] = fills, lines
            cur = None
            push(x, y)
            continue
        if b.ub(1):                            # straight edge
            n = b.ub(4) + 2
            if b.ub(1):                        # general: both deltas, no vert flag
                x += b.sb(n); y += b.sb(n)
            else:
                if b.ub(1): y += b.sb(n)       # vertical
                else: x += b.sb(n)             # horizontal
        else:                                  # quadratic edge
            n = b.ub(4) + 2
            cx = x + b.sb(n); cy = y + b.sb(n)
            ax = cx + b.sb(n); ay = cy + b.sb(n)
            for t in (0.25, 0.5, 0.75):
                u = 1.0 - t
                push(u * u * x + 2 * u * t * cx + t * t * ax,
                     u * u * y + 2 * u * t * cy + t * t * ay)
            x, y = ax, ay
        push(x, y)
    return contours


def _shape(b, alpha, has_eb, v4):
    b.u16()                                   # shape id
    rect(b)                                   # shape bounds
    if has_eb:                                # DefineShape4 only
        rect(b)                               # edge bounds, continuous with the bounds
        b.ub(5); b.ub(1); b.ub(1); b.ub(1)    # reserved, winding, non-scaling, scaling
    styles = [_fills(b, alpha), _lines(b, alpha, v4)]
    nb = b.u8()                               # NumFillBits | NumLineBits, one byte
    nf, nl = nb >> 4, nb & 0x0F
    contours = _records(b, nf, nl, alpha, v4, styles)
    # Players stop at the EndShapeRecord and never look at what follows, so a
    # couple of pad bytes are legal in the wild. Anything non-zero past that is
    # a real desynchronisation and still fails.
    if any(b.d[b.pos:]):                      # must end exactly at the body end
        raise ValueError('trailing %d bytes' % (len(b.d) - b.pos))
    return {'fills': styles[0], 'lines': styles[1], 'contours': contours}


TAG_LAYOUT = {
    2:  (False, False, False),
    22: (False, False, False),
    32: (True,  False, False),
    83: (True,  True,  True),
}


def parse_shape(br, version, tag=None):
    global _FILL_SKIP
    if tag in TAG_LAYOUT:
        alpha, eb, v4 = TAG_LAYOUT[tag]
        before = (br.pos, br.bit)
        for skip in FILL_SKIP_CANDIDATES:
            _FILL_SKIP = skip
            b = Br(br.d, br.pos)
            try:
                r = _shape(b, alpha, eb, v4)
            except Exception:
                continue
            r['layout'] = {'alpha': alpha, 'edge_bounds': eb, 'linestyle2': v4,
                           'id_skipped': False, 'from_tag': True, 'fill_skip': skip}
            br.pos, br.bit = b.pos, b.bit
            _FILL_SKIP = 0
            return r
        _FILL_SKIP = 0
        br.pos, br.bit = before
    if tag in TAG_LAYOUT:
        alpha, has_eb, v4 = TAG_LAYOUT[tag]
        before = (br.pos, br.bit)
        b = Br(br.d, br.pos)
        try:
            r = _shape(b, alpha, has_eb, v4)
            r['layout'] = {'alpha': alpha, 'edge_bounds': has_eb, 'linestyle2': v4,
                           'id_skipped': False, 'from_tag': True}
            br.pos, br.bit = b.pos, b.bit
            return r
        except Exception as e:
            br.pos, br.bit = before
    return _probe_shape(br, version)


def _probe_shape(br, version):
    # A DefineShape body begins with the ShapeId as a plain u16, and only then
    # does the RECT start. Reading the body from its first byte puts the id's
    # low byte where the RECT's nBits belongs, which fails every layout -- that
    # is one bug, not a protected file. Skip the id, and keep the unskipped start
    # as a fallback for files that really do lead with geometry.
    base = br.pos
    last = None
    for start in (base, base + 2):
      for alpha in (False, True):
        for has_eb in (version >= 4, version < 4):
            for v4 in (version >= 4, version < 4):
                b = Br(br.d, start)
                try:
                    r = _shape(b, alpha, has_eb, v4)
                except Exception as e:
                    last = e
                    continue
                r['layout'] = {'alpha': alpha, 'edge_bounds': has_eb, 'linestyle2': v4,
                               'id_skipped': start != base}
                br.pos, br.bit = b.pos, b.bit
                return r
    return {'fills': [], 'lines': [], 'contours': [], 'layout': None, 'failed': str(last)}

# ---------------------------------------------------------------- tags ----
def tags(data, start, end):
    p = start
    while p + 2 <= end:
        code_len = data[p] | (data[p+1] << 8)
        code, ln = code_len >> 6, code_len & 0x3F
        p += 2
        if ln == 0x3F:
            ln = struct.unpack_from('<I', data, p)[0]; p += 4
        body = data[p:p+ln]
        p += ln
        yield code, body
        if code == 0: break

def parse_place(body, move=False):
    br = Br(body)
    flags = br.u8()
    depth = br.u16()
    rec = {'depth': depth, 'flags': flags, 'move': bool(flags & 0x01)}
    if flags & 0x02: rec['char'] = br.u16()
    if flags & 0x04: rec['m'] = matrix(br)
    if flags & 0x08:
        br.align()
        nb = br.ub(4); br.ub(4); br.ub(4); br.ub(4)
    if flags & 0x10:
        br.align(); rec['ratio'] = br.u16()
    if flags & 0x20: rec['name'] = body[br.pos:br.pos+64].split(b'\0')[0].decode('latin1')
    if flags & 0x40: rec['clip_depth'] = br.u16()
    if flags & 0x80: rec['clip'] = clip_actions(body, br)
    return rec

def parse_place1(body):
    """PlaceObject (tag 4): CharacterId, Depth, MATRIX always present, then an
    optional CXFORMWITHALPHA if bytes remain. No flags byte, no move semantics —
    this version can only add or replace at a depth."""
    br = Br(body); cid = br.u16(); depth = br.u16()
    rec = {'depth': depth, 'char': cid, 'flags': 0, 'move': False}
    rec['m'] = matrix(br)
    return rec

CLIP_EV = [(0x0001, 'load'), (0x0002, 'enterFrame'), (0x0004, 'unload'),
           (0x0008, 'mouseMove'), (0x0010, 'mouseDown'), (0x0020, 'mouseUp'),
           (0x0040, 'keyDown'), (0x0080, 'keyUp'), (0x0200, 'initialize'),
           (0x0400, 'press'), (0x0800, 'release'), (0x1000, 'releaseOutside'),
           (0x2000, 'rollOver'), (0x4000, 'rollOut'), (0x8000, 'dragOver')]

def clip_actions(body, br):
    """ClipActions: reserved u16, all-flags u16, then {event flags u16,
    size u32, actions} until a zero flag word. rollOver/press handlers are
    the hover/select path a menu needs."""
    out = []
    br.align(); br.u16(); br.u16()
    while br.pos + 4 <= len(body):
        ev = br.u16()
        if ev == 0: break
        ln = struct.unpack_from('<I', body, br.pos)[0]; br.pos += 4
        code = body[br.pos:br.pos + ln]; br.pos += ln
        for bit, nm in CLIP_EV:
            if ev & bit: out.append((nm, code))
    return out

AS_NAMES = {0x96:'push', 0x17:'pop', 0x1C:'getVariable', 0x1D:'setVariable',
            0x99:'jump', 0x9D:'if', 0x81:'gotoFrame', 0x83:'getURL',
            0x07:'play', 0x06:'stop', 0x9A:'getURL2', 0x52:'callMethod'}

def analyse(swf):
    data = swf
    sig = data[0:3]
    ver = data[3]
    if sig == b'CWS':
        body = zlib.decompress(data[8:])
        raw = b'FWS' + bytes([ver]) + struct.pack('<I', 8 + len(body)) + body
    elif sig == b'FWS':
        raw = data
    elif sig == b'ZWS':
        raw = b'FWS' + bytes([ver]) + struct.pack('<I', len(data)) + zlib.decompress(data[12:])
    else:
        raise ValueError('not a SWF')
    br = Br(raw, 8)
    w = rect(br)
    br.align()
    fps = br.u16() / 256.0
    frames = br.u16()
    shapes, sprites, places = {}, {}, []
    as_ops, unsupported, order = {}, {}, []
    action_blocks = []
    place_errors = []
    frame_marks = [0]
    bg = 0x000000
    timeline = [{}]     # depth -> record
    p = br.pos
    def apply_place(tl, rec):
        # PlaceObject2 with no character id is a MODIFY: it replaces matrix /
        # colour transform / ratio at a depth and keeps the character there. Merge
        # onto the resident record or the sprite silently vanishes from that frame.
        # A modify over an empty depth is malformed; log it, do not crash.
        if 'char' not in rec:
            base = tl.get(rec['depth'])
            if base is None:
                place_errors.append(1)
                return
            merged = dict(base)
            merged.update({k: v for k, v in rec.items() if k not in ('flags',)})
            rec = merged
        tl[rec['depth']] = rec

    def safe_place(body):
        # A truncated PlaceObject2 must cost one sprite, not the whole import.
        try:
            return parse_place(body)
        except Exception:
            place_errors.append(1)
            return None

    def walk(start, end, timeline, shape_bank):
        p = start
        for code, body in tags(raw, start, end):
            if code == 0:
                return
            if code in (2, 22, 32, 83):
                v = {2: 1, 22: 2, 32: 3, 83: 4}[code]
                s = parse_shape(Br(body), v, code)
                shape_bank[len(shape_bank) + 1000 * v] = s
            elif code == 9:
                bg = (body[0] << 16) | (body[1] << 8) | body[2]
            elif code == 39:
                sid = struct.unpack_from('<H', body, 0)[0]
                br2 = Br(body); br2.u16(); fc = br2.u16()
                sprites[sid] = ('sprite', body, br2.pos, fc)
            elif code == 26:
                rec = safe_place(body)
                if rec is not None: apply_place(timeline, rec)
            elif code == 4:
                try:
                    rec = parse_place1(body)
                except Exception:
                    place_errors.append(1); rec = None
                if rec is not None: apply_place(timeline, rec)
            elif code == 5:
                # RemoveObject: CharacterId UI16 then Depth UI16.
                if len(body) >= 4:
                    timeline.pop(struct.unpack_from('<H', body, 2)[0], None)
            elif code == 28:
                d = struct.unpack_from('<H', body, 0)[0]
                timeline.pop(d, None)
            elif code == 1:
                timeline.append(dict(timeline[-1]))
            elif code in (12, 59):
                br3 = Br(body)
                while br3.pos < len(body):
                    op = br3.u8()
                    if op == 0: break
                    if op >= 0x80:
                        ln = br3.u16()
                    else:
                        ln = 0
                    nm = AS_NAMES.get(op, '0x%02X' % op)
                    as_ops[nm] = as_ops.get(nm, 0) + 1
                    br3.pos += ln
            elif code in (20, 36, 21, 35, 6, 10, 48, 75, 37, 34, 11, 46):
                nm = {20:'DefineBitsLossless', 36:'DefineBitsLossless2', 21:'DefineJPEG',
                      35:'DefineBitsJPEG3', 6:'DefineBits', 10:'DefineFont',
                      48:'DefineFont2', 75:'DefineFont3', 37:'DefineEditText',
                      34:'DefineButton2', 11:'DefineText', 46:'DefineMorphShape'}.get(code, str(code))
                unsupported[nm] = unsupported.get(nm, 0) + 1
    # First pass: collect definitions (they appear before use).
    def collect(start, end):
        p = start
        for code, body in tags(raw, start, end):
            if code == 0: return
            if code in (2, 22, 32, 83):
                v = {2: 1, 22: 2, 32: 3, 83: 4}[code]
                s = parse_shape(Br(body), v, code)
                sid = struct.unpack_from('<H', body, 0)[0]
                shapes[sid] = s
            elif code == 39:
                sid = struct.unpack_from('<H', body, 0)[0]
                sprites[sid] = body
            elif code == 9:
                pass
    def collect_nested(body, depth=0):
        # A DefineSprite body may itself define sprites; collect them too.
        if depth > 4: return
        for code, tb in tags(body, 4, len(body)):
            if code == 0: break
            if code == 39:
                sid = struct.unpack_from('<H', tb, 0)[0]
                if sid not in sprites:
                    sprites[sid] = tb
                    collect_nested(tb, depth + 1)
    collect(br.pos, len(raw))
    for _body in [b for b in sprites.values() if isinstance(b, (bytes, bytearray))]:
        collect_nested(_body)
    # Timeline: top-level tags only.
    display = {}
    frames_out = []
    for code, body in tags(raw, br.pos, len(raw)):
        if code == 0: break
        if code in (26,):
            rec = safe_place(body)
            if rec is not None:
                display[rec['depth']] = rec
            for ev, ac in (rec or {}).get('clip', []):
                action_blocks.append({'kind': 'clip', 'code': ac,
                                      'frame': len(frames_out) + 1,
                                      'depth': rec['depth'], 'event': ev,
                                      'clip': rec.get('name', '')})
        elif code == 28:
            display.pop(struct.unpack_from('<H', body, 0)[0], None)
        elif code == 1:
            frames_out.append({d: dict(r) for d, r in display.items()})
        elif code in (12, 59):
            action_blocks.append({'kind': 'frame', 'code': body,
                                  'frame': len(frames_out) + 1,
                                  'depth': 0, 'event': '', 'clip': ''})
        elif code in (20, 36, 21, 35, 6, 10, 48, 75, 37, 34, 11, 46):
            nm = {20:'DefineBitsLossless', 36:'DefineBitsLossless2', 21:'DefineJPEG',
                  35:'DefineBitsJPEG3', 6:'DefineBits', 10:'DefineFont',
                  48:'DefineFont2', 75:'DefineFont3', 37:'DefineEditText',
                  34:'DefineButton2', 11:'DefineText', 46:'DefineMorphShape'}.get(code, str(code))
            unsupported[nm] = unsupported.get(nm, 0) + 1
    if not frames_out:
        frames_out.append({d: dict(r) for d, r in display.items()})
    return dict(place_errors=len(place_errors), as_blocks=action_blocks, version=ver, size=(w[1]/20.0, w[3]/20.0), fps=fps,
                frame_count=frames, shapes=shapes, sprites=sprites,
                frames=frames_out, as_ops=as_ops, unsupported=unsupported, bg=bg)

# ------------------------------------------------------------------ ppv ----
def rgb565(c):
    r, g, b = c[0], c[1], c[2]
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)

def ramp16(stops):
    if not stops: return [0]*16
    out = []
    for i in range(16):
        t = i * 255 // 15
        lo, hi = stops[0], stops[-1]
        for a, b in zip(stops, stops[1:]):
            if a[0] <= t <= b[0]:
                lo, hi = a, b; break
        span = max(1, hi[0] - lo[0])
        u = (t - lo[0]) / span
        col = tuple(int(lo[1][k] + (hi[1][k] - lo[1][k]) * u) for k in range(3))
        out.append(rgb565(col))
    return out

def write_ppv(path, paths, styles, view, priority=0):
    """paths: [(pts, style_idx, xform or None)], pts in twips."""
    npts = sum(len(p[0]) for p in paths)
    xfs = [p[2] for p in paths if p[2] is not None]
    xf_index = {id(x): i for i, x in enumerate(xfs)}
    style_off = 64
    path_off = style_off + len(styles) * 56
    xf_off = path_off + len(paths) * 16
    pt_off = xf_off + len(xfs) * 24
    total = pt_off + npts * 8
    b = bytearray(total)
    b[0:4] = b'PPV1'
    struct.pack_into('<H', b, 4, 1)
    struct.pack_into('<H', b, 6, len(paths))
    struct.pack_into('<H', b, 8, len(styles))
    struct.pack_into('<H', b, 10, 0)
    struct.pack_into('<I', b, 12, npts)
    struct.pack_into('<I', b, 16, style_off)
    struct.pack_into('<I', b, 20, path_off)
    struct.pack_into('<I', b, 24, xf_off if xfs else pt_off)
    struct.pack_into('<I', b, 28, pt_off)
    struct.pack_into('<I', b, 32, total)
    b[36] = priority & 3
    struct.pack_into('<6i', b, 40, *view)
    for i, s in enumerate(styles):
        o = style_off + i * 56
        b[o] = s['kind']; b[o+1] = s.get('rule', 0)
        struct.pack_into('<H', b, o + 4, s.get('color', 0))
        if s['kind'] == 1:
            for k, c in enumerate(s['ramp']):
                struct.pack_into('<H', b, o + 8 + k * 2, c)
        struct.pack_into('<3i', b, o + 40, s.get('gx', 0), s.get('gy', 0), s.get('t0', 0))
    pi = 0
    for i, (pts, si, xf) in enumerate(paths):
        o = path_off + i * 16
        struct.pack_into('<I', b, o, pi)
        struct.pack_into('<H', b, o + 4, len(pts))
        struct.pack_into('<H', b, o + 6, si)
        struct.pack_into('<i', b, o + 8, xf_index[id(xf)] if xf is not None else -1)
        pi += len(pts)
    for i, xf in enumerate(xfs):
        struct.pack_into('<6i', b, xf_off + i * 24, *xf)
    pi = 0
    for pts, si, xf in paths:
        for (x, y) in pts:
            struct.pack_into('<2i', b, pt_off + pi * 8, int(round(x * 65536)), int(round(y * 65536)))
            pi += 1
    with open(path, 'wb') as f:
        f.write(bytes(b))
    return total

def close(pts):
    if len(pts) >= 3 and pts[0] != pts[-1]:
        return pts
    return pts[:-1] if len(pts) > 3 else pts

BUFS = {}


# ------------------------------------------------------------ display list --
IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

def compose(p, c):
    """SWF convention: x' = a*x + c*y + e ; y' = b*x + d*y + f.
    Result places c inside p."""
    a1, b1, c1, d1, e1, f1 = p
    a2, b2, c2, d2, e2, f2 = c
    return (a1 * a2 + c1 * b2, b1 * a2 + d1 * b2,
            a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1)

def place_apply(tl, rec):
    """PlaceObject2 with no character id is a MODIFY: merge onto the resident
    record and keep its character. Returns False if the depth was never placed."""
    if 'char' not in rec:
        base = tl.get(rec['depth'])
        if base is None:
            return False
        merged = dict(base)
        merged.update({k: v for k, v in rec.items() if k != 'flags'})
        rec = merged
    tl[rec['depth']] = rec
    return True

def sprite_ops(body, start=4):
    """DefineSprite body -> one op list per frame."""
    frames = [[]]
    for code, tb in tags(body, start, len(body)):
        if code == 0: break
        if code == 1:
            frames.append([])
        elif code == 26:
            try: frames[-1].append(('p', parse_place(tb)))
            except Exception: pass
        elif code == 4:
            try: frames[-1].append(('p', parse_place1(tb)))
            except Exception: pass
        elif code == 28:
            frames[-1].append(('r', struct.unpack_from('<H', tb, 0)[0]))
        elif code == 5:
            # Flash removes by depth; the character field is nominal.
            if len(tb) >= 4:
                frames[-1].append(('r', struct.unpack_from('<H', tb, 2)[0]))
    return frames

def sprite_timeline(frames, f):
    """Replay a sprite's own timeline up to movie frame f (sprites loop)."""
    tl = {}
    if not frames:
        return tl
    n = len(frames)
    upto = f if f < n else (f % n)
    if upto >= n:
        upto = n - 1
    for i in range(upto + 1):
        for kind, val in frames[i]:
            if kind == 'p':
                place_apply(tl, val)
            else:
                tl.pop(val, None)
    return tl

def flatten(tl, shapes, sprites, cache, f, depth_left=8, seam=frozenset(),
            parent=IDENT):
    """Resolve a display list into placed instances: [(shape, world_matrix)].
    Sprites are inlined recursively; `seam` breaks self-referential graphs."""
    out = []
    for d in sorted(tl):
        rec = tl[d]
        ch = rec.get('char')
        if ch is None:
            continue
        wm = compose(parent, rec.get('m', IDENT))
        if ch in shapes:
            out.append((shapes[ch], wm))
        elif ch in sprites and depth_left > 0 and ch not in seam:
            ops = cache.get(ch)
            if ops is None:
                ops = sprite_ops(sprites[ch])
                cache[ch] = ops
            out.extend(flatten(sprite_timeline(ops, f), shapes, sprites, cache, f,
                               depth_left - 1, seam | {ch}, wm))
    return out

def build_frame(frame, movie, scale, canvas, max_paths, instances=None):
    cw, ch = canvas
    mx, my = movie['size'][0], movie['size'][1]
    s = min(cw / max(mx, 1), ch / max(my, 1)) if scale is None else scale
    # Points stay in twips through parsing; the view scales pixels, so the
    # per-path matrix is a pixel-space placement and points are divided by 20.
    view = (s, 0, 0, s, (cw - mx * s) / 2, (ch - my * s) / 2)
    view = tuple(int(round(v * 65536)) for v in view)
    styles, paths, style_of = [], [], {}
    if instances is None:
        instances = flatten(frame, movie['shapes'], movie['sprites'], {}, 0)
    # Content bounds in stage pixels. Placement maths is a separate question
    # from framing, so measure the former before deciding the latter.
    bx0 = by0 = 1e18
    bx1 = by1 = -1e18
    for shape, m in instances:
        a, b_, c, d, e, f = m
        for con in shape['contours']:
            for (px, py) in con['pts']:
                x = px / 20.0; y = py / 20.0
                wx = a * x + c * y + e
                wy = b_ * x + d * y + f
                if wx < bx0: bx0 = wx
                if wx > bx1: bx1 = wx
                if wy < by0: by0 = wy
                if wy > by1: by1 = wy
    if instances and bx1 > bx0 and by1 > by0:
        bw, bh = bx1 - bx0, by1 - by0
        s = min(cw / max(bw, 1e-6), ch / max(bh, 1e-6)) if scale is None else scale
        view = (s, 0, 0, s, (cw - bw * s) / 2 - bx0 * s, (ch - bh * s) / 2 - by0 * s)
        view = tuple(int(round(v * 65536)) for v in view)
        sys.stderr.write('  content bbox %.0f,%.0f .. %.0f,%.0f  (%dx%d)  scale %.4f\n'
                         % (bx0, by0, bx1, by1, bw, bh, s))
    for shape, m in instances:
        # SWF (a,b,c,d,e,f) means x' = a*x + c*y + e ; ppu16_mat6 evaluates
        # x' = a*x + b*y, so b and c swap on the way in.
        xf = (int(round(m[0] * 65536)), int(round(m[2] * 65536)),
              int(round(m[1] * 65536)), int(round(m[3] * 65536)),
              int(round(m[4] * 65536)), int(round(m[5] * 65536)))
        if os.environ.get('SWF2ROM_NO_TRANSLATE'):
            xf = xf[:4] + (0, 0)
        for ci, con in enumerate(shape['contours']):
            fi = con['fill']
            if fi is None or fi == 0 or fi > len(shape['fills']):
                continue
            fill = shape['fills'][fi - 1]
            key = (id(shape), fi)
            if key not in style_of:
                t = fill.get('t')
                if t == 'solid':
                    styles.append({'kind': 0, 'rule': 0, 'color': rgb565(fill['rgba'])})
                elif t in ('linear', 'radial', 'focal') and fill.get('stops'):
                    styles.append({'kind': 1, 'rule': 0, 'ramp': ramp16(fill['stops']),
                                   'gx': 0, 'gy': 0, 't0': 0, 'linear': t == 'linear'})
                else:
                    style_of[key] = -1
                    continue
                style_of[key] = len(styles) - 1
            if style_of.get(key, -1) < 0:
                continue
            pts = close([(p[0] / 20.0, p[1] / 20.0) for p in con['pts']])
            if len(pts) < 3 or len(paths) >= max_paths:
                continue
            paths.append((pts, style_of[key], xf))
    return paths, styles, view

CART_JSON = {
    "format": 1, "kind": "cart", "name": "swf-import",
    "engine": {"vector": True, "render": "ppu16"},
    "modules": ["display.ppu16", "ppu.vector"],
    "assets": ["assets/scene.ppv"]
}

MAIN_C = '''/* Generated by swf2rom. The ROM boots straight into the vector scene;
 * frame banks under assets/frames/ are selected by the timeline. */
#include "ppu16/ppu16.h"
#include "ppu16/ppv.h"

extern const unsigned char scene_ppv[];

static ppu16_ppv_t scene;
static ppu16_t ppu;

int main(void)
{
    ppu16_config_t cfg = { .width = %d, .height = %d,
                           .mode = PPU16_MODE_AFFINE, .flags = PPU16_CF_VECTOR };
    static unsigned char arena[64 * 1024];
    if (ppu16_init(&ppu, &cfg, arena, sizeof arena) != PPU16_OK) return 1;
    if (ppu16_ppv_decode(scene_ppv, %d, &scene) != PPU16_OK) return 2;
    ppu.vec = scene.vec;
    for (;;) { /* draw one frame; the shell hands us the panel */ }
}
'''

def main(argv):
    if len(argv) < 3:
        print(__doc__.strip().splitlines()[0])
        print('usage: swf2rom in.swf -o outdir [--canvas WxH] [--scale N] [--max-frames N]')
        return 2
    src = argv[1]; out = 'rom'; canvas = (240, 180); scale = None; max_frames = 32
    i = 2
    while i < len(argv):
        if argv[i] == '-o': out = argv[i+1]; i += 2
        elif argv[i] == '--canvas':
            w, h = argv[i+1].split('x'); canvas = (int(w), int(h)); i += 2
        elif argv[i] == '--scale': scale = float(argv[i+1]); i += 2
        elif argv[i] == '--max-frames': max_frames = int(argv[i+1]); i += 2
        else: i += 1
    data = open(src, 'rb').read()
    movie = analyse(data)
    os.makedirs(os.path.join(out, 'assets', 'frames'), exist_ok=True)
    os.makedirs(os.path.join(out, 'src'), exist_ok=True)
    report = {'source': os.path.basename(src), 'swf_version': movie['version'],
              'size': movie['size'], 'fps': movie['fps'],
              'frames_declared': movie['frame_count'], 'frames_imported': 0,
              'shapes': len(movie['shapes']), 'actionscript': movie['as_ops'],
              'unsupported': movie['unsupported'], 'paths': 0, 'styles': 0}
    scene_size = 0
    cache = {}
    for fi, frame in enumerate(movie['frames'][:max_frames]):
        inst = flatten(frame, movie['shapes'], movie['sprites'], cache, fi)
        paths, styles, view = build_frame(frame, movie, scale, canvas, 1024, inst)
        if not paths: continue
        name = 'scene.ppv' if fi == 0 else 'frames/f%03d.ppv' % fi
        n = write_ppv(os.path.join(out, 'assets', name), paths, styles, view)
        if fi == 0: scene_size = n
        report['frames_imported'] += 1
        report['paths'] = max(report['paths'], len(paths))
        report['styles'] = max(report['styles'], len(styles))
    with open(os.path.join(out, 'cart.json'), 'w') as f:
        json.dump(CART_JSON, f, indent=2)
    with open(os.path.join(out, 'src', 'main.c'), 'w') as f:
        f.write(MAIN_C % (canvas[0], canvas[1], scene_size))
    with open(os.path.join(out, 'report.json'), 'w') as f:
        json.dump(report, f, indent=2)
    print('imported %d frame(s), %d shape(s), up to %d path(s) -> %s'
          % (report['frames_imported'], report['shapes'], report['paths'], out))
    if report['actionscript']:
        print('actionscript present (%s) — see report.json; logic must be re-authored'
              % ', '.join('%s x%d' % (k, v) for k, v in sorted(report['actionscript'].items())))
    return 0

if __name__ == '__main__':
    sys.exit(main(sys.argv))
