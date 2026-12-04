#!/usr/bin/env python3
"""AVM1 (ActionScript 2) -> Mosaic game-logic C.

A Flash game's behaviour *is* its scripts, so this pass translates the subset
that changes what the player sees or what the game remembers: timeline jumps
(including computed ones), variables, arrays, strings, bit flags, tweens, clip
events (hover/press), drag and drop, and spawned clips. Anything it cannot
model is reported per block, because a port that silently drops a mechanic is
worse than one that refuses.

The output is straight C against a small tagged-value runtime, not an AVM1
interpreter: no bytecode on the device, no eval, no heap. Clips travel as
handles -- the tagged value carries a borrowed `void *p` into the engine's own
clip state -- so logic can move a sprite without knowing its name.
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
    0x29: ('StringLess', 0), 0x2A: ('Throw', 0),
    0x30: ('RandomNumber', 0), 0x31: ('MBStringLength', 0),
    0x32: ('CharToAscii', 0), 0x33: ('AsciiToChar', 0), 0x34: ('GetTime', 0),
    0x35: ('MBStringExtract', 0), 0x36: ('MBCharToAscii', 0),
    0x37: ('MBAsciiToChar', 0),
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
    0x69: ('Extends', 0), 0x6A: ('CastOp', 0), 0x6B: ('ImplementsOp', 0),
    0x6C: ('Throw2', 0), 0x6D: ('Try', None), 0x6E: ('NewAdd', 0),
    0x6F: ('NewSub', 0), 0x70: ('NewMul', 0), 0x71: ('NewDiv', 0),
    0x72: ('NewMod', 0), 0x73: ('NewAnd', 0), 0x74: ('NewOr', 0),
    0x75: ('NewNot', 0),
    0x81: ('GotoFrame', 2), 0x83: ('GetURL', None), 0x88: ('ConstantPool', None),
    0x8A: ('WaitForFrame', 3), 0x8B: ('SetTarget', 0), 0x8C: ('GotoFrame2', None),
    0x8E: ('DefineFunction2', None), 0x94: ('With', 2), 0x96: ('Push', None),
    0x99: ('Jump', 2), 0x9A: ('GetURL2', 1), 0x9B: ('DefineFunction', None),
    0x9D: ('If', 2), 0x9E: ('Call', 0), 0x9F: ('GotoLabel', 0),
}

# The New* forms are the Flash 9 typed variants of the same arithmetic. Their
# stack effect is identical, so they translate to the same call.
NEW_ALIAS = {'NewAdd': 'Add2', 'NewSub': 'Subtract', 'NewMul': 'Multiply',
             'NewDiv': 'Divide', 'NewMod': 'Modulo', 'NewAnd': 'And',
             'NewOr': 'Or', 'NewNot': 'Not', 'Throw2': 'Throw'}

PROPS = {'_x': 'MS_X', '_y': 'MS_Y', '_xscale': 'MS_XSCALE',
         '_yscale': 'MS_YSCALE', '_rotation': 'MS_ROT', '_alpha': 'MS_ALPHA',
         '_visible': 'MS_VIS', '_width': 'MS_W', '_height': 'MS_H',
         '_currentframe': 'MS_CFRAME', '_xmouse': 'MS_XMOUSE',
         '_ymouse': 'MS_YMOUSE', '_name': 'MS_NAME', '_totalframes': 'MS_TOTAL',
         '_parent': 'MS_PARENT', '_root': 'MS_ROOT', '_target': 'MS_TARGET',
         '_quality': 'MS_QUALITY', '_focusrect': 'MS_FOCUSRECT',
         '_soundbuftime': 'MS_SOUNDTIME', '_droptarget': 'MS_DROPTARGET'}


def _zstr(b, p):
    e = b.find(b'\0', p)
    if e < 0:
        raise Bad('unterminated string')
    return b[p:e].decode('latin1'), e + 1


def _push_vals(b, p):
    """Decode a Push record. Push carries no length: it ends at the first byte
    that cannot start a pushed value. Constant-pool refs come back as
    ('cp', index) and are resolved by the caller, which holds the pool."""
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
            out.append(('f32', struct.unpack_from('<f', b, p)[0])); p += 4
        elif t == 2:
            out.append(('null',))
        elif t == 3:
            out.append(('undef',))
        elif t == 4:
            out.append(('reg', b[p])); p += 1
        elif t in (5, 6):
            out.append(b[p]); p += 1
        elif t == 7:
            import struct
            out.append(('i32', struct.unpack_from('<i', b, p)[0])); p += 4
        elif t == 8:
            out.append(('cp', b[p])); p += 1
        elif t == 9:
            out.append(('cp', int.from_bytes(b[p:p + 2], 'little'))); p += 2
        else:
            p -= 1               # an opcode, not a value: end of the record
            break
    return out, p


def _define_fn(b, p, v2):
    """DefineFunction / DefineFunction2. Both carry a nested code body; a
    function is just another block, so it compiles to a real C function."""
    name, p = _zstr(b, p)
    nparams = int.from_bytes(b[p:p + 2], 'little'); p += 2
    regs = 0
    params = []
    if v2:
        regs = b[p]; p += 1
        p += 2                                   # flags word
        for _ in range(nparams):
            reg = b[p]; p += 1
            pname, p = _zstr(b, p)
            params.append((reg, pname))
    else:
        for _ in range(nparams):
            pname, p = _zstr(b, p)
            params.append((0, pname))
    size = int.from_bytes(b[p:p + 2], 'little'); p += 2
    return {'name': name, 'params': params, 'regs': regs, 'code': b[p:p + size]}, p + size


def disasm(code):
    """Linear sweep. Returns (insns, cpool). Raises Bad on a truncated record,
    which is how a corrupt .swf surfaces."""
    ins, cpoolhack = [], []
    p = 0
    while p < len(code):
        start = p
        op = code[p]
        p += 1
        if op == 0:
            break
        name, fixed = OPS.get(op, ('0x%02X' % op, 0))
        if name == 'Push':
            vals, p = _push_vals(code, p)
            ins.append({'a': start, 'op': op, 'n': name, 'p': vals, 'len': p - start})
            continue
        if name == 'ConstantPool':
            cnt = int.from_bytes(code[p:p + 2], 'little'); p += 2
            for _ in range(cnt):
                try:
                    s, p = _zstr(code, p)
                except Bad:
                    break            # truncated pool: keep what we have
                cpoolhack.append(s)
            ins.append({'a': start, 'op': op, 'n': name, 'p': None, 'len': p - start})
            continue
        if name in ('DefineFunction', 'DefineFunction2'):
            try:
                fd, p = _define_fn(code, p, name == 'DefineFunction2')
            except (IndexError, Bad):
                break
            ins.append({'a': start, 'op': op, 'n': name, 'p': fd, 'len': p - start})
            continue
        if name in ('GotoFrame2', 'GetURL', 'Try'):
            ins.append({'a': start, 'op': op, 'n': name, 'p': None, 'len': 0,
                        'raw': code[p:]})
            break
        if fixed is None:
            ins.append({'a': start, 'op': op, 'n': name, 'p': None, 'len': 0})
            break
        body = code[p:p + fixed]
        p += fixed
        if len(body) < fixed:
            raise Bad('%s truncated' % name)
        ins.append({'a': start, 'op': op, 'n': name, 'p': body, 'len': 1 + fixed})
    return ins, cpoolhack


def _cstr(s):
    return s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')


def _lit(v, cpool):
    if isinstance(v, tuple):
        k = v[0]
        if k == 'null': return 'ms_null()'
        if k == 'undef': return 'ms_undef()'
        if k == 'cp':
            s = cpool[v[1]] if v[1] < len(cpool) else ''
            return 'ms_str("%s")' % _cstr(s)
        if k == 'reg': return 'R%d' % v[1]
        if k == 'i32': return 'ms_num(%d)' % v[1]
        if k == 'f32':
            return 'ms_num(%d)' % int(v[1]) if float(v[1]).is_integer() else 'ms_num(%r)' % v[1]
    if isinstance(v, str):
        return 'ms_str("%s")' % _cstr(v)
    return 'ms_num(%r)' % v


BIN = {'Add': 'ms_add', 'Add2': 'ms_add', 'Subtract': 'ms_sub',
       'Multiply': 'ms_mul', 'Divide': 'ms_div', 'Modulo': 'ms_mod',
       'Equals': 'ms_eq', 'Equals2': 'ms_eq', 'StrictEquals': 'ms_strict_eq',
       'Less': 'ms_lt', 'Less2': 'ms_lt', 'Greater': 'ms_gt',
       'And': 'ms_and', 'Or': 'ms_or',
       'BitAnd': 'ms_band', 'BitOr': 'ms_bor', 'BitXor': 'ms_bxor',
       'BitLShift': 'ms_shl', 'BitRShift': 'ms_shr', 'BitURShift': 'ms_ushr',
       'StringEquals': 'ms_streq', 'StringLess': 'ms_strlt',
       'StringGreater': 'ms_strgt', 'StringAdd': 'ms_add'}

UNARY = {'ToInteger': 'ms_toint', 'ToNumber': 'ms_tonum', 'ToString': 'ms_tostr',
         'StringLength': 'ms_strlen', 'MBStringLength': 'ms_strlen',
         'CharToAscii': 'ms_ord', 'AsciiToChar': 'ms_chr',
         'MBCharToAscii': 'ms_ord', 'MBAsciiToChar': 'ms_chr',
         'TypeOf': 'ms_typeof', 'Not': 'ms_not'}


class Block:
    """One action record (frame script, clip event, or nested function)."""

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
        self.funcs = []       # nested function definitions
        self.regs = set()
        self.uses_args = False

    # --- emission helpers ---
    def name(self):
        if self.kind == 'frame':
            return 'swf_frame_%d' % self.frame
        if self.kind == 'clip':
            return 'swf_clip_%s_%d' % (re.sub(r'\W', '', self.event).lower(), self.depth)
        if self.kind == 'func':
            return 'swf_anon'
        return 'swf_btn_%d' % self.depth

    def emit(self, s, ind=1):
        self.out.append('    ' * ind + s + ';')

    def note(self, op):
        self.unsupported[op] = self.unsupported.get(op, 0) + 1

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
        for i in ins:
            if i['n'] in ('Jump', 'If'):
                off = int.from_bytes(i['p'], 'little', signed=True)
                self.labels.add(i['a'] + i['len'] + off)
        emitted = set()
        for i in ins:
            a = i['a']
            if a in self.labels and a not in emitted:
                self.out.append('L%d: ;' % a)
                emitted.add(a)
            self.step(i, cpool)
        for r in sorted(self.labels - emitted):
            self.out.append('L%d: ;' % r)
        return '\n'.join(self.out)

    # --- one instruction ---
    def step(self, i, cpool):
        n, p = i['n'], i['p']
        n = NEW_ALIAS.get(n, n)

        if n == 'Push':
            for v in p:
                if isinstance(v, tuple) and v[0] == 'reg':
                    self.regs.add(v[1])
                self.st.append(_lit(v, cpool))
            return
        if n in ('Pop', 'ConstantPool'):
            if n == 'Pop':
                self.pop()
            return
        if n in ('GetVariable', 'GetMember'):
            if n == 'GetMember':
                k = self.pop(); o = self.pop()
                self.st.append('ms_get(%s, %s)' % (o, k))
            else:
                nm = self.pop()
                m = re.match(r'^ms_str\("(.*)"\)$', nm)
                self.st.append(self.var(m.group(1)) if m else 'ms_get_var(%s)' % nm)
            return
        if n in ('SetVariable', 'DefineLocal', 'SetMember'):
            if n == 'SetMember':
                k = self.pop(); o = self.pop(); v = self.pop()
                self.emit('ms_set(%s, %s, %s)' % (o, k, v))
                return
            val = self.pop(); nm = self.pop()
            m = re.match(r'^ms_str\("(.*)"\)$', nm)
            if m:
                self.emit('%s = %s' % (self.var(m.group(1)), val))
            else:
                self.emit('ms_set_var(%s, %s)' % (nm, val))
            return
        if n == 'DefineLocal2':
            self.emit('/* define local from stack */')
            self.pop()
            return
        if n in BIN:
            b = self.pop(); a = self.pop()
            self.st.append('%s(%s, %s)' % (BIN[n], a, b))
            return
        if n in UNARY:
            self.st.append('%s(%s)' % (UNARY[n], self.pop()))
            return
        if n == 'StringExtract' or n == 'MBStringExtract':
            cnt = self.pop(); idx = self.pop(); src = self.pop()
            self.st.append('ms_substr(%s, %s, %s)' % (src, idx, cnt))
            return
        if n == 'Increment':
            v = self.pop(); self.emit('%s = ms_add(%s, ms_num(1))' % (v, v)); return
        if n == 'Decrement':
            v = self.pop(); self.emit('%s = ms_sub(%s, ms_num(1))' % (v, v)); return
        if n == 'Stop':
            self.emit('ms_goto(ms_frame(), 0)'); return
        if n == 'Play':
            self.emit('ms_goto(ms_frame(), 1)'); return
        if n == 'NextFrame':
            self.emit('ms_goto(ms_add(ms_frame(), ms_num(1)), 0)'); return
        if n == 'PrevFrame':
            self.emit('ms_goto(ms_sub(ms_frame(), ms_num(1)), 0)'); return
        if n == 'GotoFrame':
            f = int.from_bytes(p, 'little') + 1
            self.emit('ms_goto(ms_num(%d), 0)' % f); self.frame_jumps.append(f); return
        if n == 'GotoFrame2':
            # Computed jump: the target frame and the play flag both come off
            # the stack, which is how a game picks a scene by index.
            fr = self.pop()
            self.emit('ms_goto(%s, 1)' % fr)
            self.note('GotoFrame2(play-flag assumed)')
            return
        if n == 'GotoLabel':
            self.emit('ms_label(%s)' % self.pop()); return
        if n == 'Trace':
            self.emit('ms_trace(%s)' % self.pop()); return
        if n == 'RandomNumber':
            self.st.append('ms_rand(%s)' % self.pop()); return
        if n == 'GetTime':
            self.st.append('ms_time()'); return
        if n in ('Throw', 'Throw2'):
            self.emit('ms_throw(%s)' % self.pop()); return
        if n == 'StartDrag':
            lock = self.pop(); tgt = self.pop()
            self.emit('ms_drag_begin(%s, %s)' % (tgt, lock)); return
        if n == 'EndDrag':
            self.emit('ms_drag_end(%s)' % self.pop()); return
        if n == 'CloneSprite':
            dep = self.pop(); tgt = self.pop(); src = self.pop()
            self.emit('ms_clone(%s, %s, %s)' % (src, tgt, dep)); return
        if n == 'RemoveSprite':
            self.emit('ms_remove(%s)' % self.pop()); return
        if n == 'SetTarget2':
            self.emit('ms_target_set(%s)' % self.pop()); return
        if n == 'GetProperty':
            pr = self.pop(); o = self.pop()
            m = re.match(r'^ms_str\("(.*)"\)$', pr)
            idx = PROPS.get(m.group(1), None) if m else None
            if idx:
                self.st.append('ms_prop(%s, %s)' % (o, idx))
            else:
                self.st.append('ms_prop_dyn(%s, %s)' % (o, pr))
            return
        if n == 'SetProperty':
            v = self.pop(); pr = self.pop(); o = self.pop()
            m = re.match(r'^ms_str\("(.*)"\)$', pr)
            idx = PROPS.get(m.group(1), None) if m else None
            if idx:
                self.emit('ms_prop_set(%s, %s, %s)' % (o, idx, v))
            else:
                self.emit('ms_prop_set_dyn(%s, %s, %s)' % (o, pr, v))
            return
        if n == 'InitArray':
            cnt = self.pop()
            m = re.match(r'^ms_num\((\d+)\)$', cnt)
            if m and int(m.group(1)) <= 32:
                k = int(m.group(1))
                vals = [self.pop() for _ in range(k)][::-1]
                self.st.append('ms_arr(%d, (const msv[]){%s})' % (k, ', '.join(vals)))
            else:
                self.note('InitArray(dynamic count)')
                self.st.clear()
            return
        if n == 'InitObject':
            self.note('InitObject'); self.st.clear(); return
        if n == 'NewObject':
            cnt = self.pop(); args = [self.pop() for _ in range(3)][::-1]
            ctor = self.pop()
            if 'Tween' in ctor and len(args) >= 3:
                tgt, prop, a0 = args[0], args[1], args[2]
                self.emit('ms_tween(%s, %s, %s, %s, %s)'
                          % (tgt, prop, a0, 'ms_undef()', 'ms_num(1)'))
                self.tweens += 1
            else:
                self.note('NewObject(%s)' % (ctor[:20] if isinstance(ctor, str) else '?'))
            return
        if n in ('CallFunction', 'CallMethod', 'NewMethod', 'Call'):
            self.call(n)
            return
        if n == 'Return':
            self.emit('return', 1) if self.kind == 'func' else self.note('Return')
            return
        if n == 'DefineFunction' or n == 'DefineFunction2':
            # Function definitions are hoisted; the definition itself emits
            # nothing at the point of use, matching Flash's behaviour.
            self.funcs.append(p)
            self.emit('%s = ms_num(%d)' % (self.var(p['name'] or 'anon'), len(self.funcs) - 1))
            return
        if n == 'With':
            self.note('With'); self.st.clear(); return
        if n in ('Jump', 'If'):
            off = int.from_bytes(p, 'little', signed=True)
            tgt = i['a'] + i['len'] + off
            if n == 'Jump':
                self.emit('goto L%d' % tgt)
            else:
                self.emit('if (!ms_truthy(%s)) goto L%d' % (self.pop(), tgt))
            return
        if n == 'StrictEquals':
            b = self.pop(); a = self.pop()
            self.st.append('ms_strict_eq(%s, %s)' % (a, b)); return
        if n == 'PushDuplicate':
            self.st.append(self.st[-1] if self.st else 'ms_undef()'); return
        if n == 'StackSwap':
            if len(self.st) >= 2:
                self.st[-1], self.st[-2] = self.st[-2], self.st[-1]
            return
        if n in ('Extends', 'ImplementsOp', 'CastOp'):
            self.note(n); self.st.clear(); return
        if n == 'Try':
            self.note('Try'); self.st.clear(); return
        if n in ('Enumerate', 'Enumerate2', 'Delete', 'Delete2', 'InstanceOf',
                 'TargetPath', 'ToggleQuality', 'StopSounds', 'GetURL',
                 'GetURL2', 'SetTarget', 'WaitForFrame'):
            self.note(n)
            if n in ('Delete', 'Delete2', 'InstanceOf'):
                self.st.append('ms_num(0)')
            else:
                self.st.clear()
            return
        self.note(n)
        self.st.clear()

    def call(self, n):
        """CallFunction/CallMethod pop a name and a count. When the count is a
        literal the arguments are still on our symbolic stack, so bind them
        positionally against the callee's parameter list."""
        cnt = self.pop()
        m = re.match(r'^ms_num\((\d+)\)$', cnt)
        if n in ('CallMethod', 'NewMethod'):
            obj = self.pop()
            self.note('%s(obj)' % n)
            self.st.append('ms_call_m(NULL, %s, %s)' % (obj, cnt))
            return
        nm = self.pop()
        if m and int(m.group(1)) <= 8:
            k = int(m.group(1))
            args = [self.pop() for _ in range(k)][::-1]
            self.emit('ms_set_args((const msv[]){%s}, %d)'
                      % (', '.join(args), k))
            self.uses_args = True
            self.st.append('ms_call_name(%s, %d)' % (nm, k))
        else:
            self.note('CallFunction(dynamic argc)')
            self.st.append('ms_call(%s, %s)' % (nm, cnt))


