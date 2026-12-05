/* ==========================================================================
 * PPU-16 — ppv.h: the .ppv vector asset container.
 * --------------------------------------------------------------------------
 * A .ppv is a sealed, position-independent vector scene: styles, paths,
 * per-path matrices and the object-space point arrays, all little-endian and
 * 4-byte aligned, so a ROM loader can point straight at the blob instead of
 * copying it. ppu16_ppv_decode() validates every offset and count, then
 * fills a caller-owned ppu16_ppv_t that plug into p->vec.
 *
 * Files are produced by tools (tools/vec/svg2ppv.py, tools/swf/swf2rom.py)
 * and are the only vector data the device ever parses.
 * ========================================================================== */
#ifndef PPU16_PPV_H
#define PPU16_PPV_H

#include "types.h"
#include "vec.h"

#ifdef __cplusplus
extern "C" {
#endif

#define PPU16_PPV_MAGIC   "PPV1"
#define PPU16_PPV_VERSION 1
#define PPU16_PPV_HDR     64
#define PPU16_PPV_STYLE   56
#define PPU16_PPV_PATH    16
#define PPU16_PPV_XFORM   24

/* A decoded scene. ~10 KB for 96 paths — declare it static, or place it in
 * PSRAM on parts that have it. Points stay in the blob.                   */
typedef struct {
    ppu16_vec_t        vec;
    ppu16_vec_path_t   paths[PPU16_MAX_VEC_PATHS];
    ppu16_vec_style_t  styles[PPU16_MAX_VEC_PATHS];
    uint16_t           ramps[PPU16_MAX_VEC_PATHS][PPU16_VEC_RAMP];
    ppu16_mat6_t       xf[PPU16_MAX_VEC_PATHS];
    uint16_t           tex_slot[PPU16_MAX_VEC_PATHS];
} ppu16_ppv_t;

/* Validate and bind. `blob` must be 4-byte aligned and outlive the scene.
 * On success out->vec is ready to assign to ppu16_t::vec.                */
ppu16_err_t ppu16_ppv_decode(const void *blob, size_t len, ppu16_ppv_t *out);

/* Point every textured style at its bound texture. The bank lives in ROM
 * (or PSRAM); nothing is copied. Call once after decode, before render. */
void ppu16_ppv_bind_tex(ppu16_ppv_t *out,
                        const ppu16_affine_t *const *bank, uint16_t n);

/* Path-count metadata without decoding, for frame banks.                 */
ppu16_err_t ppu16_ppv_info(const void *blob, size_t len,
                           uint16_t *paths, uint16_t *styles);

#ifdef __cplusplus
}
#endif
#endif /* PPU16_PPV_H */
