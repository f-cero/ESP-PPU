#!/usr/bin/env python3
"""Probe a SWF that does not decode, for the reason.

Run this before touching the parser: it separates "the file is protected" from
"the parser is wrong". A protected file carries a loader stub (DoABC,
DefineBinaryData, SymbolClass) and a rewrite step; an unprotected file carries
neither and the fault is ours.

Four independent probes:
  1. container census: tags that can carry executable payloads or blobs
  2. every string constant in every Push / ConstantPool, filtered to key-looking text
  3. per-body transform brute force (XOR / additive / zlib / nested swf)
  4. structural oracle: does the body end exactly on an EndShapeRecord
"""
import sys, zlib, struct, re, collections

SWF_SIG = (b'FWS', b'CWS', b'ZWS')


def load(path):
    d = open(path, 'rb').read()
    sig, ver, ln = d[:3], d[3], struct.unpack('<I', d[4:8])[0]
    body = d[8:]
    if sig == b'CWS':
        body = zlib.decompress(body)
    elif sig == b'ZWS':
        import lzma
        body = lzma.decompress(body)
    return d, ver, body, ln


class Br:
    def __init__(self, b, pos=0):
        self.b, self.p, self.bit = b, pos, 0

    def align(self):
        if self.bit:
            self.p += 1
            self.bit = 0

    def ub(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | ((self.b[self.p] >> (7 - self.bit)) & 1)
            self.bit += 1
            if self.bit == 8:
                self.bit = 0
                self.p += 1
        return v

    def sb(self, n):
        if n == 0:
            return 0
        v = self.ub(n)
        return v - (1 << n) if v & (1 << (n - 1)) else v

    def u8(self):
        self.align()
        v = self.b[self.p]
        self.p += 1
        return v

    def u16(self):
        self.align()
        v = struct.unpack('<H', self.b[self.p:self.p + 2])[0]
        self.p += 2
        return v

    def skipto(self, n):
        self.p, self.bit = n, 0


def rect(br):
    nb = br.ub(5)
    for _ in range(4):
        br.sb(nb)
    return nb


def tags(body, pos):
    n = len(body)
    while pos + 2 <= n:
        h = struct.unpack('<H', body[pos:pos + 2])[0]
        code, ln = h >> 6, h & 0x3F
        pos += 2
        if ln == 0x3F:
            if pos + 4 > n:
                return
            ln = struct.unpack('<I', body[pos:pos + 4])[0]
            pos += 4
        if pos + ln > n:
            yield code, pos, n - pos, True
            return
        yield code, pos, ln, False
        pos += ln


# ---------------------------------------------------------------- shape parse

def parse_shape(body, pos, end, shape4, ls2_ok=True, alpha=True):
    """Return end position if the body is a legal ShapeWithStyle, else -1."""
    br = Br(body, pos)
    try:
        if shape4:
            rect(br)
            br.ub(5)
            br.ub(1)
            br.ub(1)
            br.ub(1)
        nf = br.u8()
        if nf == 0xFF:
            nf = br.u16()
        if nf > 512:
            return -1
        for _ in range(nf):
            t = br.u8()
            if t == 0x00:
                br.align()
                br.p += 4 if alpha else 3
            elif t in (0x10, 0x12, 0x13):
                matrix(br)
                if t == 0x13:
                    br.align(); br.p += 2
                g = br.u8()
                if g > 512:
                    return -1
                br.align(); br.p += g * (5 if alpha else 4)
            elif 0x40 <= t <= 0x43:
                matrix(br)
                br.align(); br.p += 2
            else:
               	return -1
        nl = br.u8()
        if nl == 0xFF:
            nl = br.u16()
        if nl > 512:
            return -1
        for _ in range(nl):
            br.align(); br.p += 2      # width
            flags = br.u16()
            hasfill = (flags >> 4) & 1 if ls2_ok else 0
            join = (flags >> 2) & 3 if ls2_ok else 0
            if ls2_ok and hasfill:
                sub = Br(body, br.p)
                t = sub.u8()
                if t == 0x00:
                    sub.align(); sub.p += 4 if alpha else 3
                elif 0x40 <= t <= 0x43:
                    matrix(sub); sub.align(); sub.p += 2
                else:
                    return -1
                br.skipto(sub.p)
            else:
                br.align(); br.p += 4 if alpha else 3
            if ls2_ok and join == 2:
                br.align(); br.p += 2
        nfb, nlb = br.ub(4), br.ub(4)
        if nfb > 15 or nlb > 15:
            return -1
        while True:
            if br.p >= end + 8:
                return -1
            t = br.ub(1)
            if t == 0:
                flags5 = br.ub(5)
                if flags5 == 0:
                    br.align()
                    return br.p
                if flags5 & 0x10:      # moveTo
                    nb = br.ub(5)
                    br.sb(nb); br.sb(nb)
                if flags5 & 0x08:      # fillstyle1
                    br.sb(nfb)
                if flags5 & 0x04:      # fillstyle0
                    br.sb(nfb)
                if flags5 & 0x02:      # linestyle
                    br.sb(nlb)
                if flags5 & 0x01:      # new styles
                    return -1
            else:
                straight = br.ub(1)
                if straight:
                    nb = br.ub(4) + 2
                    if br.ub(1) == 1:
                        br.sb(nb)
                    else:
                        br.sb(nb)
                        br.sb(nb)
                else:
                    nb = br.ub(4) + 2
                    for _ in range(4):
                        br.sb(nb)
    except (IndexError, struct.error):
        return -1


def matrix(br):
    if br.ub(1):
        nb = br.ub(5)
        br.sb(nb); br.sb(nb)
    if br.ub(1):
        nb = br.ub(5)
        br.sb(nb); br.sb(nb)
    nb = br.ub(5)
    br.sb(nb); br.sb(nb)


def main(path):
    raw, ver, body, hdr_len = load(path)
    print('== 1. container ==')
    pos = 0
    br = Br(body, 0)
    rect(br); br.align()
    fps = br.u16() / 256.0
    nframes = br.u16()
    pos = br.p
    c = collections.Counter()
    shapes, others = [], collections.defaultdict(list)
    for code, off, ln, trunc in tags(body, pos):
        c[code] += 1
        if code in (2, 22, 32, 83):
            shapes.append((code, off, ln))
        elif code in (87, 82, 76, 56, 77, 88, 45, 69, 12, 59):
            others[code].append((off, ln))
    print('  version %d  frames %d  fps %.2f  body %d B' % (ver, nframes, fps, len(body)))
    names = {87: 'DefineBinaryData', 82: 'DoABC', 76: 'SymbolClass', 56: 'ExportAssets',
             77: 'Metadata', 88: 'DefineFontName', 45: 'DefineFont', 69: 'FileAttributes',
             12: 'DoAction', 59: 'DoInitAction'}
    for k, v in sorted(others.items()):
        tot = sum(l for _, l in v)
        print('  %-18s %4d tags  %9d B' % (names.get(k, str(k)), len(v), tot))
    print('  shape tags       %4d  %9d B' % (len(shapes), sum(l for _, _, l in shapes)))

    print('== 2. strings ==')
    strs = []
    for code, off, ln, _ in tags(body, pos):
        if code != 12 and code != 59:
            continue
        b = body[off:off + ln]
        if code == 59:
            b = b[2:]
        # crude: printable runs
        for m in re.finditer(rb'[\x20-\x7e]{5,}', b):
            strs.append(m.group().decode())
    u = sorted(set(strs))
    print('  %d distinct printable runs >= 5 chars in action blocks' % len(u))
    keys = [s for s in u if re.search(r'(key|xor|decrypt|decod|unpack|scram|lock|pass|0x|[0-9a-f]{16,})', s, re.I)]
    print('  key-looking: %r' % keys[:20])
    print('  sample: %r' % u[:25])

    print('== 3. per-body transforms ==')
    best = []
    for code, off, ln in shapes[:440]:
        b = body[off:off + ln]
        r = {}
        for k in range(1, 256):
            t = bytes(x ^ k for x in b)
            for s4 in (0, 1):
                for a in (0, 1):
                    e = parse_shape(t, 0, len(t), s4, True, a)
                    if e and len(t) - e <= 4:
                        r[k] = r.get(k, 0) + 1
        if r:
            best.append((max(r.items(), key=lambda kv: kv[1])))
    print('  xor keys that make a body parse: %d shapes' % len(best))
    print('  key histogram: %r' % collections.Counter(k for k, _ in best).most_common(8))

    # zlib / nested
    z = sum(1 for _, off, ln in shapes if body[off:off + 2] == b'\x78\x9c')
    nest = sum(1 for _, off, ln in shapes if body[off:off + 3] in SWF_SIG)
    print('  bodies starting zlib/yellow: %d   starting FWS/CWS: %d' % (z, nest))

    print('== 4. plaintext structural oracle ==')
    ok = 0
    for code, off, ln in shapes:
        b = body[off:off + ln]
        for s4 in (0, 1):
            for a in (0, 1):
                e = parse_shape(b, 0, len(b), s4, True, a)
                if e and len(b) - e <= 4:
                    ok += 1
                    break
            else:
                continue
            break
    print('  shapes that decode: %d / %d' % (ok, len(shapes)))


if __name__ == '__main__':
    main(sys.argv[1])
