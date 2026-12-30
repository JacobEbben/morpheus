"""morpheus — Metamorphic x86_64 assembly transformer.

Substitutes instructions with semantically equivalent alternatives in GCC's
AT&T syntax assembly output, producing structurally unique binaries on every
build. Designed for PIC shellcode but works on any x86_64 assembly.
"""

__version__ = "1.0.0"

from .transformer import MetamorphicTransformer, Rng
