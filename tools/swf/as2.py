#!/usr/bin/env python3
"""AVM1 (ActionScript 2) -> Mosaic game-logic C.

swf2rom used to count ActionScript opcodes and give up. That is useless for a
game, because a Flash game's behaviour *is* its scripts. This pass translates
the subset that changes what the player sees or what the game remembers --
timeline jumps, tweens, clip events (hover/press), variables, arrays and
function calls -- and reports every opcode it could not model, per block, so a
port cannot silently lose a mechanic.

The output is straight C against a small tagged-value runtime, not an AVM1
interpreter: no eval, no bytecode on the device, no heap. A game module calls
swf_on_frame() from its display tick and swf_on_clip() from its input path.

Frames are 1-based, matching Flash.
"""
import re

# ---------------------------------------------------------------- values --
class _Undef:
    def __repr__(self): return 'undefined'

UNDEF = _Undef()


class Bad(Exception):
    pass


# opcode -> (name, fixed operand length or None when variable)
OPS = {
    0x04: ('NextFrame', 0), 0x05: ('PrevFrame', 0), 0x06: ('Play', 0),
    0x07: ('Stop', 0), 0x08: ('ToggleQuality', 0), 0x09: ('StopSounds', 0),
    0x0A: ('Add', 0), 0x0B: ('Subtract', 0), 0x0C: ('Multiply', 0),
    0x0D: ('Divide', 0), 0x0E: ('Equals', 0), 0x0F: ('Less', 0),
    0x10: ('And', 0), 0x11: ('Or', 0), 0x12: ('Not', 0),
    0x13: ('StringEquals', 0), 0x14: ('StringLength', 0), 0x15: ('StringExtract', 0),
    0x17: ('Pop', 0), 0x18: ('ToInteger', 0),
    0x1C: ('GetVariable', 0), 0x1D: ('SetVariable', 0),
    0x20: ('SetTarget2', 0), 0x21: ('StringAdd', 0), 0x22: ('GetProperty', 0),
    0x23: ('SetProperty', 0), 0x24: ('CloneSprite', 0), 0x25: ('RemoveSprite', 0),
    0x26: ('Trace', 0), 0x27: ('StartDrag', 0), 0x28: ('EndDrag', 0),
    0x29: ('StringLess', 0), 0x30: ('RandomNumber', 0), 0x34: ('GetTime', 0),
    0x3A: ('Delete', 0), 0x3B: ('Delete2', 0), 0x3C: ('DefineLocal', 0),
    0x3D: ('CallFunction', 0), 0x3E: ('Return', 0), 0x3F: ('Modulo', 0),
    0x40: ('NewObject', 0), 0x41: ('DefineLocal2', 0), 0x42: ('InitArray', 0),
    0x43: ('InitObject', 0), 0x44: ('TypeOf', 0), 0x45: ('TargetPath', 0),
    0x46: ('Enumerate', 0), 0x47: ('Add2', 0), 0x48: ('Less2', 0),
    0x49: ('Equals2', 0), 0x4A: ('ToNumber', 0), 0x4B: ('ToString', 0),
    0x4C: ('PushDuplicate', 0), 0x4D: ('StackSwap', 0), 0x4E: ('GetMember', 0),
    0x4F: ('SetMember', 0), 0x50: ('Increment', 0), 0x51: ('Decrement', 0),
    0x52: ('CallMethod', 0), 0x53: ('NewMethod', 0), 0x54: ('InstanceOf', 0),
    0x55: ('Enumerate2', 0),
    0x60: ('BitAnd', 0), 0x61: ('BitLShift', 0), 0x62: ('BitOr', 0),
    0x63: ('BitRShift', 0), 0x64: ('BitURShift', 0), 0x65: ('BitXor', 0),
    0x66: ('StrictEquals', 0), 0x67: ('Greater', 0), 0x68: ('StringGreater', 0),
    0x81: ('GotoFrame', 2), 0x83: ('GetURL', None), 0x88: ('ConstantPool', None),
    0x8A: ('WaitForFrame', 3), 0x8B: ('SetTarget', 0), 0x8C: ('GotoFrame2', None),
    0x8E: ('DefineFunction2', None), 0x94: ('With', 2), 0x96: ('Push', None),
    0x99: ('Jump', 2), 0x9A: ('GetURL2', 1), 0x9B: ('DefineFunction', None),
    0x9D: ('If', 2), 0x9E: ('Call', 0), 0x9F: ('GotoLabel', 0),
}

