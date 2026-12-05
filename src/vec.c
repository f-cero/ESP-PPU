/* ==========================================================================
 * PPU-16 — vec.c: the scanline vector rasterizer.
 * --------------------------------------------------------------------------
 * Cost model (why this is shaped the way it is):
 *
 *   build   O(paths * points) — once per frame, transforms + buckets.
 *   line    O(active edges * 4) — 4 sub-scanlines, each a sorted sweep of
 *           the active list; x advances by a precomputed delta (adds only).
 *   fill    one coverage add per pixel per sub-scanline (no multiply).
 *
 * Coverage is accumulated 0..16 and resolved against a 4x4 Bayer matrix at
 * the end of the line, so the destination is never scaled — the console
 * dither *is* the alpha channel.
 * ========================================================================== */
#include "ppu16/ppu16.h"

#include <string.h>

static const uint8_t s_bayer[16] = {
     0,  8,  2, 10,
    12,  4, 14,  6,
     3, 11,  1,  9,
    15,  7, 13,  5
};

size_t ppu16_vec_mem_required(uint16_t width, uint16_t height)
{
    size_t n = (size_t)PPU16_MAX_VEC_EDGES * sizeof(ppu16_vec_edge_t);
    n += ((size_t)height * 4u + 1u) * sizeof(int16_t);   /* sub-scanline buckets */
    n += ((size_t)width + 3u) & ~(size_t)3u;             /* coverage row         */
    return n;
}

static inline int32_t fp_mul(int32_t a, int32_t b)
{
    return (int32_t)(((int64_t)a * b) >> 16);
}

/* screen = view * path, both 16.16 six-term matrices. */
static void mul6(ppu16_mat6_t *o, const ppu16_mat6_t *v, const ppu16_mat6_t *m)
{
    o->a = fp_mul(v->a, m->a) + fp_mul(v->b, m->c);
    o->b = fp_mul(v->a, m->b) + fp_mul(v->b, m->d);
    o->c = fp_mul(v->c, m->a) + fp_mul(v->d, m->c);
    o->d = fp_mul(v->c, m->b) + fp_mul(v->d, m->d);
    o->e = fp_mul(v->a, m->e) + fp_mul(v->b, m->f) + v->e;
    o->f = fp_mul(v->c, m->e) + fp_mul(v->d, m->f) + v->f;
}

static inline int32_t clamp24(int64_t v)
{
    if (v >  (int64_t)1 << 24) return  (int32_t)1 << 24;
    if (v < -((int64_t)1 << 24)) return -((int32_t)1 << 24);
    return (int32_t)v;
}

/* ceil(y * 4 / 65536): sub-scanline index containing the point, rounded up. */
static inline int sub_ceil(int32_t y)
{
    return (int)(((int64_t)y * 4 + 65535) >> 16);
}

static void add_edge(ppu16_t *p, int subs, int32_t x0, int32_t y0,
                     int32_t x1, int32_t y1, uint16_t path)
{
    if (y0 == y1) return;                       /* horizontal: no crossings */
    if (p->vedge_n >= p->vedge_cap) return;

    int8_t dir = 1;
    if (y0 > y1) {                     /* normalise: y0 < y1, remember side */
        int32_t t;
        t = x0; x0 = x1; x1 = t;
        t = y0; y0 = y1; y1 = t;
        dir = -1;
    }
    int s0 = sub_ceil(y0);
    int s1 = sub_ceil(y1);
    if (s0 < 0) s0 = 0;
    if (s1 > subs) s1 = subs;
    if (s1 <= s0) return;

    /* x per sub-scanline: (dx/dy) >> 2 in 16.16. */
    int32_t dx = (int32_t)(((((int64_t)(x1 - x0)) << 16) / (y1 - y0)) >> 2);
    int64_t delta = ((int64_t)s0 << 16) - ((int64_t)y0 * 4);
    int32_t x = x0 + (int32_t)(((int64_t)dx * delta) >> 16);

    ppu16_vec_edge_t *e = &p->vedge[p->vedge_n];
    e->dx = dx;
    e->ymax = s1;
    e->x = x;
    e->path = path;
    e->dir = dir;
    e->_pad = 0;
    e->next = p->vbucket[s0];
    p->vbucket[s0] = (int16_t)p->vedge_n;
    p->vedge_n++;
}

