/* ppv_render — load a .ppv (+ optional textures.tex), render one frame, PPM. */
#include "ppu16/ppu16.h"
#include "ppu16/ppv.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static unsigned char *slurp(const char *p, size_t *n)
{
    FILE *f = fopen(p, "rb"); unsigned char *b; long sz;
    if (!f) return NULL;
    fseek(f, 0, SEEK_END); sz = ftell(f); fseek(f, 0, SEEK_SET);
    if (sz <= 0) { fclose(f); return NULL; }
    b = malloc((size_t)sz + 8);
    if (!b) { fclose(f); return NULL; }
    if (fread(b, 1, (size_t)sz, f) != (size_t)sz) { fclose(f); free(b); return NULL; }
    fclose(f); *n = (size_t)sz; return b;
}

#define MAXTEX 16

int main(int argc, char **argv)
{
    unsigned char *blob; size_t len;
    static ppu16_ppv_t scene; static ppu16_t ppu;
    ppu16_config_t cfg; uint16_t *fb; FILE *out;
    int W = 240, H = 180;
    static ppu16_affine_t L[MAXTEX];
    static const ppu16_affine_t *bank[MAXTEX];
    unsigned ntex = 0;

    if (argc < 3) { fprintf(stderr, "usage: ppv_render scene.ppv out.ppm [w h] [bg]\n"); return 2; }
    if (argc >= 5) { W = atoi(argv[3]); H = atoi(argv[4]); }
    blob = slurp(argv[1], &len);
    if (!blob) { fprintf(stderr, "cannot read %s\n", argv[1]); return 2; }
    if (ppu16_ppv_decode(blob, len, &scene) != PPU16_OK) {
        fprintf(stderr, "bad .ppv\n"); return 3;
    }

    /* textures.tex sits beside the scene */
    {
        char tp[4096]; const char *slash = strrchr(argv[1], '/');
        size_t plen = slash ? (size_t)(slash - argv[1]) + 1 : 0;
        size_t tex; 
        memcpy(tp, argv[1], plen); strcpy(tp + plen, "textures.tex");
        if (access(tp, 4) != 0) {            /* also accept the out-dir root */
            size_t n = plen;
            while (n > 0 && tp[n-1] != '/') n--;
            if (n > 0) n--;                  /* strip "assets/" */
            while (n > 0 && tp[n-1] != '/') n--;
            if (n == 0) n = 0;
            strcpy(tp + n, "textures.tex");
        }
        tex = 0;
        if (access(tp, 4) == 0) {
            size_t tl; unsigned char *tb = slurp(tp, &tl);
            if (tb && tl > 6 && memcmp(tb, "TEX1", 4) == 0) {
                unsigned n = (unsigned)(tb[4] | (tb[5] << 8));
                size_t off = 6;
                for (unsigned i = 0; i < n && i < MAXTEX; i++) {
                    uint16_t *pal = malloc(512);
                    uint8_t *idx = malloc(65536);
                    if (!pal || !idx || off + 2 + 512 + 65536 > tl) { free(pal); free(idx); break; }
                    off += 2;                       /* bitmap id, unused here */
                    memcpy(pal, tb + off, 512); off += 512;
                    memcpy(idx, tb + off, 65536); off += 65536;
                    memset(&L[i], 0, sizeof L[i]);
                    L[i].mip[0] = idx;
                    L[i].palette = pal;
                    L[i].flags = PPU16_AF_WRAP;
                    bank[i] = &L[i];
                }
                ntex = n < MAXTEX ? n : MAXTEX;
            }
            free(tb);
        }
        tex = tex; /* silence */
    }
    ppu16_ppv_bind_tex(&scene, bank, (uint16_t)ntex);

    memset(&cfg, 0, sizeof cfg);
    cfg.width = (uint16_t)W; cfg.height = (uint16_t)H;
    cfg.mode = PPU16_MODE_AFFINE; cfg.flags = PPU16_CF_VECTOR;
    {
        static unsigned char arena[1 << 20] __attribute__((aligned(8)));
        if (ppu16_init(&ppu, &cfg, arena, sizeof arena) != PPU16_OK) {
            fprintf(stderr, "init failed\n"); return 3;
        }
    }
    ppu.vec = scene.vec; ppu.vec.enabled = 1;
    ppu.fx.backdrop = (uint16_t)(argc >= 6 ? atoi(argv[5]) : 0x0000);

    fb = malloc((size_t)W * (size_t)H * 2);
    if (!fb) return 3;
    ppu16_render_frame(&ppu, fb);

    out = fopen(argv[2], "wb");
    if (!out) { fprintf(stderr, "cannot write %s\n", argv[2]); return 3; }
    fprintf(out, "P6\n%d %d\n255\n", W, H);
    for (int i = 0; i < W * H; i++) {
        uint16_t c = fb[i]; unsigned char px[3];
        px[0] = (unsigned char)(((c >> 11) & 0x1F) * 255 / 31);
        px[1] = (unsigned char)(((c >> 5) & 0x3F) * 255 / 63);
        px[2] = (unsigned char)((c & 0x1F) * 255 / 31);
        fwrite(px, 1, 3, out);
    }
    fclose(out);
    printf("%s: %u paths, %u styles, %d edges, %u textures\n", argv[1],
           scene.vec.path_count, scene.vec.style_count, ppu.vedge_n, ntex);
    free(fb); free(blob);
    return 0;
}
