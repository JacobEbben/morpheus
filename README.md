# morpheus

*"A master craftsman and simulator of forms."* — Ovid, *Metamorphoses* XI

A metamorphic x86_64 assembly transformer. It produces structurally unique binaries from the same source on every build by substituting instructions with semantically equivalent alternatives during compilation.

morpheus operates on GCC's AT&T syntax assembly output (`-S`), not on compiled binaries. This avoids the data-as-code problem that plagues post-compilation binary patching. GCC's assembly output cleanly separates instructions (mnemonics) from data (`.byte`, `.long`, `.quad` directives), which makes transformation safe by construction.

## How It Works

morpheus inserts into the standard GCC compilation pipeline as a text-processing step between assembly generation and object file compilation:

```
Standard:        .c ──► GCC ──► .o
With morpheus:   .c ──► GCC -S ──► .s ──► morpheus ──► .m.s ──► GCC -c ──► .o
```

Each build produces different instruction encodings while preserving identical program semantics. With a random seed (the default), every compilation yields a unique binary. With a fixed seed, builds are fully reproducible.

## Features

- Works with stock GCC and any compiler that outputs AT&T syntax x86_64 assembly. No custom compiler required.
- Transforms text assembly instead of machine code, eliminating data corruption risks.
- A fixed seed produces identical output for reproducible builds.
- Two transform levels: conservative (Level 1) or aggressive (Level 2).
- Python 3.6+ standard library only, zero dependencies.
- Around 3-4% size overhead.

## Installation

### From source (recommended)

```bash
git clone https://github.com/JacobEbben/morpheus.git
cd morpheus
pip install .
```

### As a standalone script

Copy `morpheus/transformer.py` and `morpheus/cli.py` into your project. No dependencies beyond Python 3.6+.

## Quick Start

### 1. Generate assembly from C

```bash
gcc -S -o hello.s hello.c
```

### 2. Transform

```bash
morpheus hello.s hello.m.s --level 1
```

### 3. Assemble

```bash
gcc -c -o hello.o hello.m.s
```

That's it. `hello.o` now contains metamorphically transformed code. Run steps 1-3 again (without `--seed`) and you'll get a structurally different `.o` file.

## Command Line Usage

```
morpheus INPUT OUTPUT [OPTIONS]

positional arguments:
  INPUT          Input .s file (GCC -S output), or - for stdin
  OUTPUT         Output .s file (transformed), or - for stdout

options:
  --seed SEED    PRNG seed (hex 0x... or decimal). Random if omitted.
  --level {1,2}  Transform level: 1=core (default), 2=full
  --stats        Print detailed transform statistics to stderr
  --quiet        Suppress all stderr output
```

### Examples

```bash
# Random seed (unique each time)
morpheus input.s output.s

# Fixed seed (reproducible)
morpheus input.s output.s --seed 0xDEADBEEF

# Level 2 with statistics
morpheus input.s output.s --level 2 --stats

# Pipe mode
gcc -S -o - hello.c | morpheus - - | gcc -c -x assembler -o hello.o -
```

## Makefile Integration

The most common use case is integrating morpheus into an existing Makefile. Replace your standard `.c → .o` compilation rule with a three-stage pipeline:

```makefile
# --- Configuration ---
METAMORPHIC      ?= 1
METAMORPHIC_SEED ?=
METAMORPHIC_LEVEL?= 1

CC      = gcc
CFLAGS  = -O2 -Wall

SOURCES = $(wildcard src/*.c)
OBJECTS = $(SOURCES:.c=.o)

# --- Build rules ---
ifeq ($(METAMORPHIC),1)
  SEED_FLAG = $(if $(METAMORPHIC_SEED),--seed $(METAMORPHIC_SEED),)

  %.o: %.c
	$(CC) $(CFLAGS) -S -o $(@:.o=.s) $<
	morpheus $(@:.o=.s) $(@:.o=.m.s) --level $(METAMORPHIC_LEVEL) $(SEED_FLAG)
	$(CC) -c -o $@ $(@:.o=.m.s)
	@rm -f $(@:.o=.s) $(@:.o=.m.s)
else
  %.o: %.c
	$(CC) $(CFLAGS) -c -o $@ $<
endif

# --- Targets ---
program: $(OBJECTS)
	$(CC) -o $@ $(OBJECTS)

clean:
	rm -f $(OBJECTS) src/*.s src/*.m.s program
```

Usage:

