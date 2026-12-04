#!/usr/bin/env python3
"""Render decoded SWF shapes to a PNG contact sheet, textures included.

This is the only end-to-end check that matters for the importer: geometry can
parse without error and still be nonsense, so a shape has to be looked at.
Bitmap fills are composited through the inverse of their fill matrix, which is
where a style transform written as twips-per-pixel has to be divided by 20
before it can be applied to a pixel canvas.
"""
import argparse
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bitmap as bm
import swf2rom
from PIL import Image, ImageChops, ImageDraw

SHAPE_TAGS = {2, 22, 32, 83}


def decompress(data):
    if data[:3] == b'CWS':
        body = zlib.decompress(data[8:])
        return b'FWS' + bytes([data[3]]) + struct.pack('<I', 8 + len(body)) + body
    if data[:3] == b'ZWS':
        body = zlib.decompress(data[12:])
        return b'FWS' + bytes([data[3]]) + struct.pack('<I', 8 + len(body)) + body
    return data


def tag_start(full):
    br = swf2rom.Br(full, 8)
    swf2rom.rect(br); br.u16(); br.u16(); br.align()
    return br.pos


def render(shape, imgs, height=340, width=520):
    pts = [p for c in shape['contours'] for p in c['pts']]
    if not pts:
        return None, 0
    x0, x1 = min(p[0] for p in pts) / 20.0, max(p[0] for p in pts) / 20.0
    y0, y1 = min(p[1] for p in pts) / 20.0, max(p[1] for p in pts) / 20.0
    sc = min(width / max(x1 - x0, 4), height / max(y1 - y0, 4))
    cw, ch = max(int((x1 - x0) * sc) + 2, 2), max(int((y1 - y0) * sc) + 2, 2)
    canvas = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
    used = 0
    for c in shape['contours']:
        if c['fill'] >= len(shape['fills']):
            continue
        f = shape['fills'][c['fill']]
        poly = [((p[0] / 20.0 - x0) * sc, (p[1] / 20.0 - y0) * sc) for p in c['pts']]
        if len(poly) < 3:
            continue
        mask = Image.new('L', (cw, ch), 0)
        ImageDraw.Draw(mask).polygon(poly, fill=255)
        if f['t'] == 'solid':
            canvas.paste(Image.new('RGBA', (cw, ch), f['rgba']), (0, 0), mask)
        elif f['t'] == 'bitmap' and f.get('id') in imgs:
            gx, r0, r1, gy, tx, ty = [v / 20.0 for v in f['matrix']]
            det = gx * gy - r0 * r1
            if abs(det) < 1e-12:
                continue
            a = gy / (det * sc); b = -r1 / (det * sc)
            cc = (gy * (x0 - tx) - r1 * (y0 - ty)) / det
            d = -r0 / (det * sc); e = gx / (det * sc)
            ff = (-r0 * (x0 - tx) + gx * (y0 - ty)) / det
            tex = imgs[f['id']].transform((cw, ch), Image.AFFINE, (a, b, cc, d, e, ff),
                                          resample=Image.BICUBIC, fillcolor=(0, 0, 0, 0))
            canvas.paste(tex, (0, 0), ImageChops.multiply(tex.getchannel('A'), mask))
            used += 1
    return canvas, used


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('swf')
    ap.add_argument('-o', '--out', default='preview.png')
    ap.add_argument('-n', '--count', type=int, default=4)
    ap.add_argument('--height', type=int, default=340)
    a = ap.parse_args()
    full = decompress(open(a.swf, 'rb').read())
    tags = list(swf2rom.tags(full, tag_start(full), len(full)))
    imgs = bm.load_bitmaps(full, tags)
    shapes = []
    for code, body in tags:
        if code not in SHAPE_TAGS:
            continue
        try:
            r = swf2rom.parse_shape(swf2rom.Br(body, 0), full[3], code)
        except Exception:
            continue
        if r.get('contours'):
            shapes.append((body[0] | (body[1] << 8), r))
    scored = []
    for sid, s in shapes:
        tex = sum(1 for f in s['fills'] if f.get('t') == 'bitmap' and f.get('id') in imgs)
        if not tex:
            continue
        img, used = render(s, imgs, a.height)
        if img is not None and used:
            cover = img.getchannel('A').histogram()[255] / float(img.size[0] * img.size[1])
            scored.append((cover, len(s['contours']), sid, img))
    scored.sort(key=lambda t: -t[0])
    pick = scored[:a.count]
    if not pick:
        print('no textured shape rendered')
        return 1
    W = sum(p[3].size[0] + 8 for p in pick)
    H = max(p[3].size[1] for p in pick)
    sheet = Image.new('RGBA', (W, H), (250, 249, 245, 255))
    x = 0
    for cover, nc, sid, img in pick:
        sheet.alpha_composite(img, (x, 0))
        ImageDraw.Draw(sheet).text((x + 6, H - 16), 'id %d' % sid, fill=(110, 100, 90, 255))
        x += img.size[0] + 8
    sheet.convert('RGB').save(a.out)
    print('wrote %s (%dx%d) from %d shapes, %d bitmaps' % (a.out, W, H, len(shapes),
          len([k for k in imgs if isinstance(k, int)])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
