/* Vector layer tests: geometry, fill rules, dither coverage, gradients,
 * transforms, clipping, and a .ppv round trip. Standalone (no harness) so
 * it can also run as its own CTest target. */
#include "ppu16/ppu16.h"
#include "ppu16/ppv.h"

#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#define W 64
#define H 64
#define F(x) ((int32_t)((x) * 65536.0))

static uint16_t fb[W * H];
static unsigned char arena[1 << 20] __attribute__((aligned(8)));
static ppu16_t ppu;
static int fails, checks;

static void ck(int cond, const char *m)
{
    checks++;
    if (!cond) { printf("FAIL %s\n", m); fails++; }
}

static void setup(void)
{
    ppu16_config_t c;
    memset(&c, 0, sizeof c);
    c.width = W; c.height = H; c.mode = PPU16_MODE_TEXT;
    c.flags = PPU16_CF_VECTOR;
    memset(&ppu, 0, sizeof ppu);
    ck(ppu16_init(&ppu, &c, arena, sizeof arena) == PPU16_OK, "init");
    ppu.fx.backdrop = 0;
}

static ppu16_vec_style_t st;
static ppu16_vec_path_t pa;

static void scene(const int32_t *pts, int n, uint8_t rule, uint16_t color)
{
    memset(&st, 0, sizeof st);
    st.kind = PPU16_VF_SOLID; st.rule = rule; st.color = color;
    pa.pts = pts; pa.n = (uint16_t)n; pa.style = 0; pa.xform = NULL;
    ppu.vec.paths = &pa; ppu.vec.path_count = 1;
    ppu.vec.styles = &st; ppu.vec.style_count = 1;
    ppu.vec.view.a = PPU16_FP16_ONE; ppu.vec.view.d = PPU16_FP16_ONE;
    ppu.vec.view.b = ppu.vec.view.c = ppu.vec.view.e = ppu.vec.view.f = 0;
    ppu.vec.priority = 0;
    ppu.vec.win_bits = 0;
    ppu.vec.enabled = 1;
}

static int count_color(uint16_t c)
{
    int n = 0;
    for (int i = 0; i < W * H; i++) if (fb[i] == c) n++;
    return n;
}

static void t_square(void)
{
    static const int32_t p[8] = { F(8),F(8), F(40),F(8), F(40),F(40), F(8),F(40) };
    setup(); scene(p, 4, PPU16_VR_NONZERO, 0xF800);
    ppu16_render_frame(&ppu, fb);
    ck(fb[32 * W + 32] == 0xF800, "square interior filled");
    ck(fb[2 * W + 2] == 0, "square exterior untouched");
    ck(fb[9 * W + 9] == 0xF800, "square second row filled");
    /* 32x32 = 1024 px, edges dithered: allow the AA ring */
    int n = count_color(0xF800);
    ck(n > 980 && n < 1060, "square area within AA tolerance");
}

static void t_edge_dither(void)
{
    static const int32_t p[8] = { F(8.5),F(0), F(40),F(0), F(40),F(64), F(8.5),F(64) };
    setup(); scene(p, 4, PPU16_VR_NONZERO, 0x07E0);
    ppu16_render_frame(&ppu, fb);
    int on = 0;
    for (int y = 0; y < H; y++) on += (fb[y * W + 8] == 0x07E0);
    ck(on > 4 && on < 56, "half-covered column dithers");
    ck(fb[10 * W + 20] == 0x07E0, "interior of shifted square solid");
}

