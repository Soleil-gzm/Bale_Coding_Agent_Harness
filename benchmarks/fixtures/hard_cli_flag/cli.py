import argparse
import sys

import runner


def build_parser():
    parser = argparse.ArgumentParser(prog="linecount")
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--verbose", action="store_true", help="Print a line per file before the total.")
    return parser


def main(argv=None, out=sys.stdout):
    args = build_parser().parse_args(argv)
    runner.run(args.paths, out)
    return 0
