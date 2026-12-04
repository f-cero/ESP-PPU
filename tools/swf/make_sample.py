#!/usr/bin/env python3
"""Generate a small SWF fixture (shapes + timeline + a DoAction) so the
importer can be exercised without shipping someone else's .swf."""
import struct, sys

class Bw:
    def __init__(self): self.out = bytearray(); self.acc = 0; self.n = 0
    def bits(self, v, n):
        for i in range(n - 1, -1, -1):
            self.acc = (self.acc << 1) | ((v >> i) & 1); self.n += 1
            if self.n == 8: self.out.append(self.acc); self.acc = 0; self.n = 0
    def sb(self, v, n):
        if v < 0: v += 1 << n
        self.bits(v, n)
    def align(self):
        if self.n: self.bits(0, 8 - self.n)
    def u8(self, v): self.align(); self.out.append(v)
    def u16(self, v): self.align(); self.out += struct.pack('<H', v)
    def u32(self, v): self.align(); self.out += struct.pack('<I', v)

def rect(bw, x0, x1, y0, y1):
    n = 1
    while True:
        vals = [x0, x1, y0, y1]
        if all(-(1 << (n-1)) <= v < (1 << (n-1)) for v in vals): break
        n += 1
    bw.bits(n, 5)
    for v in vals: bw.sb(v, n)

def matrix_tx(bw, tx, ty):
    bw.bits(0, 1)        # no scale
    bw.bits(0, 1)        # no rotate
    bw.bits(16, 5); bw.sb(int(tx * 20), 16)
    bw.bits(16, 5); bw.sb(int(ty * 20), 16)
    bw.align()

def shape_rect(w, h, rgb, sid=2):
    bw = Bw()
    bw.u16(sid)
    rect(bw, 0, int(w * 20), 0, int(h * 20))
    bw.u8(1)                       # 1 fill
    bw.u8(0x00); bw.out += bytes(rgb)
    bw.u8(0)                       # no lines
    bw.bits(2, 4); bw.bits(0, 4)   # 2 bits of fill/line index
    # move to (0,0), fillStyle1 = 1
    bw.bits(0, 1); bw.bits(0, 1); bw.bits(0, 1); bw.bits(1, 1); bw.bits(0, 1); bw.bits(1, 1)   # type=0, FillStyle1, MoveTo
    bw.bits(1, 2)                  # FillStyle1 index
    bw.bits(16, 5); bw.sb(0, 16); bw.sb(0, 16)
    # edges: right, down, left, up  (NumBits = 15 -> 17-bit deltas)
    for dx, dy, gl, vv, hh in ((int(w*20), 0, 0, 0, 1), (0, int(h*20), 0, 1, 0),
                               (-int(w*20), 0, 0, 0, 1), (0, -int(h*20), 0, 1, 0)):
        bw.bits(1, 1); bw.bits(1, 1); bw.bits(15, 4)
        bw.bits(gl, 1); bw.bits(vv, 1); bw.bits(hh, 1)
        if gl: bw.sb(dx, 17); bw.sb(dy, 17)
        elif vv: bw.sb(dy, 17)
        else: bw.sb(dx, 17)
    bw.bits(0, 1); bw.bits(0, 5)   # end of shape
    bw.align()
    return bytes(bw.out)

def tag(code, body):
    if len(body) < 0x3F:
        return struct.pack('<H', (code << 6) | len(body)) + body
    return struct.pack('<H', (code << 6) | 0x3F) + struct.pack('<I', len(body)) + body

def build():
    body = bytearray()
    bw = Bw()
    rect(bw, 0, 4000, 0, 3000)
    bw.u16(0x1800); bw.u16(20)     # 24 fps, 20 frames
    body += bytes(bw.out)
    body += tag(9, bytes([0x10, 0x18, 0x28]))          # background
    body += tag(2, shape_rect(40, 30, (200, 40, 40), 2))  # id 2
    body += tag(2, shape_rect(24, 72, (240, 220, 120), 3))  # id 3
    # DoAction: stop; push "hi"; pop
    body += tag(12, bytes([0x06, 0x00]))
    for f in range(20):
        p = Bw()
        p.u8(0x06)                    # has char + matrix
        p.u16(1); p.u16(2)
        matrix_tx(p, 20 + f * 9, 30 + f * 4)
        body += tag(26, bytes(p.out))
        if f == 0:
            p2 = Bw(); p2.u8(0x06); p2.u16(2); p2.u16(3)
            matrix_tx(p2, 150, 60)
            body += tag(26, bytes(p2.out))
        body += tag(1, b'')           # ShowFrame
    body += tag(0, b'')
    out = b'FWS' + bytes([8]) + struct.pack('<I', 8 + len(body)) + bytes(body)
    return out

if __name__ == '__main__':
    path = sys.argv[1] if len(sys.argv) > 1 else 'sample.swf'
    open(path, 'wb').write(build())
    print('wrote %s (%d bytes)' % (path, len(build())))