static void t_evenodd(void)
{
    /* Outer square clockwise, inner square clockwise: even-odd leaves a hole. */
    static const int32_t p[16] = {
        F(4),F(4), F(60),F(4), F(60),F(60), F(4),F(60),
        F(20),F(20), F(44),F(20), F(44),F(44), F(20),F(44)
    };
    ppu16_vec_style_t s2;
    ppu16_vec_path_t p2;
    setup();
    memset(&st, 0, sizeof st);
    st.kind = PPU16_VF_SOLID; st.rule = PPU16_VR_EVENODD; st.color = 0x001F;
    memset(&pa, 0, sizeof pa); pa.pts = p; pa.n = 4; pa.style = 0;
    memset(&s2, 0, sizeof s2);
    s2.kind = PPU16_VF_SOLID; s2.rule = PPU16_VR_EVENODD; s2.color = 0x001F;
    memset(&p2, 0, sizeof p2); p2.pts = p + 8; p2.n = 4; p2.style = 0;
    ppu16_vec_style_t styles[1] = { s2 };
    ppu16_vec_path_t paths[2] = { pa, p2 };
    paths[0].style = 0; paths[1].style = 0;
    ppu.vec.paths = paths; ppu.vec.path_count = 2;
    ppu.vec.styles = styles; ppu.vec.style_count = 1;
    ppu.vec.view.a = PPU16_FP16_ONE; ppu.vec.view.d = PPU16_FP16_ONE;
    ppu.vec.enabled = 1;
    ppu16_render_frame(&ppu, fb);
    ck(fb[32 * W + 32] == 0, "even-odd hole is empty");
    ck(fb[10 * W + 10] == 0x001F, "even-odd ring filled");
}

static void t_nonzero_winding(void)
{
    /* Inner square wound the other way, nonzero: also a hole. */
    static const int32_t p[16] = {
        F(4),F(4), F(60),F(4), F(60),F(60), F(4),F(60),
        F(20),F(20), F(20),F(44), F(44),F(44), F(44),F(20)
    };
    ppu16_vec_style_t styles[1];
    ppu16_vec_path_t paths[2];
    setup();
    memset(styles, 0, sizeof styles);
    styles[0].kind = PPU16_VF_SOLID;
    styles[0].rule = PPU16_VR_NONZERO; styles[0].color = 0xFFE0;
    memset(paths, 0, sizeof paths);
    paths[0].pts = p; paths[0].n = 4; paths[0].style = 0;
    paths[1].pts = p + 8; paths[1].n = 4; paths[1].style = 0;
    ppu.vec.paths = paths; ppu.vec.path_count = 2;
    ppu.vec.styles = styles; ppu.vec.style_count = 1;
    ppu.vec.view.a = PPU16_FP16_ONE; ppu.vec.view.d = PPU16_FP16_ONE;
    ppu.vec.enabled = 1;
    ppu16_render_frame(&ppu, fb);
    ck(fb[32 * W + 32] == 0, "nonzero reversed-winding hole is empty");
}

static void t_gradient(void)
{
    static const int32_t p[8] = { F(0),F(0), F(64),F(0), F(64),F(64), F(0),F(64) };
    static uint16_t ramp[PPU16_VEC_RAMP];
    for (int i = 0; i < PPU16_VEC_RAMP; i++) ramp[i] = (uint16_t)(i * 0x0800);
    setup();
    memset(&st, 0, sizeof st);
    st.kind = PPU16_VF_RAMP; st.rule = PPU16_VR_NONZERO;
    st.ramp = ramp;
    st.gx = (int32_t)((PPU16_FP16_ONE * PPU16_VEC_RAMP) / W);
    st.gy = 0; st.t0 = 0;
    pa.pts = p; pa.n = 4; pa.style = 0; pa.xform = NULL;
    ppu.vec.paths = &pa; ppu.vec.path_count = 1;
    ppu.vec.styles = &st; ppu.vec.style_count = 1;
    ppu.vec.view.a = PPU16_FP16_ONE; ppu.vec.view.d = PPU16_FP16_ONE;
    ppu.vec.enabled = 1;
    ppu16_render_frame(&ppu, fb);
    int up = 1;
    for (int x = 1; x < W; x++) if (fb[32 * W + x] < fb[32 * W + x - 1]) up = 0;
    ck(up, "gradient ramps monotonically");
    ck(fb[32 * W + 0] != fb[32 * W + 63], "gradient ends differ");
}

static void t_translate(void)
{
    static const int32_t p[8] = { F(0),F(0), F(8),F(0), F(8),F(8), F(0),F(8) };
    setup(); scene(p, 4, PPU16_VR_NONZERO, 0xF81F);
    ppu.vec.view.e = F(40); ppu.vec.view.f = F(40);
    ppu16_render_frame(&ppu, fb);
    ck(fb[44 * W + 44] == 0xF81F, "translated square lands at offset");
    ck(fb[4 * W + 4] == 0, "origin empty after translation");
}

