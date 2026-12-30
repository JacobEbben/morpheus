"""Core metamorphic transformer for x86_64 AT&T syntax assembly.

Reads GCC assembly output (-S), applies random instruction substitutions that
preserve semantics, writes transformed assembly. Operates on text — no binary
parsing, no data-as-code ambiguity.

Safety guarantees:
  - Only transforms instructions inside .text* sections
  - Never transforms assembler directives, labels, or data
  - Never transforms RIP-relative address loads or label references
  - Skips FLAG-clobbering transforms when the next instruction is flag-dependent
  - Push/pop substitutions maintain net-zero stack change
"""
import re
import os
import struct


# ---------------------------------------------------------------------------
# PRNG
# ---------------------------------------------------------------------------

def _xorshift64(state):
    state ^= (state << 13) & 0xFFFFFFFFFFFFFFFF
    state ^= (state >> 7) & 0xFFFFFFFFFFFFFFFF
    state ^= (state << 17) & 0xFFFFFFFFFFFFFFFF
    return state & 0xFFFFFFFFFFFFFFFF


class Rng:
    """Deterministic xorshift64 PRNG for reproducible builds."""

    def __init__(self, seed):
        self.state = seed if seed != 0 else 0xDEADBEEFCAFEBABE

    def next(self):
        self.state = _xorshift64(self.state)
        return self.state

    def randint(self, lo, hi):
        return lo + (self.next() % (hi - lo + 1))

    def choice(self, lst):
        return lst[self.next() % len(lst)]

    def chance(self, pct):
        return (self.next() % 100) < pct

    @staticmethod
    def random_seed():
        return struct.unpack('<Q', os.urandom(8))[0]


# ---------------------------------------------------------------------------
# Pattern matchers (AT&T syntax, x86_64)
# ---------------------------------------------------------------------------

# movl $1234, %eax  or  movq $0x1234, %rax  (immediate to register)
RE_MOV_IMM_REG = re.compile(
    r'^(\s*)(mov[lq])\s+\$(-?(?:0[xX][0-9a-fA-F]+|\d+)),\s*(%[er]\w+)\s*$'
)

# xorl %eax, %eax  (same register both sides = zeroing idiom)
RE_XOR_ZERO = re.compile(
    r'^(\s*)(xor[lq])\s+(%[er]\w+),\s*(%[er]\w+)\s*$'
)

# movq %rbx, %rax  (register to register)
RE_MOV_REG_REG = re.compile(
    r'^(\s*)(mov[lq])\s+(%[er]\w+),\s*(%[er]\w+)\s*$'
)

# subq $IMM, %reg
RE_SUB_IMM = re.compile(
    r'^(\s*)(sub[lq])\s+\$(-?(?:0[xX][0-9a-fA-F]+|\d+)),\s*(%[er]\w+)\s*$'
)

# addq $1, %reg  or  subq $1, %reg
RE_INC_DEC = re.compile(
    r'^(\s*)(add|sub)([lq])\s+\$1,\s*(%[er]\w+)\s*$'
)

# nop
RE_NOP = re.compile(r'^(\s*)nop\s*$')

# testl %eax, %eax  (test self)
RE_TEST_SELF = re.compile(
    r'^(\s*)(test[lq])\s+(%[er]\w+),\s*(%[er]\w+)\s*$'
)

# ret
RE_RET = re.compile(r'^(\s*)ret\s*$')

# Unconditional jmp (not conditional j<cc>)
RE_JMP_UNCOND = re.compile(r'^(\s*)jmp\s+')

# Lines that depend on FLAGS (conditional jumps, setcc, cmov, adc, sbb, etc.)
RE_FLAG_DEPENDENT = re.compile(
    r'^\s*(j[a-z]+\s|set[a-z]+\s|cmov[a-z]+\s|adc[lqwb]|sbb[lqwb]|rcl[lqwb]|rcr[lqwb])',
    re.I,
)

RE_LABEL = re.compile(r'^[.\w]+:\s*$')
RE_DIRECTIVE = re.compile(r'^\s*\.')
RE_BLANK_OR_COMMENT = re.compile(r'^\s*(#.*)?$')
RE_SECTION = re.compile(r'^\s*\.section\s+([^,\s]+)')
RE_LABEL_REF = re.compile(r'%rip|\$[a-zA-Z_]')