PROPS = {'_x': 'MS_X', '_y': 'MS_Y', '_xscale': 'MS_XSCALE',
         '_yscale': 'MS_YSCALE', '_rotation': 'MS_ROT', '_alpha': 'MS_ALPHA',
         '_visible': 'MS_VIS', '_width': 'MS_W', '_height': 'MS_H',
         '_currentframe': 'MS_CFRAME', '_xmouse': 'MS_XMOUSE',
         '_ymouse': 'MS_YMOUSE', '_name': 'MS_NAME', '_totalframes': 'MS_TOTAL'}


def _zstr(b, p):
    e = b.index(b'\0', p)
    return b[p:e].decode('latin1'), e + 1


def _push_vals(b, p):
    """Push carries no length: it runs until a byte that cannot be a pushed
    type. Opcodes 0x04..0x09 are <= 9 and remain ambiguous, which is why
    Flash emits Push records so their tail is a value, not an opcode."""
    """Decode a Push record's operand list. Constant-pool refs come back as
    ('cp', index) and are resolved by the caller, which has the pool."""
    out = []
    while p < len(b):
        t = b[p]
        p += 1
        if t == 0:
            n = int.from_bytes(b[p:p + 4], 'little')
            p += 4
            out.append(b[p:p + max(n - 1, 0)].decode('latin1'))
            p += n
        elif t == 1:
            import struct
            out.append(struct.unpack_from('<f', b, p)[0]); p += 4
        elif t == 2:
            out.append(None)
        elif t == 3:
            out.append(UNDEF)
        elif t == 4:
            out.append(('reg', b[p])); p += 1
        elif t == 5:
            out.append(1.0 if b[p] else 0.0); p += 1
        elif t == 6:
            import struct
            out.append(struct.unpack_from('<d', b, p)[0]); p += 8
        elif t == 7:
            import struct
            out.append(float(struct.unpack_from('<i', b, p)[0])); p += 4
        elif t in (8, 9):
            n = 1 if t == 8 else 2
            out.append(('cp', int.from_bytes(b[p:p + n], 'little'))); p += n
        else:
            p -= 1               # an opcode, not a value: end of the record
            break
    return out, p


def disasm(code):
    """Linear sweep. Returns (insns, cpool). Raises Bad on a truncated record,
    which is how a corrupt .swf surfaces."""
    ins, cpool = [], []
    p = 0
    while p < len(code):
        start = p
        op = code[p]
        p += 1
        name, fixed = OPS.get(op, ('0x%02X' % op, 0))
        if op == 0:
            break
        if name == 'Push':
            vals, p = _push_vals(code, p)
            ins.append({'a': start, 'op': op, 'n': name, 'p': vals,
                        'len': p - start})
            continue
        if name == 'ConstantPool':
            cnt = int.from_bytes(code[p:p + 2], 'little'); p += 2
            for _ in range(cnt):
                s, p = _zstr(code, p)
                cpool.append(s)
            ins.append({'a': start, 'op': op, 'n': name, 'p': None, 'len': 0})
            continue
        if fixed is None:
            if name in ('DefineFunction', 'DefineFunction2', 'GotoFrame2', 'GetURL'):
                # Variable records: handled as opaque; reported, not translated.
                ins.append({'a': start, 'op': op, 'n': name, 'p': None, 'len': 0, 'raw': code[p:]})
                break
            ins.append({'a': start, 'op': op, 'n': name, 'p': None, 'len': 0})
            break
        body = code[p:p + fixed]
        p += fixed
        if len(body) < fixed:
            raise Bad('%s truncated' % name)
        ins.append({'a': start, 'op': op, 'n': name, 'p': body, 'len': 1 + fixed})
    return ins, cpool


def _lit(v, cpool):
    if v is None:
        return 'ms_null()'
    if v is UNDEF:
        return 'ms_undef()'
    if isinstance(v, tuple) and v[0] == 'cp':
        s = cpool[v[1]] if v[1] < len(cpool) else ''
        return 'ms_str("%s")' % s.replace('\\', '\\\\').replace('"', '\\"')
    if isinstance(v, tuple) and v[0] == 'reg':
        return 'R%d' % v[1]
    if isinstance(v, str):
        return 'ms_str("%s")' % v.replace('\\', '\\\\').replace('"', '\\"')
    if isinstance(v, float) and v == int(v):
        return 'ms_num(%d)' % int(v)
    return 'ms_num(%r)' % v