```bash
make                           # Metamorphic build (random seed)
make METAMORPHIC_SEED=0x42     # Reproducible metamorphic build
make METAMORPHIC=0             # Standard build (no transformation)
make METAMORPHIC_LEVEL=2       # Aggressive transforms
```

### Hand-written Assembly

If your project contains hand-written `.S` files (e.g. syscall stubs), assemble them directly and never pass them through morpheus:

```makefile
# C sources: transform
C_SOURCES = $(filter %.c, $(SOURCES))
C_OBJECTS = $(C_SOURCES:.c=.o)

# ASM sources: assemble directly
S_SOURCES = $(filter %.S, $(SOURCES))
S_OBJECTS = $(S_SOURCES:.S=.o)

%.o: %.S
	$(CC) $(CFLAGS) -c -o $@ $<
```

## Transform Reference

### Level 1: Core Transforms

Conservative substitutions with zero risk of behavioral change.

#### MOV Immediate Mutation

Splits constant loads into two instructions whose combined result equals the original.

```asm
# Original
movq    $0x1234, %rax

# Transformed (one of three variants, random K values each build)
movq    $K1, %rax           # K1 ^ K2 == 0x1234
xorq    $K2, %rax

movq    $K1, %rax           # K1 + K2 == 0x1234
addq    $K2, %rax

movq    $K1, %rax           # K1 - K2 == 0x1234
subq    $K2, %rax
```

This is skipped when the next instruction depends on FLAGS (`jcc`, `setcc`, `cmovcc`, `adc`, `sbb`). Small constants (0, 1, -1) are never transformed. Applied with 50% probability.

#### Zero-Register Variation

Replaces the common zeroing idiom with equivalents.

```asm
# Original
xorl    %eax, %eax

# Variants
movl    $0, %eax            # No FLAGS change (safe)
subl    %eax, %eax          # Same FLAGS behavior as xor
```

#### Register-to-Register MOV to LEA

```asm
# Original
movq    %rbx, %rax

# Transformed
leaq    (%rbx), %rax        # Does not affect FLAGS
```

#### Arithmetic Equivalence

```asm
subq    $16, %rsp   →   addq    $-16, %rsp      # Same FLAGS
subq    $16, %rsp   →   leaq    -16(%rsp), %rsp  # No FLAGS change
addl    $1, %ecx    →   incl    %ecx
subl    $1, %ecx    →   decl    %ecx
```

#### NOP Variation

```asm
nop                 →   xchg    %rax, %rax       # 2-byte encoding
nop                 →   leaq    (%rsi), %rsi     # 3-byte encoding
```

### Level 2: Full Transforms

Level 2 adds higher-impact transforms on top of all Level 1 rules.

#### Dead Code Insertion

Inserts semantically neutral instructions at basic block boundaries (after labels and after unconditional jumps). There are 10 patterns, including identity operations, multi-byte NOPs, and self-canceling pairs:

```asm
xchgq   %rcx, %rcx          # Self-exchange (no-op)
leaq    (%rax), %rax         # Identity LEA
pushq   %rbx / popq  %rbx   # Net-zero stack change
notq    %rcx / notq  %rcx    # Double NOT (identity)
negq    %rdx / negq  %rdx    # Double NEG (identity)
.byte   0x0f, 0x1f, 0x00    # Multi-byte NOP (3 bytes)
```

After unconditional jumps (`jmp`, `ret`), 1-3 dead instructions may be inserted since the code is unreachable.

#### Push/Pop Register Moves

```asm
# Original
movq    %rbx, %rax

# Transformed
pushq   %rbx
popq    %rax
```

Only applied when neither register is `%rsp` and no stack-relative operations (`(%rsp)`, `call`) occur within 3 lines. 32-bit register moves use the 64-bit equivalents for push/pop.

#### TEST-Self Variation

```asm
testl   %eax, %eax  →   orl     %eax, %eax     # Same FLAGS
testl   %eax, %eax  →   andl    %eax, %eax     # Same FLAGS
```

#### Expanded NOP Encodings

At Level 2, NOPs may be replaced with Intel-documented multi-byte NOP encodings from 2 to 7 bytes:

```asm
.byte   0x66, 0x90                              # 2-byte NOP
.byte   0x0f, 0x1f, 0x00                        # 3-byte NOP
.byte   0x0f, 0x1f, 0x40, 0x00                  # 4-byte NOP
.byte   0x0f, 0x1f, 0x44, 0x00, 0x00            # 5-byte NOP
.byte   0x0f, 0x1f, 0x80, 0x00, 0x00, 0x00, 0x00 # 7-byte NOP
```

## Safety Guarantees