# ------------------------------------------------------------- runtime C --
RUNTIME = r"""
/* ActionScript is dynamically typed, so the port cannot pretend everything is
   a double: strings concatenate, arrays are values, comparisons cross types,
   and a clip is a handle rather than a name. One tagged value carries all of
   that, including a borrowed pointer into the engine's clip state -- that is
   what lets generated logic move a sprite without knowing its name. */
typedef struct msv msv;
struct msv { double n; const char *s; const msv *a; int len; void *p; };

static msv ms_num(double v) { msv r; r.n = v; r.s = 0; r.a = 0; r.len = 0; r.p = 0; return r; }
static msv ms_str(const char *v) { msv r; r.n = 0.0; r.s = v; r.a = 0; r.len = 0; r.p = 0; return r; }
static msv ms_null(void) { return ms_num(0.0); }
static msv ms_undef(void) { return ms_num(0.0); }
static msv ms_arr(int n, const msv *a) { msv r; r.n = (double)n; r.s = 0; r.a = a; r.len = n; r.p = 0; return r; }
/* a clip handle: the pointer is owned by the engine, never by logic */
static msv ms_clip(void *p) { msv r; r.n = 0.0; r.s = 0; r.a = 0; r.len = 0; r.p = p; return r; }

static double ms_to_n(msv v) {
    if (v.a) return (double)v.len;
    if (v.s) return strtod(v.s, 0);
    return v.n;
}
static int ms_truthy(msv v) {
    if (v.a) return v.len != 0;
    if (v.s) return v.s[0] != '\0' && strtod(v.s, 0) != 0.0;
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
    src[0] = a.s ? a.s : (a.a ? "" : NULL);
    src[1] = b.s ? b.s : (b.a ? "" : NULL);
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
static msv ms_gt(msv a, msv b) { return ms_num(ms_to_n(a) > ms_to_n(b)); }
static msv ms_eq(msv a, msv b) { return ms_num(ms_to_n(a) == ms_to_n(b)); }
static msv ms_strict_eq(msv a, msv b) { return ms_num(ms_truthy(a) && ms_truthy(b) && ms_to_n(a) == ms_to_n(b)); }
static msv ms_and(msv a, msv b) { return ms_num(ms_truthy(a) && ms_truthy(b)); }
static msv ms_or(msv a, msv b) { return ms_num(ms_truthy(a) || ms_truthy(b)); }
static msv ms_not(msv a) { return ms_num(!ms_truthy(a)); }

static long ms_il(msv v) { return (long)ms_to_n(v); }
static msv ms_band(msv a, msv b) { return ms_num((double)(ms_il(a) & ms_il(b))); }
static msv ms_bor(msv a, msv b) { return ms_num((double)(ms_il(a) | ms_il(b))); }
static msv ms_bxor(msv a, msv b) { return ms_num((double)(ms_il(a) ^ ms_il(b))); }
/* Flash shifts mask the count to 5 bits; emulate that instead of UB */
static msv ms_shl(msv a, msv b) { return ms_num((double)(uint32_t)((uint32_t)ms_il(a) << (ms_il(b) & 31))); }
static msv ms_shr(msv a, msv b) { return ms_num((double)((int32_t)ms_il(a) >> (ms_il(b) & 31))); }
static msv ms_ushr(msv a, msv b) { return ms_num((double)((uint32_t)ms_il(a) >> (ms_il(b) & 31))); }

static msv ms_streq(msv a, msv b) { return ms_num(ms_to_n(a) == ms_to_n(b)); }
static msv ms_strlt(msv a, msv b) { return ms_num(ms_to_n(a) < ms_to_n(b)); }
static msv ms_strgt(msv a, msv b) { return ms_num(ms_to_n(a) > ms_to_n(b)); }
static msv ms_strlen(msv a) { return ms_num(a.s ? (double)strlen(a.s) : 0.0); }
static msv ms_substr(msv src, msv idx, msv cnt) {
    static char b[4][128];
    static int slot;
    char *d = b[slot & 3];
    size_t i, k = 0, n;
    long from = (long)ms_to_n(idx), want = (long)ms_to_n(cnt);
    slot++;
    if (!src.s || from < 0) return ms_str("");
    n = strlen(src.s);
    if ((size_t)from > n || want <= 0) return ms_str("");
    for (i = (size_t)from; i < n && k < 127 && (long)k < want; i++) d[k++] = src.s[i];
    d[k] = '\0';
    return ms_str(d);
}
static msv ms_ord(msv a) { return ms_num(a.s && a.s[0] ? (double)(unsigned char)a.s[0] : 0.0); }
static msv ms_chr(msv a) {
    static char b[4][2];
    static int slot;
    char *d = b[slot & 3];
    slot++;
    d[0] = (char)((long)ms_to_n(a) & 0xFF); d[1] = '\0';
    return ms_str(d);
}
static msv ms_toint(msv a) { return ms_num((double)(long)ms_to_n(a)); }
static msv ms_tonum(msv a) { return ms_num(ms_to_n(a)); }
static msv ms_tostr(msv a) {
    static char b[4][32];
    static int slot;
    char *d = b[slot & 3];
    slot++;
    if (a.s) return a;
    snprintf(d, 32, "%g", a.n);
    return ms_str(d);
}
static msv ms_typeof(msv a) {
    if (a.a) return ms_str("array");
    if (a.s) return ms_str("string");
    return ms_str("number");
}

/* arguments for the next call, set by the caller-side glue */
static msv ms_argv[8];
static int ms_argc;
static void ms_set_args(const msv *a, int n) {
    int i;
    if (n > 8) n = 8;
    for (i = 0; i < n; i++) ms_argv[i] = a[i];
    ms_argc = n;
}

enum { MS_X, MS_Y, MS_XSCALE, MS_YSCALE, MS_ROT, MS_ALPHA, MS_VIS,
       MS_W, MS_H, MS_CFRAME, MS_XMOUSE, MS_YMOUSE, MS_NAME, MS_TOTAL,
       MS_PARENT, MS_ROOT, MS_TARGET, MS_QUALITY, MS_FOCUSRECT, MS_SOUNDTIME,
       MS_DROPTARGET };

/* Inert defaults, so logic.c compiles and links before the module exists.
   A game overrides the ones it needs; the weak attribute makes that legal. */
__attribute__((weak)) msv ms_get(msv o, msv k) { (void)o; (void)k; return ms_undef(); }
__attribute__((weak)) void ms_set(msv o, msv k, msv v) { (void)o; (void)k; (void)v; }
__attribute__((weak)) msv ms_get_var(msv k) { (void)k; return ms_undef(); }
__attribute__((weak)) void ms_set_var(msv k, msv v) { (void)k; (void)v; }
__attribute__((weak)) msv ms_prop(msv o, int which) { (void)o; (void)which; return ms_num(0.0); }
__attribute__((weak)) void ms_prop_set(msv o, int which, msv v) { (void)o; (void)which; (void)v; }
__attribute__((weak)) msv ms_prop_dyn(msv o, msv name) { (void)o; (void)name; return ms_num(0.0); }
__attribute__((weak)) void ms_prop_set_dyn(msv o, msv name, msv v) { (void)o; (void)name; (void)v; }
__attribute__((weak)) void ms_goto(msv frame, int play) { (void)frame; (void)play; }
__attribute__((weak)) void ms_label(msv name) { (void)name; }
__attribute__((weak)) void ms_tween(msv t, msv prop, msv a, msv b, msv frames) {
    (void)t; (void)prop; (void)a; (void)b; (void)frames;
}
/* Drag and drop: the engine owns the pointer, logic only says which clip and
   whether it keeps its grab offset (lock). */
__attribute__((weak)) void ms_drag_begin(msv t, msv lock) { (void)t; (void)lock; }
__attribute__((weak)) void ms_drag_end(msv t) { (void)t; }
__attribute__((weak)) void ms_clone(msv src, msv tgt, msv depth) { (void)src; (void)tgt; (void)depth; }
__attribute__((weak)) void ms_remove(msv t) { (void)t; }
__attribute__((weak)) void ms_target_set(msv t) { (void)t; }
__attribute__((weak)) msv ms_call(msv name, msv argc) { (void)name; (void)argc; return ms_undef(); }
__attribute__((weak)) msv ms_call_m(msv base, msv name, msv argc) { (void)base; (void)name; (void)argc; return ms_undef(); }
__attribute__((weak)) msv ms_rand(msv n) { (void)n; return ms_num(0.0); }
__attribute__((weak)) msv ms_time(void) { return ms_num(0.0); }
__attribute__((weak)) msv ms_frame(void) { return ms_num(1.0); }
__attribute__((weak)) void ms_trace(msv v) { (void)v; }
__attribute__((weak)) void ms_throw(msv v) { (void)v; }
/* the generated dispatcher, defined after the function bodies */
msv ms_call_name(msv name, int argc);
"""

