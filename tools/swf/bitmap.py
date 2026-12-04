"""SWF raster decoding: the five bitmap definition tags.

Two families share one namespace of character ids, and both are only ever
reachable through a shape's fill style -- SWF has no "place a bitmap" opcode,
so a bitmap that no fill references is invisible and must not be treated as a
rendering failure.

Everything here returns straight (non-premultiplied) RGBA, because a shape can
be drawn more than once through different colour transforms and premultiplying
early would bake one instance's tint into the source pixels.
"""
import io
import struct
import zlib

from PIL import Image

JPEG_TAGS = {6, 8, 21, 35, 90}
LOSSLESS_TAGS = {20, 36}
BITMAP_TAGS = JPEG_TAGS | LOSSLESS_TAGS


def _decode_jpeg(data, tables=None):
    """Decode a JPEG that may be missing its tables, or be PNG/GIF in disguise.

    Flash strips DQT/DHT from DefineBits payloads and keeps them in one shared
    JPEGTables tag, so the two must be spliced: drop the payload's SOI and the
    tables' EOI, join, decode. A stream may also carry the double-EOI signature
    Flash wrote for years; libjpeg stops at the first EOI, so handing it the
    rest is harmless, but anything after EOI must never be treated as pixels.
    """
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        try:
            im = Image.open(io.BytesIO(data)); im.load()
            return im.convert('RGBA'), 'png'
        except Exception:
            return None, 'png-fail'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        try:
            im = Image.open(io.BytesIO(data)); im.seek(0)
            return im.convert('RGBA'), 'gif'
        except Exception:
            return None, 'gif-fail'
    tries = []
    if data[:2] == b'\xff\xd8':
        tries.append(data)
    else:
        tries.append(b'\xff\xd8' + data)
    if tables:
        body = data[2:] if data[:2] == b'\xff\xd8' else data
        head = tables[2:] if tables[:2] == b'\xff\xd8' else tables
        eoi = head.rfind(b'\xff\xd9')
        if eoi >= 0:
            head = head[:eoi]
        tries.append(b'\xff\xd8' + head + body)
        tries.append(b'\xff\xd8' + head + b'\xff\xd8' + body)
    for t in tries:
        try:
            im = Image.open(io.BytesIO(t)); im.load()
            return im.convert('RGBA'), 'jpeg'
        except Exception:
            continue
    return None, 'jpeg-fail'


def _lossless(fmt, w, h, cts, raw):
    """Expand a DefineBitsLossless(2) payload to straight RGBA.

    The two traps: the colour-table field stores the LAST index (a 256-colour
    image says 255), and Lossless2 stores 24-bit pixels as A,R,G,B -- alpha
    first -- while Lossless1 stores pad,R,G,B. Both are one byte off from the
    R,G,B,A order every other SWF colour structure uses.
    """
    out = Image.new('RGBA', (w, h))
    if w <= 0 or h <= 0:
        return None
    if fmt == 3:
        n = (cts if cts is not None else 255) + 1
        n = max(1, min(n, 256))
        if len(raw) < n * 4 and len(raw) >= n * 3:
            ent, rest, step = 3, raw[n * 3:], 3
        else:
            ent, rest, step = 4, raw[n * 4:], 4
        pal = []
        for i in range(n):
            o = i * step
            if o + 3 > len(raw):
                pal.append((0, 0, 0, 255)); continue
            if step == 4:
                pal.append((raw[o], raw[o + 1], raw[o + 2], raw[o + 3]))
            else:
                pal.append((raw[o], raw[o + 1], raw[o + 2], 255))
        idx = rest[:w * h]
        idx = idx + b'\0' * (w * h - len(idx))
        px = [pal[b] if b < len(pal) else (0, 0, 0, 0) for b in idx]
        out.putdata(px)
        return out
    if fmt == 4:
        need = w * h * 2
        d = raw[:need] + b'\0' * max(0, need - len(raw))
        px = []
        for i in range(0, need, 2):
            v = d[i] | (d[i + 1] << 8)
            r = (v >> 10) & 31; g = (v >> 5) & 31; b = v & 31
            px.append((r << 3 | r >> 2, g << 3 | g >> 2, b << 3 | b >> 2, 255))
        out.putdata(px)
        return out
    if fmt == 5:
        need = w * h * 4
        d = raw[:need] + b'\0' * max(0, need - len(raw))
        if cts == 'argb':
            px = [(d[i + 1], d[i + 2], d[i + 3], d[i]) for i in range(0, need, 4)]
        else:
            px = [(d[i + 1], d[i + 2], d[i + 3], 255) for i in range(0, need, 4)]
        out.putdata(px)
        return out
    return None


def load_bitmaps(data, tags_iter):
    """Two passes: JPEGTables may follow the DefineBits that needs it."""
    defs, tables = [], b''
    for code, body in tags_iter:
        if code == 8:
            tables = body[:]
        elif code in BITMAP_TAGS and len(body) >= 2:
            defs.append((code, body))
    out = {}
    infos = {}
    stats = {}
    for code, body in defs:
        cid = body[0] | (body[1] << 8)
        kind = {6: 'bits', 20: 'lossless1', 21: 'jpeg2', 35: 'jpeg3',
                36: 'lossless2', 90: 'jpeg4'}[code]
        img = None
        info = {'kind': kind, 'id': cid}
        try:
            if code in (6, 21):
                img, how = _decode_jpeg(body[2:], tables if code == 6 else None)
                info['enc'] = how
            elif code in (35, 90):
                off = struct.unpack_from('<I', body, 2)[0]
                hdr = 6 if code == 35 else 8
                if code == 90:
                    info['deblock'] = struct.unpack_from('<H', body, 6)[0]
                img_data = body[hdr:hdr + off]
                alpha_raw = body[hdr + off:]
                img, how = _decode_jpeg(img_data, None)
                info['enc'] = how
                if img is not None and alpha_raw:
                    a = zlib.decompress(alpha_raw)
                    if len(a) >= img.size[0] * img.size[1]:
                        alpha = Image.frombytes('L', img.size, a[:img.size[0] * img.size[1]])
                        img.putalpha(alpha)
                        info['alpha'] = True
            else:
                fmt = body[2]
                w = body[3] | (body[4] << 8)
                h = body[5] | (body[6] << 8)
                cts = body[7] if fmt == 3 else None
                raw = zlib.decompress(body[8:] if fmt == 3 else body[7:])
                if code == 36 and fmt == 5:
                    cts = 'argb'
                img = _lossless(fmt, w, h, cts, raw)
                info.update({'fmt': fmt, 'w': w, 'h': h})
        except Exception as e:
            info['error'] = '%s: %s' % (type(e).__name__, e)
        if img is not None:
            out[cid] = img
            info['size'] = img.size
        stats[kind] = stats.get(kind, 0) + 1
        info['ok'] = img is not None
        infos[cid] = info
    out['_stats'] = stats
    out['_info'] = infos
    return out