morpheus is designed to never produce incorrect code:

1. **Section tracking.** Only transforms instructions inside `.text*` sections. Data sections (`.rdata*`, `.data*`, `.bss*`) pass through unchanged.

2. **Directive preservation.** Assembler directives (`.globl`, `.section`, `.cfi_*`, `.p2align`, `.byte`, etc.) are never modified.

3. **Label reference protection.** Instructions that reference labels or symbols (`$label`, `symbol(%rip)`) are never transformed, preserving address computations.

4. **FLAGS discipline.** Transforms that clobber FLAGS (like MOV immediate mutation) check the next meaningful instruction and skip when it's flag-dependent (`jcc`, `setcc`, `cmovcc`, `adc`, `sbb`).

5. **Stack discipline.** Push/pop substitutions maintain net-zero stack change and avoid red-zone conflicts by checking for nearby stack operations.

6. **RIP-relative safety.** `leaq symbol(%rip), %reg` patterns (PIC address loading) are never transformed.

## Inspiration

Inspired by [DittoBytes](https://github.com/tijme/dittobytes), but takes a different implementation approach to lower complexity. Where DittoBytes uses a custom LLVM fork with MachineFunction-level passes (requiring hours of build time and an LLVM source tree), morpheus operates on GCC's text assembly output with a lightweight Python script. This trades register liveness analysis and instruction reordering for zero dependencies beyond Python 3.6+ and compatibility with any stock GCC or Clang toolchain.

## PIC Shellcode Usage

morpheus was designed for Position Independent Code (PIC) shellcode development. A typical PIC build pipeline:

```
.c → GCC -S → .s → morpheus → .m.s → GCC -c → .o → ld (linker script) → .pe → extract → .bin
```

### Requirements for PIC shellcode

morpheus transforms the assembly, but it does not make arbitrary C code position-independent. Your C code must already be PIC-aware:

- No C runtime (CRT). Use hand-rolled `memcpy`, `memset`, etc.
- API resolution via PEB walk (or equivalent dynamic loading).
- No global/static variables (or place them in `.text` via linker script).
- Compile with `-fno-builtin -nostdlib -ffunction-sections -fdata-sections`.
- Link with a linker script that merges all sections into `.text`.

### Example linker script

See [`templates/linker.ld`](templates/linker.ld) for a minimal linker script that merges all sections into a single `.text` section.

### Example extraction

After linking, extract the raw `.text` section to get flat shellcode:

```bash
objcopy -O binary -j .text output.pe output.bin
```

## Performance

Measured on a 20-file C project producing ~30 KB of PIC shellcode (~7,900 instructions across all translation units). Each row is an average across three builds with different random seeds.

| Metric | Level 1 | Level 2 |
|--------|---------|---------|
| Transforms per build | ~515 | ~700 |
| Instruction coverage | ~6.5% | ~8.9% |
| IMM mutations | ~100 | ~95 |
| Zero-register variations | ~255 | ~250 |
| Register MOV substitutions | ~105 | ~130 |
| Arithmetic equivalences | ~50 | ~190 |
| Dead code insertions | 0 | ~35 |
| Size overhead | ~3.4% (+1 KB) | ~3.4% (+1 KB) |

"Instruction coverage" is the percentage of assembly instructions that are substituted with a semantic equivalent. The actual byte-level difference between two builds is much higher (~95%) because changing an instruction's size shifts all subsequent offsets in position-dependent code, causing a cascade through the binary.

## Python API

```python
from morpheus import MetamorphicTransformer, Rng

rng = Rng(seed=0xDEADBEEF)
transformer = MetamorphicTransformer(rng, level=2)

with open('input.s') as f:
    lines = f.read().splitlines()

result = transformer.transform(lines)
print(f'Applied {transformer.total_transforms} transforms')
print(f'Stats: {transformer.stats}')

with open('output.s', 'w') as f:
    f.write('\n'.join(result) + '\n')
```

## Project Structure

```
morpheus/
├── morpheus/
│   ├── __init__.py          # Package metadata
│   ├── transformer.py       # Core transform engine
│   └── cli.py               # Command-line interface
├── templates/
│   ├── linker.ld            # Example PIC linker script
│   └── Makefile.example     # Example Makefile integration
├── examples/
│   └── standalone/
│       ├── hello.c           # Minimal example
│       └── Makefile           # Working build example
├── pyproject.toml            # Python packaging
├── LICENSE                   # MIT License
└── README.md                 # This file
```

## License

MIT. See [LICENSE](LICENSE).
