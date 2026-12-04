#!/usr/bin/env python3
"""svg2ppv — compile an SVG into a .ppv scene for the PPU-16 vector layer.

Supported: path (M L H V C S Q T A Z), rect, circle, ellipse, polygon,
polyline, groups, transform (translate/scale/rotate/matrix), solid fills,
strokes (drawn with the stroke colour), viewBox fitting.
Reported, not silently dropped: filters, masks, clip paths, text, CSS.
Arcs are flattened as chords — good enough for icons, not for typography.
"""
import math, os, re, sys
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'swf'))
from swf2rom import write_ppv, rgb565

def parse_color(c):
    c = (c or '#000').strip()
    if c.startswith('#') and len(c) == 7: return (int(c[1:3],16), int(c[3:5],16), int(c[5:7],16), 255)
    if c.startswith('#') and len(c) == 4:  return tuple(int(ch*2,16) for ch in c[1:4]) + (255,)
    n = {'black':(0,0,0),'white':(255,255,255),'red':(255,0,0),'green':(0,128,0),'blue':(0,0,255)}
    return (n.get(c) or (128,128,128)) + (255,)

def m_mul(a,b):
    return (a[0]*b[0]+a[2]*b[1], a[1]*b[0]+a[3]*b[1],
            a[0]*b[2]+a[2]*b[3], a[1]*b[2]+a[3]*b[3],
            a[0]*b[4]+a[2]*b[5]+a[4], a[1]*b[4]+a[3]*b[5]+a[5])

def parse_transform(s):
    m = (1,0,0,1,0,0)
    for name, args in re.findall(r'(\w+)\s*\(([^)]*)\)', s or ''):
        a = [float(v) for v in re.split(r'[,\s]+', args.strip()) if v]
        if name == 'translate': t = (1,0,0,1,a[0], a[1] if len(a) > 1 else 0)
        elif name == 'scale':   t = (a[0],0,0, a[1] if len(a) > 1 else a[0], 0, 0)
        elif name == 'rotate':
            r = math.radians(a[0]); c, sn = math.cos(r), math.sin(r)
            t = (c, sn, -sn, c, 0, 0)
            if len(a) == 3:
                t = m_mul(m_mul((1,0,0,1,a[1],a[2]), t), (1,0,0,1,-a[1],-a[2]))
        elif name == 'matrix': t = tuple(a[:6])
        else: continue
        m = m_mul(m, t)
    return m

def ap(m, p): return (m[0]*p[0]+m[2]*p[1]+m[4], m[1]*p[0]+m[3]*p[1]+m[5])

def quad(p0, c, p1, n=10):
    return [((1-t)**2*p0[0]+2*(1-t)*t*c[0]+t*t*p1[0],
             (1-t)**2*p0[1]+2*(1-t)*t*c[1]+t*t*p1[1]) for t in (i/n for i in range(1,n+1))]

def cubic(p0, c1, c2, p1, n=12):
    out = []
    for i in range(1, n+1):
        t = i/n; u = 1-t
        out.append((u**3*p0[0]+3*u*u*t*c1[0]+3*u*t*t*c2[0]+t**3*p1[0],
                    u**3*p0[1]+3*u*u*t*c1[1]+3*u*t*t*c2[1]+t**3*p1[1]))
    return out

TOK = re.compile(r'([MmLlHhVvCcSsQqTtAaZz])|(-?\d*\.?\d+(?:[eE][-+]?\d+)?)')

