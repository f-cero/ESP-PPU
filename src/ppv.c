/* ==========================================================================
 * PPU-16 — ppv.c: .ppv validation and binding.
 * --------------------------------------------------------------------------
 * Every field is read byte-by-byte: the blob may come from a cartridge with
 * unknown alignment history, and a hostile/corrupt cart must be rejected
 * before it is turned into pointers. Nothing is copied except style ramps
 * (which the renderer indexes by 8-bit t).
 * ========================================================================== */
#include "ppu16/ppv.h"

#include <string.h>

static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int32_t rds32(const uint8_t *p) { return (int32_t)rd32(p); }

ppu16_err_t ppu16_ppv_info(const void *blob, size_t len,
                           uint16_t *paths, uint16_t *styles)
{
    const uint8_t *b = (const uint8_t *)blob;
    if (!b || len < PPU16_PPV_HDR) return PPU16_E_PARAM;
    if (memcmp(b, PPU16_PPV_MAGIC, 4) != 0) return PPU16_E_FMT;
    if (rd16(b + 4) != PPU16_PPV_VERSION) return PPU16_E_FMT;
    if (rd32(b + 32) != (uint32_t)len) return PPU16_E_FMT;
    if (paths)  *paths  = rd16(b + 6);
    if (styles) *styles = rd16(b + 8);
    return PPU16_OK;
}

ppu16_err_t ppu16_ppv_decode(const void *blob, size_t len, ppu16_ppv_t *out)
{
    const uint8_t *b = (const uint8_t *)blob;
    uint16_t np, ns;
    uint32_t style_off, path_off, xf_off, pt_off, pt_count;

    if (!b || !out) return PPU16_E_PARAM;
    if (len < PPU16_PPV_HDR || ((uintptr_t)b & 3u) != 0) return PPU16_E_PARAM;
    if (memcmp(b, PPU16_PPV_MAGIC, 4) != 0) return PPU16_E_FMT;
    if (rd16(b + 4) != PPU16_PPV_VERSION) return PPU16_E_FMT;
    if (rd32(b + 32) != (uint32_t)len) return PPU16_E_FMT;

    np      = rd16(b + 6);
    ns      = rd16(b + 8);
    pt_count = rd32(b + 12);
    style_off = rd32(b + 16);
    path_off  = rd32(b + 20);
    xf_off    = rd32(b + 24);
    pt_off    = rd32(b + 28);

    if (np > PPU16_MAX_VEC_PATHS || ns > PPU16_MAX_VEC_PATHS) return PPU16_E_RANGE;
    if (pt_count > 65535u) return PPU16_E_RANGE;
    if (style_off > len || path_off > len || xf_off > len || pt_off > len)
        return PPU16_E_FMT;
    if ((uint64_t)style_off + (uint64_t)ns * PPU16_PPV_STYLE > len) return PPU16_E_FMT;
    if ((uint64_t)path_off + (uint64_t)np * PPU16_PPV_PATH > len) return PPU16_E_FMT;
    if ((uint64_t)pt_off + (uint64_t)pt_count * 8u > len) return PPU16_E_FMT;

    memset(out, 0, sizeof *out);

    for (uint16_t i = 0; i < ns; i++) {
        const uint8_t *s = b + style_off + (size_t)i * PPU16_PPV_STYLE;
        ppu16_vec_style_t *st = &out->styles[i];
        st->kind  = s[0];
        st->rule  = s[1];
        st->flags = s[2];
        st->color = rd16(s + 4);
        for (int k = 0; k < PPU16_VEC_RAMP; k++)
            out->ramps[i][k] = rd16(s + 8 + (size_t)k * 2u);
        st->ramp = (st->kind == PPU16_VF_RAMP && s[0] <= PPU16_VF_RAMP)
                   ? out->ramps[i] : NULL;
        st->gx = rds32(s + 40);
        st->gy = rds32(s + 44);
        st->t0 = rds32(s + 48);
        if (st->kind == PPU16_VF_TEX) {
            /* Textures are run-time addresses (mip + palette), never file
             * offsets, so the file carries only the slot and the matrix. */
            out->tex_slot[i] = rd16(s + 8);
            st->uv.a = rds32(s + 12); st->uv.b = rds32(s + 16);
            st->uv.c = rds32(s + 20); st->uv.d = rds32(s + 24);
            st->uv.e = rds32(s + 28); st->uv.f = rds32(s + 32);
            st->tex = NULL;
        }
    }

    for (uint16_t i = 0; i < np; i++) {
        const uint8_t *p = b + path_off + (size_t)i * PPU16_PPV_PATH;
        ppu16_vec_path_t *pa = &out->paths[i];
        uint32_t idx = rd32(p);
        int32_t  xf = rds32(p + 8);
        uint16_t n = rd16(p + 4);
        uint16_t style = rd16(p + 6);

        if (style >= ns) return PPU16_E_FMT;
        if (n < 3 || n > 4096) return PPU16_E_FMT;
        if ((uint64_t)idx + n > pt_count) return PPU16_E_FMT;

        pa->pts = (const int32_t *)(b + pt_off) + (size_t)idx * 2u;
        pa->n = n;
        pa->style = style;
        pa->xform = NULL;

        if (xf >= 0) {
            if ((uint64_t)xf_off + ((uint64_t)xf + 1u) * PPU16_PPV_XFORM > len)
                return PPU16_E_FMT;
            {
                const uint8_t *m = b + xf_off + (size_t)xf * PPU16_PPV_XFORM;
                out->xf[i].a = rds32(m);      out->xf[i].b = rds32(m + 4);
                out->xf[i].c = rds32(m + 8);  out->xf[i].d = rds32(m + 12);
                out->xf[i].e = rds32(m + 16); out->xf[i].f = rds32(m + 20);
                pa->xform = &out->xf[i];
            }
        }
    }

    out->vec.paths = out->paths;
    out->vec.styles = out->styles;
    out->vec.path_count = np;
    out->vec.style_count = ns;
    out->vec.view.a = rds32(b + 40); out->vec.view.b = rds32(b + 44);
    out->vec.view.c = rds32(b + 48); out->vec.view.d = rds32(b + 52);
    out->vec.view.e = rds32(b + 56); out->vec.view.f = rds32(b + 60);
    out->vec.priority = b[36];
    out->vec.win_bits = b[37];
    out->vec.enabled = 1;
    return PPU16_OK;
}

void ppu16_ppv_bind_tex(ppu16_ppv_t *out,
                        const ppu16_affine_t *const *bank, uint16_t n)
{
    if (!out || !bank) return;
    for (uint16_t i = 0; i < out->vec.style_count && i < PPU16_MAX_VEC_PATHS; i++) {
        ppu16_vec_style_t *st = &out->styles[i];
        if (st->kind != PPU16_VF_TEX) continue;
        uint16_t slot = out->tex_slot[i];
        st->tex = (slot < n) ? bank[slot] : NULL;
    }
}