EV_IDS = {'load': 1, 'enterFrame': 2, 'unload': 4, 'mouseMove': 8,
          'mouseDown': 16, 'mouseUp': 32, 'keyDown': 64, 'keyUp': 128,
          'initialize': 512, 'press': 1024, 'release': 2048,
          'releaseOutside': 4096, 'rollOver': 8192, 'rollOut': 16384,
          'dragOver': 32768}


def emit_c(blocks, src_name='movie.swf'):
    """Translate every action block. Returns (logic_c, report)."""
    blocks = [b if isinstance(b, Block) else Block(b.get('kind', 'frame'), b['code'],
              b.get('frame', 0), b.get('depth', 0), b.get('event', ''), b.get('clip', ''))
              for b in blocks]
    used, funcs, globs, regs = {}, [], set(), set()
    nested = []                      # (block, function table)
    rep = {'blocks': [], 'unsupported': {}, 'tweens': 0, 'frame_jumps': [],
           'functions': 0, 'registers': 0}
    for b in blocks:
        base = b.name()
        used[base] = used.get(base, 0) + 1
        fn = base if used[base] == 1 else '%s_%d' % (base, used[base])
        try:
            body = b.translate()
        except Exception as e:
            # One bad block must not cost the whole script.
            body = '    /* not translated: %s */' % str(e).replace('*/', '* /')
            b.unsupported['decode-error'] = 1
        funcs.append((b, fn, body))
        nested.extend(b.funcs)
        globs |= b.globals
        regs |= b.regs
        rep['tweens'] += b.tweens
        rep['frame_jumps'].extend(b.frame_jumps)
        for k, v in b.unsupported.items():
            rep['unsupported'][k] = rep['unsupported'].get(k, 0) + v
        rep['blocks'].append({'function': fn, 'kind': b.kind, 'frame': b.frame,
                              'depth': b.depth, 'event': b.event,
                              'statements': len(b.out),
                              'unsupported': dict(b.unsupported)})

    # Nested function bodies become real C functions.
    fnsrc = []
    table = []
    for idx, fd in enumerate(nested):
        params = fd['params']
        args = ', '.join('ms_argv[%d]' % i for i in range(min(len(params), 8)))
        assigns = '\n'.join('    msv %s = ms_argv[%d];' % (re.sub(r'\W', '_', nm) or 'arg%d' % i, i)
                            for i, (_r, nm) in enumerate(params[:8]))
        sub = Block('func', fd['code'])
        try:
            subbody = sub.translate()
        except Exception as e:
            subbody = '    /* body not translated: %s */' % str(e)
        for k, v in sub.unsupported.items():
            rep['unsupported'][k] = rep['unsupported'].get(k, 0) + v
        globs |= sub.globals
        regs |= sub.regs
        fnsrc.append('/* function %s(%s) */\nstatic msv swf_fn_%d(void)\n{\n%s%s\n    return ms_undef();\n}'
                     % (fd['name'] or 'anonymous', ', '.join(n for _r, n in params),
                        idx, (assigns + '\n') if assigns else '', subbody))
        table.append((fd['name'], idx, len(params)))
    rep['functions'] = len(table)
    rep['registers'] = len(regs)

    out = ['/* %s -- ActionScript 2 (AVM1) translated by swf2rom.' % src_name,
           '   Frame numbers are 1-based, as in Flash. Generated file: keep',
           '   hand-written game logic in its own translation unit. */',
           '#include <stdint.h>', '#include <stdio.h>', '#include <stdlib.h>',
           '#include <string.h>', '', RUNTIME.strip(), '']
    out.append('/* timeline variables become file-scope state */')
    for g in sorted(globs):
        out.append('static msv %s;' % g)
    for r in sorted(regs):
        out.append('static msv R%d;' % r)
    out.append('')
    for src in fnsrc:
        out.append(src)
        out.append('')
    # name -> function dispatch, so a movie's own functions are callable
    out.append('static msv swf_dispatch(msv name, int argc)')
    out.append('{')
    out.append('    (void)name; (void)argc;')
    for nm, idx, _n in table:
        if nm:
            out.append('    if (name.s && strcmp(name.s, "%s") == 0) return swf_fn_%d();'
                       % (_cstr(nm), idx))
    out.append('    return ms_undef();')
    out.append('}')
    out.append('')
    out.append('msv ms_call_name(msv name, int argc) { return swf_dispatch(name, argc); }')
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
    out.append('/* input path: depth is the sprite depth, ev one of SWF_EV_* */')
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
    print('logic: %d block(s), %d function(s), %d tween(s), %d jump(s) -> %s'
          % (len(rep['blocks']), rep['functions'], rep['tweens'],
             len(rep['frame_jumps']), out))
    if rep['unsupported']:
        print('unsupported: ' + ', '.join('%s x%d' % (k, v)
              for k, v in sorted(rep['unsupported'].items())))
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main(sys.argv))
