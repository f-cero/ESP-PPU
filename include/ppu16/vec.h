/* ==========================================================================
 * PPU-16 — vec.h: the vector layer.
 * --------------------------------------------------------------------------
 * A vector layer is a third kind of drawable: instead of sampling a texture,
 * it fills closed polygons by sweeping an edge list. It is *not* a separate
 * renderer with its own framebuffer — it writes the same per-scanline span
 * the tile and affine layers write, so priority, windows, colour math and
 * brightness all apply to it unchanged.
 *
 * Two decisions make this fit the console model:
 *
 *  1. Everything expensive happens in ppu16_vec_build(), once per frame:
 *     paths are transformed into screen space and bucketed by sub-scanline.
 *     The per-scanline sweep is adds and comparisons only (rule 1).
 *
 *  2. Coverage is resolved by ordered dithering, not by multiplying the
 *     destination. Each pixel receives 0..16 sub-samples (4 sub-scanlines x
 *     4 sub-columns); it lights up when that count beats a 4x4 Bayer
 *     threshold. The result is an anti-aliased edge drawn in the same
 *     period-correct dither the rest of the console already speaks, and the
 *     blend stage stays multiply-free (rule 2).
 *
 * Geometry is 16.16 fixed point in object space; a 6-term matrix per path
 * (and one per layer) places it. Paths are polygons — curves are flattened
 * by the host tools (tools/vec, tools/swf), never on the device.
 * ========================================================================== */
#ifndef PPU16_VEC_H
#define PPU16_VEC_H

#include "types.h"
#include "affine.h"

#ifdef __cplusplus
extern "C" {
#endif

struct ppu16_s;        /* ppu.h defines the full PPU; the layer only needs it */
struct ppu16_affine_s; /* affine.h defines it; only a pointer is stored here */

#ifndef PPU16_MAX_VEC_PATHS
#define PPU16_MAX_VEC_PATHS  96
#endif
#ifndef PPU16_MAX_VEC_EDGES
#define PPU16_MAX_VEC_EDGES  512
#endif
#ifndef PPU16_MAX_VEC_ACTIVE
#define PPU16_MAX_VEC_ACTIVE 64
#endif
#define PPU16_VEC_RAMP       16   /* gradient palette entries, 0..15 */

/* Fill kinds. Ramp fills read style->ramp[(t >> 16) & 15]; t advances by
 * gx per pixel and by gy per scanline — two adds, no multiply.           */
enum { PPU16_VF_SOLID = 0, PPU16_VF_RAMP = 1, PPU16_VF_TEX = 2 };

/* Style flags. */
#define PPU16_VSF_NONE     0x00

/* Fill rules. */
enum { PPU16_VR_NONZERO = 0, PPU16_VR_EVENODD = 1 };

typedef struct {
    uint8_t  kind;          /* PPU16_VF_SOLID / _RAMP                     */
    uint8_t  rule;          /* PPU16_VR_*                                 */
    uint8_t  flags;
    uint8_t  _pad;
    uint16_t color;         /* solid colour, RGB565                       */
    const uint16_t *ramp;   /* 16 entries when kind == RAMP               */
    int32_t  gx;            /* t step per pixel,   16.16                   */
    int32_t  gy;            /* t step per scanline,16.16                   */
    int32_t  t0;            /* t at (x=0, y=0), 16.16; ramp index 0..15<<16*/
    const struct ppu16_affine_s *tex;  /* kind == TEX: bound texture       */
    ppu16_mat6_t uv;        /* kind == TEX: screen px -> texel, 16.16      */
} ppu16_vec_style_t;

typedef struct {
    const int32_t    *pts;  /* 2*n values: x,y, 16.16, object space       */
    uint16_t          n;
    uint16_t          style;/* index into the layer's style table         */
    const ppu16_mat6_t *xform; /* per-path placement, NULL = identity     */
} ppu16_vec_path_t;

typedef struct {
    const ppu16_vec_path_t       *paths;
    const ppu16_vec_style_t      *styles;
    uint16_t                      path_count;
    uint16_t                      style_count;
    ppu16_mat6_t                  view;      /* object -> screen          */
    uint8_t                       priority;  /* 0 front … 3 back          */
    uint8_t                       win_bits;
    uint8_t                       enabled;
    uint8_t                       _pad;
} ppu16_vec_t;

/* One transformed edge. Populated by ppu16_vec_build() in the arena.      */
typedef struct {
    int32_t  dx;        /* x step per sub-scanline, 16.16                 */
    int32_t  ymax;      /* exclusive sub-scanline index                   */
    int32_t  x;         /* x at the current sub-scanline, 16.16           */
    int16_t  next;      /* bucket / active chain, -1 = end                */
    uint16_t path;
    int8_t   dir;       /* +1 downward, -1 upward                         */
    int8_t   _pad;
} ppu16_vec_edge_t;

/* Arena bytes the vector scratch needs for this surface.
 * = edges + sub-scanline buckets + one coverage row.                     */
size_t ppu16_vec_mem_required(uint16_t width, uint16_t height);

/* Transform every path and bucket the edges. Call once per frame after the
 * matrices are set and before rendering; ppu16_render_frame does it for
 * you. Returns the number of edges built (0 if the layer is empty).      */
int ppu16_vec_build(struct ppu16_s *p);

/* Span renderer, called by the compositor (declared here for the tests). */
void ppu16_vec_render_span(struct ppu16_s *p, int y);

/* Sparse update: write one path's matrix without touching the rest. The
 * pointer handed to ppu16_vec_build must stay valid; animations that only
 * move objects pay nothing at build time beyond the transform itself.    */
static inline void ppu16_vec_set_path(ppu16_vec_t *v, ppu16_mat6_t *storage,
                                      unsigned path, const ppu16_mat6_t *m)
{
    if (!v || !storage || path >= v->path_count) return;
    storage[path] = *m;
    /* The path table itself is const from the layer's point of view; the  */
    /* storage array is what the caller reads back into it.               */
    ((ppu16_vec_path_t *)v->paths)[path].xform = m;
}

#ifdef __cplusplus
}
#endif
#endif /* PPU16_VEC_H */