int ppu16_vec_build(ppu16_t *p)
{
    const ppu16_vec_t *v;
    int H, subs;

    if (!p) return 0;
    v = &p->vec;
    if (!v->enabled || !v->paths || v->path_count == 0 || !p->vedge) return 0;

    H = p->cfg.height;
    subs = H * 4;
    memset(p->vbucket, 0xFF, ((size_t)subs + 1u) * sizeof(int16_t));
    p->vedge_n = 0;
    p->vactive_n = 0;

    for (unsigned i = 0; i < v->path_count && i < PPU16_MAX_VEC_PATHS; i++) {
        const ppu16_vec_path_t *pa = &v->paths[i];
        ppu16_mat6_t M;
        if (!pa->pts || pa->n < 3) continue;
        if (pa->xform) mul6(&M, &v->view, pa->xform);
        else           M = v->view;

        for (unsigned k = 0; k < pa->n; k++) {
            unsigned k2 = (k + 1u == pa->n) ? 0u : k + 1u;
            const int32_t *a = &pa->pts[(size_t)k * 2u];
            const int32_t *b = &pa->pts[(size_t)k2 * 2u];
            int32_t x0 = clamp24((int64_t)fp_mul(M.a, a[0]) + fp_mul(M.b, a[1]) + M.e);
            int32_t y0 = clamp24((int64_t)fp_mul(M.c, a[0]) + fp_mul(M.d, a[1]) + M.f);
            int32_t x1 = clamp24((int64_t)fp_mul(M.a, b[0]) + fp_mul(M.b, b[1]) + M.e);
            int32_t y1 = clamp24((int64_t)fp_mul(M.c, b[0]) + fp_mul(M.d, b[1]) + M.f);
            add_edge(p, subs, x0, y0, x1, y1, (uint16_t)i);
        }
    }
    return (int)p->vedge_n;
}

/* Fill [xa, xb) with the winning path's style, accumulating coverage.     */
static void fill_seg(ppu16_t *p, int y, int winner, int32_t xa, int32_t xb,
                     uint8_t *cov, int *xmin, int *xmax)
{
    const ppu16_vec_t *v = &p->vec;
    const int W = p->cfg.width;
    int32_t lo = xa < 0 ? 0 : xa;
    int32_t hi = xb > (int32_t)((unsigned)W << 16) ? (int32_t)((unsigned)W << 16) : xb;
    int px0, px1;

    if (hi <= lo) return;
    px0 = (int)(lo >> 16);
    px1 = (int)((hi - 1) >> 16);
    if (px0 < 0) px0 = 0;
    if (px1 >= W) px1 = W - 1;
    if (px1 < px0) return;

    {
        const ppu16_vec_style_t *st = &v->styles[winner];

        if (st->kind == PPU16_VF_TEX && st->tex) {
            /* Two multiplies per SPAN (not per pixel) to reach the span
             * origin, then two adds a pixel. Same shape as the ramp walk,
             * so the no-multiply-inner-loop rule still holds.            */
            int64_t u = (int64_t)st->uv.a * px0 + (int64_t)st->uv.b * y + st->uv.e;
            int64_t v = (int64_t)st->uv.c * px0 + (int64_t)st->uv.d * y + st->uv.f;
            for (int x = px0; x <= px1; x++) {
                p->span_color[x] = ppu16_affine_texel(st->tex, 0, (int32_t)u, (int32_t)v);
                u += st->uv.a;
                v += st->uv.c;
            }
        } else if (st->kind == PPU16_VF_RAMP && st->ramp) {
            int64_t t = (int64_t)st->t0 + (int64_t)st->gy * y +
                        (int64_t)st->gx * px0;
            for (int x = px0; x <= px1; x++) {
                int32_t idx = (int32_t)(t >> 16);
                if (idx < 0) idx = 0;
                if (idx > PPU16_VEC_RAMP - 1) idx = PPU16_VEC_RAMP - 1;
                p->span_color[x] = st->ramp[idx];
                t += st->gx;
            }
        } else {
            uint16_t c = st->color;
            for (int x = px0; x <= px1; x++) p->span_color[x] = c;
        }
    }

    /* Horizontal sub-columns (4 per pixel), vertical handled by the caller. */
    if (px0 == px1) {
        int32_t w = (hi - lo) >> 14;
        cov[px0] = (uint8_t)(cov[px0] + (w > 4 ? 4 : w));
    } else {
        int32_t a = (((int32_t)px0 + 1) << 16) - lo;
        int32_t b = hi - ((int32_t)px1 << 16);
        cov[px0] = (uint8_t)(cov[px0] + (a >> 14));
        cov[px1] = (uint8_t)(cov[px1] + (b >> 14));
        for (int x = px0 + 1; x < px1; x++) cov[x] = (uint8_t)(cov[x] + 4);
    }

    if (px0 < *xmin) *xmin = px0;
    if (px1 > *xmax) *xmax = px1;
}