BIN = {'Add': 'ms_add', 'Add2': 'ms_add', 'Subtract': 'ms_sub',
       'Multiply': 'ms_mul', 'Divide': 'ms_div', 'Modulo': 'ms_mod',
       'Equals': 'ms_eq', 'Equals2': 'ms_eq', 'StrictEquals': 'ms_eq',
       'Less': 'ms_lt', 'Less2': 'ms_lt', 'And': 'ms_and', 'Or': 'ms_or'}


class Block:
    """One action record (frame script, clip event, or button event)."""

    def __init__(self, kind, code, frame=0, depth=0, event='', clip=''):
        self.kind, self.code = kind, code
        self.frame, self.depth, self.event, self.clip = frame, depth, event, clip
        self.st = []          # symbolic expression stack
        self.out = []         # C statements
        self.globals = set()
        self.unsupported = {}
        self.tweens = 0
        self.frame_jumps = []
        self.labels = set()

    # --- emission helpers ---
    def emit(self, s, ind=1):
        self.out.append('    ' * ind + s + ';')

    def name(self):
        if self.kind == 'frame':
            return 'swf_frame_%d' % self.frame
        if self.kind == 'clip':
            return 'swf_clip_%s_%d' % (re.sub(r'\W', '', self.event).lower(), self.depth)
        return 'swf_btn_%d' % self.depth

    def note(self, op):
        self.unsupported[op] = self.unsupported.get(op, 0) + 1

    # --- stack ---
    def pop(self):
        return self.st.pop() if self.st else 'ms_undef()'

    def var(self, nm):
        if nm.startswith('_root.') or nm.startswith('_level0.'):
            nm = nm.split('.', 1)[1]
        key = 'G_' + re.sub(r'\W', '_', nm)
        self.globals.add(key)
        return key

    def translate(self):
        ins, cpool = disasm(self.code)
        # Prescan jump targets so labels exist before they are referenced.
        for i in ins:
            if i['n'] in ('Jump', 'If'):
                off = int.from_bytes(i['p'], 'little', signed=True)
                self.labels.add(i['a'] + i['len'] + off)
        emitted = set()
        for i in ins:
            a, n = i['a'], i['n']
            if a in self.labels and a not in emitted:
                self.out.append('L%d: ;' % a)
                emitted.add(a)
            self.step(i, cpool, ins)
        rest = sorted(self.labels - emitted)
        for r in rest:
            self.out.append('L%d: ;' % r)
        return '\n'.join(self.out)

    def step(self, i, cpool, ins):
        n, p = i['n'], i['p']
        if n == 'Push':
            for v in p:
                self.st.append(_lit(v, cpool))
        elif n == 'Pop':
            self.pop()
        elif n == 'GetVariable':
            nm = p if isinstance(p, str) else ''
            self.st.append(self.var(nm))
        elif n in ('SetVariable', 'DefineLocal'):
            # name and value both come off the stack, value on top.
            val = self.pop()
            nm = self.pop()
            m = re.match(r'^ms_str\("(.*)"\)$', nm)
            if m:
                self.emit('%s = %s' % (self.var(m.group(1)), val))
            else:
                self.emit('ms_set_obj(%s, %s)' % (nm, val)); self.note(n + '(dynamic)')
        elif n == 'GetMember':
            k = self.pop(); o = self.pop()
            self.st.append('ms_get(%s, %s)' % (o, k))
        elif n == 'SetMember':
            k = self.pop(); o = self.pop(); v = self.pop()
            self.emit('ms_set(%s, %s, %s)' % (o, k, v))
        elif n in BIN:
            b = self.pop(); aa = self.pop()
            self.st.append('%s(%s, %s)' % (BIN[n], aa, b))
        elif n == 'Not':
            self.st.append('ms_not(%s)' % self.pop())
        elif n == 'Increment':
            v = self.pop(); self.emit('%s = ms_add(%s, ms_num(1))' % (v, v))
        elif n == 'Decrement':
            v = self.pop(); self.emit('%s = ms_sub(%s, ms_num(1))' % (v, v))
        elif n == 'Stop':
            self.emit('ms_goto(ms_frame(), 0)')
        elif n == 'Play':
            self.emit('ms_goto(ms_frame(), 1)')
        elif n == 'NextFrame':
            self.emit('ms_goto(ms_add(ms_frame(), ms_num(1)), 0)')
        elif n == 'PrevFrame':
            self.emit('ms_goto(ms_sub(ms_frame(), ms_num(1)), 0)')
        elif n == 'GotoFrame':
            self.emit('ms_goto(ms_num(%d), 0)' % (int.from_bytes(p, 'little') + 1))
            self.frame_jumps.append(int.from_bytes(p, 'little') + 1)
        elif n == 'GotoFrame2':
            self.note('GotoFrame2')
        elif n == 'GotoLabel':
            self.emit('ms_label(%s)' % self.pop())
        elif n == 'Trace':
            self.emit('ms_trace(%s)' % self.pop())
        elif n == 'InitArray':
            # The count is an expression; a literal count is the common case
            # and lets us emit a real C array literal.
            cnt = self.pop()
            m = re.match(r'^ms_num\((\d+)\)$', cnt)
            if m and int(m.group(1)) <= 32:
                n_items = int(m.group(1))
                vals = [self.pop() for _ in range(n_items)][::-1]
                self.st.append('ms_arr(%d, (const msv[]){%s})' % (n_items, ', '.join(vals)))
            else:
                self.note('InitArray(dynamic count)')
                self.st.clear()
        elif n == 'NewObject':
            argc = self.pop(); args = [self.pop() for _ in range(argc)]
            ctor = self.pop()
            if 'Tween' in ctor and len(args) == 7:
                tgt, prop, _ez, a0, a1, dur, secs = args
                self.emit('ms_tween(%s, %s, %s, %s, %s)' % (tgt, prop, a0, a1, dur))
                self.tweens += 1
            else:
                self.note('NewObject')
        elif n == 'CallFunction':
            nm = self.pop(); cnt = self.pop()
            self.note('CallFunction(' + (nm[:24] if isinstance(nm, str) else '?') + ')')
            self.st.append('ms_call(%s, %s)' % (nm, cnt))
        elif n == 'RandomNumber':
            self.st.append('ms_rand(%s)' % self.pop())
        elif n == 'GetTime':
            self.st.append('ms_time()')
        elif n == 'GetProperty':
            pr = self.pop(); o = self.pop()
            m = re.match(r'^ms_str\("(.*)"\)$', pr)
            idx = PROPS.get(m.group(1), None) if m else None
            if idx:
                self.st.append('ms_prop(%s, %s)' % (o, idx))
            else:
                self.st.append('ms_prop(%s, MS_X)' % o); self.note('GetProperty(dynamic)')
        elif n == 'SetProperty':
            v = self.pop(); pr = self.pop(); o = self.pop()
            m = re.match(r'^ms_str\("(.*)"\)$', pr)
            idx = PROPS.get(m.group(1), None) if m else None
            self.emit('ms_prop_set(%s, %s, %s)' % (o, idx or 'MS_X', v))
            if not idx:
                self.note('SetProperty(dynamic)')
        elif n == 'Trace':
            self.pop()
        elif n == 'ConstantPool':
            pass
        elif n in ('Jump', 'If'):
            off = int.from_bytes(p, 'little', signed=True)
            tgt = i['a'] + i['len'] + off
            if n == 'Jump':
                self.emit('goto L%d' % tgt)
            else:
                self.emit('if (!ms_truthy(%s)) goto L%d' % (self.pop(), tgt))
        else:
            self.note(n)
            # Unknown stack effect: drop the stack rather than emit garbage.
            self.st.clear()

