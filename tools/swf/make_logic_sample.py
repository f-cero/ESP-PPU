#!/usr/bin/env python3
"""Fixture with the parts of ActionScript a game actually needs: a variable,
an array, timeline jumps, and a rollOver clip event. Beats importing something
we do not own just to test the translator."""
import struct, sys
from make_sample import Bw, rect, matrix_tx, shape_rect, tag

def s(v):
    b = v.encode('latin1') + b'\0'
    return bytes([0]) + struct.pack('<I', len(b)) + b

def n(v):
    return bytes([7]) + struct.pack('<i', int(v))

def push(*vals):
    body = b''.join(s(v) if isinstance(v, str) else n(v) for v in vals)
    return bytes([0x96]) + body

def build():
    body = bytearray()
    bw = Bw()
    rect(bw, 0, 4000, 0, 3000)
    bw.u16(0x1800); bw.u16(20)
    body += bytes(bw.out)
    body += tag(9, bytes([0x10, 0x18, 0x28]))
    body += tag(2, shape_rect(40, 30, (200, 40, 40), 2))
    body += tag(2, shape_rect(24, 72, (240, 220, 120), 3))

    # frame 1: score = 0; items = [1,2,3]; stop();
    asm = bytearray()
    asm += push('score', 0) + bytes([0x1D])
    asm += push('items', 1, 2, 3, 3) + bytes([0x42, 0x1D])  # elements, then count on top
    asm += bytes([0x07])
    body += tag(12, bytes(asm))

    # depth 1 carries a clip handler: on rollOver -> hovered = 1; gotoAndStop(2)
    p = Bw()
    p.u8(0x86)                      # char + matrix + clip actions
    p.u16(1); p.u16(2)
    matrix_tx(p, 20, 30)
    p.u16(0)                        # reserved
    p.u16(0x2000)                   # all event flags
    h = push('hovered', 1) + bytes([0x1D]) + bytes([0x81]) + struct.pack('<H', 1)
    p.u16(0x2000); p.u32(len(h)); p.out += h
    p.u16(0)                        # end of clip actions
    body += tag(26, bytes(p.out))

    for f in range(20):
        if f:
            q = Bw(); q.u8(0x06); q.u16(1); q.u16(2)
            matrix_tx(q, 20 + f * 9, 30 + f * 4)
            body += tag(26, bytes(q.out))
        if f == 0:
            q2 = Bw(); q2.u8(0x06); q2.u16(2); q2.u16(3)
            matrix_tx(q2, 150, 60)
            body += tag(26, bytes(q2.out))
        body += tag(1, b'')
    body += tag(0, b'')
    return b'FWS' + bytes([8]) + struct.pack('<I', 8 + len(body)) + bytes(body)

if __name__ == '__main__':
    path = sys.argv[1] if len(sys.argv) > 1 else 'logic.swf'
    open(path, 'wb').write(build())
    print('wrote %s (%d bytes)' % (path, len(build())))