static void t_clip(void)
{
    static const int32_t p[8] = { F(-20),F(10), F(20),F(10), F(20),F(40), F(-20),F(40) };
    setup(); scene(p, 4, PPU16_VR_NONZERO, 0xFFFF);
    ppu16_render_frame(&ppu, fb);
    ck(fb[20 * W + 0] == 0xFFFF, "negative geometry clips to edge");
    ck(fb[20 * W + 19] == 0xFFFF, "clipped shape keeps interior");
    ck(fb[20 * W + 30] == 0, "clip does not overrun right edge");
}

/* --- .ppv round trip ---------------------------------------------------- */
static unsigned char blob[4096];

static size_t put32(unsigned char *p, unsigned v)
{ p[0]=v&0xFF; p[1]=(v>>8)&0xFF; p[2]=(v>>16)&0xFF; p[3]=(v>>24)&0xFF; return 4; }
static size_t put16(unsigned char *p, unsigned v) { p[0]=v&0xFF; p[1]=(v>>8)&0xFF; return 2; }

static void t_ppv(void)
{
    const unsigned np = 1, ns = 1;
    const unsigned style_off = PPU16_PPV_HDR;
    const unsigned path_off = style_off + ns * PPU16_PPV_STYLE;
    const unsigned xf_off = path_off + np * PPU16_PPV_PATH;
    const unsigned pt_off = xf_off;
    const unsigned total = pt_off + 8 * 4;
    static const int32_t sq[8] = { F(10),F(10), F(30),F(10), F(30),F(30), F(10),F(30) };
    ppu16_ppv_t scene_dec;
    unsigned char *b = blob;

    memset(blob, 0, sizeof blob);
    memcpy(b, "PPV1", 4);
    put16(b + 4, 1); put16(b + 6, np); put16(b + 8, ns); put16(b + 10, 0);
    put32(b + 12, 4); put32(b + 16, style_off); put32(b + 20, path_off);
    put32(b + 24, xf_off); put32(b + 28, pt_off); put32(b + 32, total);
    b[36] = 0; b[37] = 0;
    put32(b + 40, 65536); put32(b + 44, 0); put32(b + 48, 0);
    put32(b + 52, 65536); put32(b + 56, 0); put32(b + 60, 0);
    b[style_off] = PPU16_VF_SOLID;
    b[style_off + 1] = PPU16_VR_NONZERO;
    put16(b + style_off + 4, 0x1234);
    put32(b + path_off, 0);            /* point index */
    put16(b + path_off + 4, 4);        /* n */
    put16(b + path_off + 6, 0);        /* style */
    put32(b + path_off + 8, 0xFFFFFFFFu); /* no xform */
    for (int i = 0; i < 8; i += 2) {
        put32(b + pt_off + i * 4, (unsigned)sq[i]);
        put32(b + pt_off + i * 4 + 4, (unsigned)sq[i + 1]);
    }

    setup();
    ck(ppu16_ppv_decode(blob, total, &scene_dec) == PPU16_OK, "ppv decodes");
    ck(scene_dec.vec.path_count == 1, "ppv path count");
    ck(scene_dec.vec.styles[0].color == 0x1234, "ppv style colour");
    ppu.vec = scene_dec.vec;
    ppu.vec.enabled = 1;
    ppu16_render_frame(&ppu, fb);
    ck(fb[20 * W + 20] == 0x1234, "ppv scene renders");

    ck(ppu16_ppv_decode(blob, total - 8, &scene_dec) == PPU16_E_FMT,
       "truncated ppv rejected");
    blob[0] = 'X';
    ck(ppu16_ppv_decode(blob, total, &scene_dec) == PPU16_E_FMT,
       "bad magic rejected");
}

int main(void)
{
    t_square(); t_edge_dither(); t_evenodd(); t_nonzero_winding();
    t_gradient(); t_translate(); t_clip(); t_ppv();
    printf("vec: %d checks, %d failed\n", checks, fails);
    return fails ? 1 : 0;
}