# ------------------------------------------------------------- runtime C --
RUNTIME = r"""
/* ActionScript is dynamically typed, so the ported logic cannot pretend
   everything is a double: strings concatenate, arrays are values, and a
   comparison may cross types. One tagged type carries all three.
   Array pointers are borrowed from the tick that built them. */
typedef struct msv msv;
struct msv { double n; const char *s; const msv *a; int len; };

static msv ms_num(double v) { msv r; r.n = v; r.s = 0; r.a = 0; r.len = 0; return r; }
static msv ms_str(const char *v) { msv r; r.n = 0.0; r.s = v; r.a = 0; r.len = 0; return r; }
static msv ms_null(void) { return ms_num(0.0); }
static msv ms_undef(void) { return ms_num(0.0); }
static msv ms_arr(int n, const msv *a) { msv r; r.n = (double)n; r.s = 0; r.a = a; r.len = n; return r; }

static double ms_to_n(msv v) {
    if (v.a) return (double)v.len;
    if (v.s) return atof(v.s);
    return v.n;
}

static int ms_truthy(msv v) {
    if (v.a) return v.len != 0;
    if (v.s) return v.s[0] != '\0' && atof(v.s) != 0.0;
    return v.n != 0.0;
}

/* '+' concatenates when either side is a string. Four 128-byte slots is a
   deliberate ceiling: text longer than that is not legible on a 240x180
   panel, and a ring keeps this heap-free. */
static char ms_sbuf[4][128];
static int ms_slot;
static msv ms_concat(msv a, msv b) {
    char *d = ms_sbuf[ms_slot & 3];
    const char *src[2];
    size_t k = 0;
    int i;
    ms_slot++;
    src[0] = a.s; src[1] = b.s;
    for (i = 0; i < 2; i++) {
        const char *s = src[i];
        if (!s) continue;
        while (*s && k < 127) d[k++] = *s++;
    }
    d[k] = '\0';
    return ms_str(d);
}

static msv ms_add(msv a, msv b) {
    if (a.s || b.s) return ms_concat(a, b);
    return ms_num(ms_to_n(a) + ms_to_n(b));
}
static msv ms_sub(msv a, msv b) { return ms_num(ms_to_n(a) - ms_to_n(b)); }
static msv ms_mul(msv a, msv b) { return ms_num(ms_to_n(a) * ms_to_n(b)); }
static msv ms_div(msv a, msv b) { double d = ms_to_n(b); return ms_num(d == 0.0 ? 0.0 : ms_to_n(a) / d); }
static msv ms_mod(msv a, msv b) { long d = (long)ms_to_n(b); return ms_num(d == 0 ? 0.0 : (double)((long)ms_to_n(a) % d)); }
static msv ms_lt(msv a, msv b) { return ms_num(ms_to_n(a) < ms_to_n(b)); }
static msv ms_eq(msv a, msv b) { return ms_num(ms_to_n(a) == ms_to_n(b)); }
static msv ms_and(msv a, msv b) { return ms_num(ms_truthy(a) && ms_truthy(b)); }
static msv ms_or(msv a, msv b) { return ms_num(ms_truthy(a) || ms_truthy(b)); }
static msv ms_not(msv a) { return ms_num(!ms_truthy(a)); }

enum { MS_X, MS_Y, MS_XSCALE, MS_YSCALE, MS_ROT, MS_ALPHA, MS_VIS,
       MS_W, MS_H, MS_CFRAME, MS_XMOUSE, MS_YMOUSE, MS_NAME, MS_TOTAL };

/* Inert defaults, so logic.c compiles and links before the module exists.
   A game overrides the ones it needs (weak symbols). */
__attribute__((weak)) msv ms_get(msv o, msv k) { (void)o; (void)k; return ms_undef(); }
__attribute__((weak)) void ms_set(msv o, msv k, msv v) { (void)o; (void)k; (void)v; }
__attribute__((weak)) msv ms_prop(msv o, int which) { (void)o; (void)which; return ms_num(0.0); }
__attribute__((weak)) void ms_prop_set(msv o, int which, msv v) { (void)o; (void)which; (void)v; }
__attribute__((weak)) void ms_goto(msv frame, int play) { (void)frame; (void)play; }
__attribute__((weak)) void ms_label(msv name) { (void)name; }
__attribute__((weak)) void ms_tween(msv t, msv prop, msv a, msv b, msv frames) {
    (void)t; (void)prop; (void)a; (void)b; (void)frames;
}
__attribute__((weak)) msv ms_call(msv name, msv argc) { (void)name; (void)argc; return ms_undef(); }
__attribute__((weak)) msv ms_rand(msv n) { (void)n; return ms_num(0.0); }
__attribute__((weak)) msv ms_time(void) { return ms_num(0.0); }
__attribute__((weak)) msv ms_frame(void) { return ms_num(1.0); }
__attribute__((weak)) void ms_trace(msv v) { (void)v; }
/* dynamic name: routed through the module's own table when linked */
static void ms_set_obj(msv k, msv v) { ms_set(ms_undef(), k, v); }
"""

