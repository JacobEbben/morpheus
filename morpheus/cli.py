"""Command-line interface for morpheus."""
import sys
import argparse

from .transformer import Rng, MetamorphicTransformer


def parse_seed(s):
    return int(s, 0)


def main():
    parser = argparse.ArgumentParser(
        prog='morpheus',
        description='Metamorphic x86_64 assembly transformer — produce structurally '
                     'unique binaries from the same source on every build.',
    )
    parser.add_argument('input', help='Input .s file (GCC -S output), or - for stdin')
    parser.add_argument('output', help='Output .s file (transformed), or - for stdout')
    parser.add_argument(
        '--seed', type=parse_seed, default=None,
        help='PRNG seed (hex or decimal). Random if omitted.',
    )
    parser.add_argument(
        '--level', type=int, default=1, choices=[1, 2],
        help='Transform level: 1=core (default), 2=full',
    )
    parser.add_argument(
        '--stats', action='store_true',
        help='Print transform statistics to stderr',
    )
    parser.add_argument(
        '--quiet', action='store_true',
        help='Suppress all stderr output',
    )
    args = parser.parse_args()

    seed = args.seed if args.seed is not None else Rng.random_seed()
    rng = Rng(seed)
    transformer = MetamorphicTransformer(rng, level=args.level)

    if args.input == '-':
        lines = sys.stdin.read().splitlines()
    else:
        with open(args.input, 'r') as f:
            lines = f.read().splitlines()

    result = transformer.transform(lines)

    if args.output == '-':
        sys.stdout.write('\n'.join(result))
        if result:
            sys.stdout.write('\n')
    else:
        with open(args.output, 'w') as f:
            f.write('\n'.join(result))
            if result:
                f.write('\n')

    if not args.quiet:
        total = transformer.total_transforms
        s = transformer.stats
        print(
            f'  morpheus: {total} transforms '
            f'(imm={s["mov_imm"]} zero={s["xor_zero"]} '
            f'reg={s["mov_reg"]} arith={s["arith"]} '
            f'nop={s["nop"]} dead={s["dead_code"]}) '
            f'seed=0x{seed:016X}',
            file=sys.stderr,
        )

    if args.stats:
        print(f'\nSeed: 0x{seed:016X}', file=sys.stderr)
        print(f'Level: {args.level}', file=sys.stderr)
        for k, v in transformer.stats.items():
            print(f'  {k}: {v}', file=sys.stderr)
        print(f'  total: {transformer.total_transforms}', file=sys.stderr)


if __name__ == '__main__':
    main()