/* One sub-scanline: activate nothing (caller did), sweep crossings.      */
static void sweep(ppu16_t *p, int y, uint8_t *cov, int *xmin, int *xmax)
{
    const ppu16_vec_t *v = &p->vec;
    uint8_t wind[PPU16_MAX_VEC_PATHS];
    uint64_t lo = 0, hi = 0;

    memset(wind, 0, sizeof wind);

    for (int j = 0; j < p->vactive_n; j++) {
        const ppu16_vec_edge_t *e = &p->vedge[p->vactive[j]];
        unsigned path = e->path;
        int32_t x = e->x;

        /* Winding is accumulated per STYLE, not per path: a shape with a
         * hole is several contours that share one fill, and the hole only
         * appears if those contours are counted together.                */
        {
            unsigned sidx = v->paths[path].style;
            if (path < PPU16_MAX_VEC_PATHS && sidx < v->style_count) {
                const ppu16_vec_style_t *st = &v->styles[sidx];
                int inside;
                wind[sidx] = (uint8_t)(wind[sidx] + e->dir);
                inside = (st->rule == PPU16_VR_EVENODD) ? (wind[sidx] & 1)
                                                        : (wind[sidx] != 0);
                if (sidx < 64) {
                    uint64_t bit = (uint64_t)1 << sidx;
                    lo = inside ? (lo | bit) : (lo & ~bit);
                } else {
                    uint64_t bit = (uint64_t)1 << (sidx - 64u);
                    hi = inside ? (hi | bit) : (hi & ~bit);
                }
            }
        }
        if (j + 1 >= p->vactive_n) break;
        if (!lo && !hi) continue;

        int winner = hi ? 64 + (63 - __builtin_clzll(hi))
                        :      (63 - __builtin_clzll(lo));
        fill_seg(p, y, winner, x, p->vedge[p->vactive[j + 1]].x, cov, xmin, xmax);
    }
}

void ppu16_vec_render_span(ppu16_t *p, int y)
{
    const int W = p->cfg.width;
    const int subs = p->cfg.height * 4;
    uint8_t *cov;
    int xmin = W, xmax = -1;

    p->span_x0 = 0;
    p->span_x1 = 0;

    if (!p->vec.enabled || !p->vec.paths || p->vec.path_count == 0 ||
        !p->vedge || !p->vcov) return;

    cov = p->vcov;
    memset(cov, 0, (size_t)W);

    for (int s = 0; s < 4; s++) {
        int sl = y * 4 + s;

        if (sl < 0 || sl > subs) continue;

        /* Activate the bucket, remembering it stays in the active list.  */
        for (int e = p->vbucket[sl]; e >= 0; e = p->vedge[e].next) {
            if (p->vactive_n < PPU16_MAX_VEC_ACTIVE)
                p->vactive[p->vactive_n++] = (int16_t)e;
        }

        /* Retire edges that ended above this sub-scanline.               */
        {
            int n = 0;
            for (int i = 0; i < p->vactive_n; i++) {
                int e = p->vactive[i];
                if (p->vedge[e].ymax > sl) p->vactive[n++] = (int16_t)e;
            }
            p->vactive_n = n;
        }

        /* Insertion sort by x — nearly sorted between sub-scanlines.     */
        for (int i = 1; i < p->vactive_n; i++) {
            int16_t key = p->vactive[i];
            int32_t kx = p->vedge[key].x;
            int j = i - 1;
            while (j >= 0 && p->vedge[p->vactive[j]].x > kx) {
                p->vactive[j + 1] = p->vactive[j];
                j--;
            }
            p->vactive[j + 1] = key;
        }

        sweep(p, y, cov, &xmin, &xmax);

        for (int i = 0; i < p->vactive_n; i++) {
            ppu16_vec_edge_t *e = &p->vedge[p->vactive[i]];
            e->x += e->dx;
        }
    }

    if (xmax < xmin) return;

    /* Resolve coverage against the dither matrix.                        */
    {
        int row = (y & 3) << 2;
        for (int x = xmin; x <= xmax; x++) {
            uint8_t c = cov[x];
            if (c > 16) c = 16;
            p->span_opaque[x] = (uint8_t)(c > s_bayer[row | (x & 3)]);
        }
        p->span_x0 = (int16_t)xmin;
        p->span_x1 = (int16_t)(xmax + 1);
    }
}