EV_IDS = {'load': 1, 'release': 2, 'rollOver': 4, 'rollOut': 8,
          'enterFrame': 16, 'mouseDown': 32, 'mouseUp': 64, 'press': 128,
          'releaseOutside': 256, 'initialize': 512}


def emit_c(blocks, src_name='movie.swf'):
    """Translate every action block and return (logic_c, report)."""
    # swf2rom hands over plain dicts (it is the parser); lift them to Blocks.
    blocks = [b if isinstance(b, Block) else Block(b.get('kind', 'frame'), b['code'],
              b.get('frame', 0), b.get('depth', 0), b.get('event', ''), b.get('clip', ''))
              for b in blocks]
    used, funcs, globs = {}, [], set()
    rep = {'blocks': [], 'unsupported': {}, 'tweens': 0, 'frame_jumps': []}
    for b in blocks:
        base = b.name()
        used[base] = used.get(base, 0) + 1
        fn = base if used[base] == 1 else '%s_%d' % (base, used[base])
        try:
            body = b.translate()
        except Exception as e:
            body = '    /* not translated: %s */' % e
            b.unsupported['decode-error'] = 1
        funcs.append((b, fn, body))
        globs |= b.globals
        rep['tweens'] += b.tweens
        rep['frame_jumps'].extend(b.frame_jumps)
        for k, v in b.unsupported.items():
            rep['unsupported'][k] = rep['unsupported'].get(k, 0) + v
        rep['blocks'].append({'function': fn, 'kind': b.kind, 'frame': b.frame,
                              'depth': b.depth, 'event': b.event,
                              'statements': len(b.out),
                              'unsupported': dict(b.unsupported)})

    out = ['/* %s -- ActionScript 2 (AVM1) translated by swf2rom.' % src_name,
           '   Frame numbers are 1-based, as in Flash. This file is generated;',
           '   keep hand-written game logic in a separate translation unit. */',
           '#include <stdint.h>', '#include <stdlib.h>', '#include <string.h>',
           '', RUNTIME.strip(), '']
    if globs:
        out.append('/* timeline variables become file-scope state */')
        for g in sorted(globs):
            out.append('static msv %s;' % g)
        out.append('')
    for b, fn, body in funcs:
        kind = {'frame': 'frame script', 'clip': 'clip event %s' % b.event,
                'button': 'button event'}.get(b.kind, b.kind)
        out.append('/* %s at frame %d%s */' % (kind, b.frame,
                   ', depth %d' % b.depth if b.kind != 'frame' else ''))
        out.append('static void %s(void)' % fn)
        out.append('{')
        out.append(body if body else '    /* no translatable statements */')
        out.append('}')
        out.append('')

    out.append('/* called once per displayed frame with the current 1-based frame */')
    out.append('void swf_on_frame(int f)')
    out.append('{')
    by_frame = {}
    for b, fn, _ in funcs:
        if b.kind == 'frame':
            by_frame.setdefault(b.frame, []).append(fn)
    for f in sorted(by_frame):
        out.append('    if (f == %d) { %s }' % (f, ' '.join('%s();' % n for n in by_frame[f])))
    out.append('}')
    out.append('')
    out.append('/* called from the input path: depth is the sprite depth,')
    out.append('   ev one of SWF_EV_* */')
    out.append('void swf_on_clip(int depth, int ev)')
    out.append('{')
    out.append('    (void)depth; (void)ev;')
    for b, fn, _ in funcs:
        if b.kind == 'clip':
            out.append('    if (depth == %d && ev == %d) { %s(); }'
                       % (b.depth, EV_IDS.get(b.event, 0), fn))
    out.append('}')
    out.append('')
    for nm, v in sorted(EV_IDS.items()):
        out.append('#define SWF_EV_%s %d' % (nm.upper(), v))
    out.append('')
    return '\n'.join(out), rep


def main(argv):
    """swf2rom writes the cart; this writes the logic beside it.

        swf2rom game.swf -o rom
        python3 tools/swf/as2.py game.swf -o rom/src/logic.c
    """
    import os, sys, swf2rom
    if len(argv) < 2:
        print(__doc__)
        return 2
    movie = swf2rom.analyse(open(argv[1], 'rb').read())
    blocks = movie.get('as_blocks') or []
    if not blocks:
        print('no action blocks in %s' % argv[1])
        return 0
    ctext, rep = emit_c(blocks, os.path.basename(argv[1]))
    out = argv[argv.index('-o') + 1] if '-o' in argv else 'logic.c'
    open(out, 'w').write(ctext)
    print('logic: %d block(s), %d tween(s), %d frame jump(s) -> %s'
          % (len(rep['blocks']), rep['tweens'], len(rep['frame_jumps']), out))
    if rep['unsupported']:
        print('unsupported: ' + ', '.join('%s x%d' % (k, v)
              for k, v in sorted(rep['unsupported'].items())))
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main(sys.argv))