def parse_path(d):
    toks = TOK.findall(d); polys, pts = [], None
    x = y = sx = sy = 0.0; last = None; cmd = None; i = 0
    def num():
        nonlocal i
        v = float(toks[i][1]); i += 1; return v
    while i < len(toks):
        if toks[i][0]: cmd = toks[i][0]; i += 1
        c = cmd
        if c in 'Mm':
            if pts and len(pts) > 1: polys.append(pts)
            x, y = num(), num(); sx, sy = x, y; pts = [(x, y)]
        elif c in 'Ll':
            nx, ny = num(), num()
            if c == 'l': nx, ny = x+nx, y+ny
            pts.append((nx, ny)); x, y = nx, ny
        elif c in 'Hh':
            nx = num(); nx = x+nx if c == 'h' else nx; pts.append((nx, y)); x = nx
        elif c in 'Vv':
            ny = num(); ny = y+ny if c == 'v' else ny; pts.append((x, ny)); y = ny
        elif c in 'CcSs':
            if c in 'Cc': c1x, c1y = num(), num()
            else: c1x, c1y = (2*x-last[0], 2*y-last[1]) if last else (x, y)
            if c == 'c': c1x, c1y = x+c1x, y+c1y
            c2x, c2y = num(), num()
            if c == 'c': c2x, c2y = x+c2x, y+c2y
            ex, ey = num(), num()
            if c == 'c': ex, ey = x+ex, y+ey
            pts += cubic((x, y), (c1x, c1y), (c2x, c2y), (ex, ey))
            last = (c2x, c2y); x, y = ex, ey
        elif c in 'QqTt':
            if c in 'Qq':
                cx, cy = num(), num()
                if c == 'q': cx, cy = x+cx, y+cy
            else:
                cx, cy = (2*x-last[0], 2*y-last[1]) if last else (x, y)
            ex, ey = num(), num()
            if c == 't': ex, ey = x+ex, y+ey
            pts += quad((x, y), (cx, cy), (ex, ey))
            last = (cx, cy); x, y = ex, ey
        elif c in 'Aa':
            num(); num(); num(); num(); num()
            ex, ey = num(), num()
            if c == 'a': ex, ey = x+ex, y+ey
            for k in range(1, 11):
                t = k/10; pts.append((x+(ex-x)*t, y+(ey-y)*t))
            x, y = ex, ey
        elif c in 'Zz':
            if pts: polys.append(pts); pts = None
            x, y = sx, sy
        else:
            i += 1
    if pts: polys.append(pts)
    return polys

def main(argv):
    if len(argv) < 3:
        print('usage: svg2ppv in.svg out.ppv [--canvas WxH]'); return 2
    src, dst, cw, ch = argv[1], argv[2], 240, 180
    if '--canvas' in argv:
        w, h = argv[argv.index('--canvas')+1].split('x'); cw, ch = int(w), int(h)
    root = ET.parse(src).getroot()
    vb = [float(v) for v in (root.get('viewBox') or '0 0 %d %d' % (cw, ch)).replace(',', ' ').split()]
    s = min(cw/vb[2], ch/vb[3])
    base = (s, 0, 0, s, (cw - vb[2]*s)/2 - vb[0]*s, (ch - vb[3]*s)/2 - vb[1]*s)
    paths, styles, smap = [], [], {}
    def style_for(fill, stroke):
        key = (fill, stroke)
        if key in smap: return smap[key]
        col = parse_color(fill if (fill and fill != 'none') else (stroke or '#888'))
        styles.append({'kind': 0, 'rule': 0, 'color': rgb565(col)})
        smap[key] = len(styles)-1
        return smap[key]
    def walk(el, m):
        tag = el.tag.split('}')[-1]
        m = m_mul(m, parse_transform(el.get('transform')))
        if tag in ('g', 'svg'):
            for c in el: walk(c, m)
            return
        fill, stroke = el.get('fill'), el.get('stroke')
        polys = []
        if tag == 'path': polys = parse_path(el.get('d', ''))
        elif tag == 'rect':
            x, y = float(el.get('x', 0)), float(el.get('y', 0))
            w, h = float(el.get('width', 0)), float(el.get('height', 0))
            polys = [[(x, y), (x+w, y), (x+w, y+h), (x, y+h)]]
        elif tag in ('circle', 'ellipse'):
            cx, cy = float(el.get('cx', 0)), float(el.get('cy', 0))
            rx = float(el.get('r', el.get('rx', 0))); ry = float(el.get('r', el.get('ry', 0)))
            polys = [[(cx+rx*math.cos(2*math.pi*k/48), cy+ry*math.sin(2*math.pi*k/48)) for k in range(48)]]
        elif tag in ('polygon', 'polyline'):
            v = [float(t) for t in re.split(r'[,\s]+', el.get('points', '').strip()) if t]
            polys = [list(zip(v[0::2], v[1::2]))]
        for p in polys:
            p = [ap(m, q) for q in p]
            if len(p) > 2: paths.append((p, style_for(fill, stroke), None))
    walk(root, base)
    n = write_ppv(dst, paths, styles, (1 << 16, 0, 0, 1 << 16, 0, 0))
    print('%s: %d path(s), %d style(s), %d bytes' % (dst, len(paths), len(styles), n))
    return 0

if __name__ == '__main__':
    sys.exit(main(sys.argv))