REGS_64 = {
    '%rax', '%rbx', '%rcx', '%rdx', '%rsi', '%rdi', '%rbp', '%rsp',
    '%r8', '%r9', '%r10', '%r11', '%r12', '%r13', '%r14', '%r15',
}

REG32_TO_64 = {
    '%eax': '%rax', '%ebx': '%rbx', '%ecx': '%rcx', '%edx': '%rdx',
    '%esi': '%rsi', '%edi': '%rdi', '%ebp': '%rbp', '%esp': '%rsp',
    '%r8d': '%r8', '%r9d': '%r9', '%r10d': '%r10', '%r11d': '%r11',
    '%r12d': '%r12', '%r13d': '%r13', '%r14d': '%r14', '%r15d': '%r15',
}


# ---------------------------------------------------------------------------
# Transformer
# ---------------------------------------------------------------------------

class MetamorphicTransformer:
    """Applies semantically equivalent instruction substitutions.

    Args:
        rng: An ``Rng`` instance for deterministic randomness.
        level: Transform aggressiveness (1 = core, 2 = full).

    Level 1 transforms:
        - MOV immediate mutation (split constant into two instructions)
        - Zero-register variation (xor self -> sub self / mov $0)
        - Register-to-register MOV -> LEA
        - Arithmetic equivalence (sub -> add, add $1 -> inc)
        - NOP variation (nop -> multi-byte NOP equivalents)

    Level 2 adds:
        - Dead code insertion at basic block boundaries
        - Push/pop register-to-register moves
        - TEST-self variation (test -> or/and)
        - Expanded multi-byte NOP encodings (2-7 bytes)
    """

    def __init__(self, rng, level=1):
        self.rng = rng
        self.level = level
        self.in_code_section = False
        self.stats = {
            'mov_imm': 0,
            'xor_zero': 0,
            'mov_reg': 0,
            'arith': 0,
            'nop': 0,
            'dead_code': 0,
        }

    @property
    def total_transforms(self):
        return sum(self.stats.values())

    def _next_meaningful_line(self, lines, idx):
        for i in range(idx + 1, len(lines)):
            if not RE_BLANK_OR_COMMENT.match(lines[i]):
                return lines[i]
        return ''

    def _is_flag_dependent(self, line):
        return bool(RE_FLAG_DEPENDENT.match(line.strip()))

    def _flags_live_ahead(self, lines, idx):
        """Check if FLAGS are still live (read before next set) after idx.

        Scans forward from idx+1 through non-blank, non-directive lines.
        Returns True if a flag-dependent instruction (jcc, cmovcc, setcc,
        adc, sbb) is found before any flag-setting instruction, meaning
        an inserted FLAGS-clobbering instruction at idx would corrupt the
        control flow.  Returns False if a flag-setting instruction or a
        call/label/section boundary is reached first (FLAGS will be reset).
        """
        RE_FLAG_SETTER = re.compile(
            r'^\s*(test|cmp|add|sub|xor|and|or|neg|not|'
            r'shr|shl|sar|sal|rol|ror|div|mul|imul|inc|dec|'
            r'adc|sbb|bts|btr|btc|bt[^s]|call)', re.I
        )
        for i in range(idx + 1, min(idx + 16, len(lines))):
            line = lines[i]
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if RE_LABEL.match(line) or RE_SECTION.match(line):
                return False
            if RE_DIRECTIVE.match(line):
                continue
            if self._is_flag_dependent(stripped):
                return True
            if RE_FLAG_SETTER.match(stripped):
                return False
        return False

    def _split_imm(self, imm_val, suffix):
        """Split an immediate so that op(K1, K2) == imm_val.

        For 64-bit ops K2 is constrained to signed 32-bit because xorq/addq/subq
        only accept sign-extended 32-bit immediates.  K1 is loaded via movq/movabsq
        which accepts full 64-bit.
        """
        op = self.rng.choice(['xor', 'add', 'sub'])
        if suffix == 'l':
            k2 = self.rng.next() & 0xFFFFFFFF
            if op == 'xor':
                k1 = (imm_val ^ k2) & 0xFFFFFFFF
            elif op == 'add':
                k1 = (imm_val - k2) & 0xFFFFFFFF
            else:
                k1 = (imm_val + k2) & 0xFFFFFFFF
        else:
            raw = self.rng.next() & 0x7FFFFFFF
            k2_signed = raw if self.rng.chance(50) else -(raw & 0x3FFFFFFF) - 1
            k2 = k2_signed & 0xFFFFFFFFFFFFFFFF
            if op == 'xor':
                k1 = (imm_val ^ k2) & 0xFFFFFFFFFFFFFFFF
            elif op == 'add':
                k1 = (imm_val - k2_signed) & 0xFFFFFFFFFFFFFFFF
            else:
                k1 = (imm_val + k2_signed) & 0xFFFFFFFFFFFFFFFF
            k2 = k2_signed
        return op, k1, k2

    def _fmt_imm(self, val, suffix, force_signed=False):
        if force_signed or suffix == 'l':
            if isinstance(val, int) and not force_signed:
                if val > 0x7FFFFFFF:
                    val = val - 0x100000000
            return f'${val}'
        else:
            if val > 0x7FFFFFFFFFFFFFFF:
                val = val - 0x10000000000000000
            return f'${val}'

    # -- Transform rules ------------------------------------------------

    def transform_mov_imm(self, indent, suffix, imm_str, reg, lines, idx):
        """movl/movq $imm, %reg -> mov $K1; xor/add/sub $K2."""
        imm_val = int(imm_str, 0)
        if imm_val in (0, 1, -1):
            return None
        if self._flags_live_ahead(lines, idx):
            return None
        if not self.rng.chance(50):
            return None

        op, k1, k2 = self._split_imm(imm_val, suffix)
        k1_str = self._fmt_imm(k1, suffix)
        k2_str = self._fmt_imm(k2, suffix, force_signed=True) if suffix == 'q' else self._fmt_imm(k2, suffix)

        if suffix == 'q':
            k1_signed = k1 if k1 <= 0x7FFFFFFFFFFFFFFF else k1 - 0x10000000000000000
            if k1_signed > 0x7FFFFFFF or k1_signed < -0x80000000:
                line1 = f'{indent}movabsq\t{k1_str}, {reg}'
            else:
                line1 = f'{indent}movq\t{k1_str}, {reg}'
        else:
            line1 = f'{indent}movl\t{k1_str}, {reg}'

        line2 = f'{indent}{op}{suffix}\t{k2_str}, {reg}'
        self.stats['mov_imm'] += 1
        return [line1, line2]

    def transform_xor_zero(self, indent, suffix, reg, lines, idx):
        """xorl %eax, %eax -> subl %eax, %eax  or  movl $0, %eax."""
        variant = self.rng.randint(0, 2)
        if variant == 0:
            if self._flags_live_ahead(lines, idx):
                return None
            self.stats['xor_zero'] += 1
            return [f'{indent}mov{suffix}\t$0, {reg}']
        elif variant == 1:
            self.stats['xor_zero'] += 1
            return [f'{indent}sub{suffix}\t{reg}, {reg}']
        return None

    def _has_stack_ops_nearby(self, lines, idx, window=3):
        for i in range(max(0, idx - window), min(len(lines), idx + window + 1)):
            if i == idx:
                continue
            line = lines[i]
            if '(%rsp)' in line or '\tcall' in line or line.strip().startswith('call'):
                return True
        return False

    def transform_mov_reg_reg(self, indent, suffix, src, dst, lines, idx):
        """movq %rbx, %rax -> leaq (%rbx), %rax  or  pushq/popq."""
        if src == dst or src in ('%rsp', '%esp') or dst in ('%rsp', '%esp'):
            return None

        variant = self.rng.randint(0, 2)
        if variant == 0:
            self.stats['mov_reg'] += 1
            return [f'{indent}lea{suffix}\t({src}), {dst}']
        elif variant == 1 and self.level >= 2:
            if suffix == 'q' and src in REGS_64 and dst in REGS_64:
                if not self._has_stack_ops_nearby(lines, idx):
                    self.stats['mov_reg'] += 1
                    return [f'{indent}pushq\t{src}', f'{indent}popq\t{dst}']
            elif suffix == 'l' and src in REG32_TO_64 and dst in REG32_TO_64:
                src64, dst64 = REG32_TO_64[src], REG32_TO_64[dst]
                if not self._has_stack_ops_nearby(lines, idx):
                    self.stats['mov_reg'] += 1
                    return [f'{indent}pushq\t{src64}', f'{indent}popq\t{dst64}']
        return None

    def transform_sub_imm(self, indent, suffix, imm_str, reg, lines, idx):
        """subq $IMM, %reg -> addq $-IMM  or  leaq -IMM(%reg), %reg."""
        if not self.rng.chance(40):
            return None
        imm_val = int(imm_str, 0)
        if imm_val == 0:
            return None

        flags_live = self._flags_live_ahead(lines, idx)
        variant = self.rng.randint(0, 1)
        if variant == 0:
            neg_imm = (-imm_val) & (0xFFFFFFFF if suffix == 'l' else 0xFFFFFFFFFFFFFFFF)
            neg_str = self._fmt_imm(neg_imm, suffix)
            self.stats['arith'] += 1
            return [f'{indent}add{suffix}\t{neg_str}, {reg}']
        else:
            if flags_live:
                return None
            self.stats['arith'] += 1
            return [f'{indent}lea{suffix}\t{-imm_val}({reg}), {reg}']

    def transform_inc_dec(self, indent, op, suffix, reg):
        """addl $1 -> incl  or  subl $1 -> decl."""
        if not self.rng.chance(30):
            return None
        self.stats['arith'] += 1
        return [f'{indent}{"inc" if op == "add" else "dec"}{suffix}\t{reg}']

    def transform_nop(self, indent):
        """nop -> multi-byte NOP equivalent."""
        if not self.rng.chance(60):
            return None
        self.stats['nop'] += 1

        max_variant = 7 if self.level >= 2 else 2
        variant = self.rng.randint(0, max_variant)

        if variant == 0:
            return [f'{indent}xchg\t%rax, %rax']
        elif variant == 1:
            reg = self.rng.choice(['%rsi', '%rdi', '%rbx', '%r12'])
            return [f'{indent}leaq\t({reg}), {reg}']
        elif variant == 2:
            reg = self.rng.choice(['%rax', '%rcx', '%rdx'])
            return [f'{indent}leaq\t({reg}), {reg}']
        elif variant == 3:
            return [f'{indent}.byte\t0x66, 0x90']           # 2-byte NOP
        elif variant == 4:
            return [f'{indent}.byte\t0x0f, 0x1f, 0x00']     # 3-byte NOP
        elif variant == 5:
            return [f'{indent}.byte\t0x0f, 0x1f, 0x40, 0x00']  # 4-byte NOP
        elif variant == 6:
            return [f'{indent}.byte\t0x0f, 0x1f, 0x44, 0x00, 0x00']  # 5-byte NOP
        else:
            return [f'{indent}.byte\t0x0f, 0x1f, 0x80, 0x00, 0x00, 0x00, 0x00']  # 7-byte NOP

    def transform_test_self(self, indent, suffix, reg):
        """testl %eax, %eax -> orl %eax, %eax  (same FLAGS behavior)."""
        if not self.rng.chance(40):
            return None
        self.stats['arith'] += 1
        op = self.rng.choice(['or', 'and'])
        return [f'{indent}{op}{suffix}\t{reg}, {reg}']

    def _pick_dead_code(self, indent, flags_safe=False):
        max_v = 9 if not flags_safe else 8
        variant = self.rng.randint(0, max_v)
        if variant == 0:
            reg = self.rng.choice(['%rcx', '%rdx', '%r8', '%r9', '%r10', '%r11'])
            return [f'{indent}xchgq\t{reg}, {reg}']
        elif variant == 1:
            reg = self.rng.choice(['%rax', '%rbx', '%rcx', '%rdx', '%rsi', '%rdi'])
            return [f'{indent}leaq\t({reg}), {reg}']
        elif variant == 2:
            return [f'{indent}nop']
        elif variant == 3:
            return [f'{indent}.byte\t0x66, 0x90']
        elif variant == 4:
            return [f'{indent}.byte\t0x0f, 0x1f, 0x00']
        elif variant == 5:
            reg = self.rng.choice(['%rbx', '%rsi', '%rdi', '%r12', '%r13', '%r14'])
            return [f'{indent}pushq\t{reg}', f'{indent}popq\t{reg}']
        elif variant == 6:
            r1, r2 = '%rbx', self.rng.choice(['%r12', '%r13', '%r14'])
            return [f'{indent}xchgq\t{r1}, {r2}', f'{indent}xchgq\t{r1}, {r2}']
        elif variant == 7:
            reg = self.rng.choice(['%rax', '%rcx', '%rdx', '%r8', '%r9'])
            return [f'{indent}notq\t{reg}', f'{indent}notq\t{reg}']
        elif variant == 8 and not flags_safe:
            reg = self.rng.choice(['%rax', '%rcx', '%rdx', '%r8', '%r9'])
            return [f'{indent}negq\t{reg}', f'{indent}negq\t{reg}']
        else:
            return [f'{indent}.byte\t0x0f, 0x1f, 0x40, 0x00']

    def maybe_insert_dead_code(self, indent, after_jump=False):
        """Insert semantically neutral instructions (level 2 only)."""
        if self.level < 2:
            return []
        pct = 25 if after_jump else 20
        if not self.rng.chance(pct):
            return []
        self.stats['dead_code'] += 1
        flags_safe = not after_jump
        if after_jump and self.rng.chance(40):
            count = self.rng.randint(1, 3)
            out = []
            for _ in range(count):
                out.extend(self._pick_dead_code(indent, flags_safe=False))
            self.stats['dead_code'] += count - 1
            return out
        return self._pick_dead_code(indent, flags_safe=flags_safe)

    # -- Main transform loop -------------------------------------------

    def transform(self, lines):
        """Transform all lines, tracking sections for safety.

        Args:
            lines: List of assembly source lines (no trailing newlines).

        Returns:
            List of transformed lines.
        """
        result = []
        self.in_code_section = False
        prev_was_label = False
        prev_was_jump = False

        for idx, line in enumerate(lines):
            sec_match = RE_SECTION.match(line)
            if sec_match:
                sec_name = sec_match.group(1)
                self.in_code_section = sec_name.startswith('.text')
                result.append(line)
                prev_was_label = False
                prev_was_jump = False
                continue

            if re.match(r'^\s*\.text\s*$', line):
                self.in_code_section = True
                result.append(line)
                prev_was_label = False
                prev_was_jump = False
                continue

            if not self.in_code_section:
                result.append(line)
                prev_was_label = False
                prev_was_jump = False
                continue

            if RE_DIRECTIVE.match(line) and not RE_NOP.match(line):
                result.append(line)
                prev_was_label = False
                prev_was_jump = False
                continue

            if RE_LABEL.match(line):
                result.append(line)
                prev_was_label = True
                prev_was_jump = False
                continue

            if RE_BLANK_OR_COMMENT.match(line):
                result.append(line)
                continue

            if RE_LABEL_REF.search(line):
                result.append(line)
                prev_was_label = False
                prev_was_jump = False
                continue

            next_line = self._next_meaningful_line(lines, idx)

            if prev_was_label:
                result.extend(self.maybe_insert_dead_code('\t'))
            elif prev_was_jump:
                result.extend(self.maybe_insert_dead_code('\t', after_jump=True))
            prev_was_label = False
            prev_was_jump = False

            transformed = None

            m = RE_MOV_IMM_REG.match(line)
            if m and transformed is None:
                indent, mnemonic, imm_str, reg = m.groups()
                transformed = self.transform_mov_imm(indent, mnemonic[-1], imm_str, reg, lines, idx)

            m = RE_XOR_ZERO.match(line)
            if m and transformed is None:
                indent, mnemonic, src, dst = m.groups()
                if src == dst:
                    transformed = self.transform_xor_zero(indent, mnemonic[-1], src, lines, idx)

            m = RE_MOV_REG_REG.match(line)
            if m and transformed is None:
                indent, mnemonic, src, dst = m.groups()
                if self.rng.chance(30):
                    transformed = self.transform_mov_reg_reg(indent, mnemonic[-1], src, dst, lines, idx)

            m = RE_SUB_IMM.match(line)
            if m and transformed is None:
                indent, mnemonic, imm_str, reg = m.groups()
                transformed = self.transform_sub_imm(indent, mnemonic[-1], imm_str, reg, lines, idx)

            m = RE_INC_DEC.match(line)
            if m and transformed is None:
                indent, op, suffix, reg = m.groups()
                transformed = self.transform_inc_dec(indent, op, suffix, reg)

            m = RE_TEST_SELF.match(line)
            if m and transformed is None and self.level >= 2:
                indent, mnemonic, src, dst = m.groups()
                if src == dst:
                    transformed = self.transform_test_self(indent, mnemonic[-1], src)

            m = RE_NOP.match(line)
            if m and transformed is None:
                transformed = self.transform_nop(m.group(1))

            if transformed is not None:
                result.extend(transformed)
            else:
                result.append(line)

            if RE_RET.match(line) or RE_JMP_UNCOND.match(line):
                prev_was_jump = True

        return result
