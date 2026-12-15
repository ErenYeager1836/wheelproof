"""Command line: ``wheelproof inspect | diff | rebuild``.

Exit codes: 0 the wheels match (or the record was shown), 1 they differ or
a RECORD is inconsistent, 2 an error stopped the check.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from . import compare as wp_compare
from .backend import load_record
from .rebuild import RebuildError, rebuild


def _print_comparison(c: wp_compare.Comparison, label_a: str, label_b: str) -> None:
    print(f"verdict: {c.verdict}")
    for p in c.only_in_a:
        print(f"  only in {label_a}: {p}")
    for p in c.only_in_b:
        print(f"  only in {label_b}: {p}")
    for ch in c.changed:
        print(f"  changed: {ch.path} ({ch.size_a} -> {ch.size_b} bytes)")
        for line in ch.diff:
            print(f"    {line}")
    for e in c.record_errors_a:
        print(f"  RECORD problem in {label_a}: {e}")
    for e in c.record_errors_b:
        print(f"  RECORD problem in {label_b}: {e}")


def _status(c: wp_compare.Comparison) -> int:
    ok = c.verdict in (wp_compare.IDENTICAL, wp_compare.EQUIVALENT)
    return 0 if ok and not (c.record_errors_a or c.record_errors_b) else 1


def cmd_inspect(args: argparse.Namespace) -> int:
    rec = load_record(args.wheel)
    if rec is None:
        print(f"{args.wheel}: no wheelproof build record", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rec, indent=2, sort_keys=True))
        return 0
    src = rec.get("source") or {}
    py = rec["python"]
    bs = rec["build_system"]
    print(f"wheel:    {rec.get('wheel')}")
    if src:
        dirty = " (uncommitted changes)" if src.get("dirty") else ""
        sub = f" subdirectory {src['subdirectory']}" if src.get("subdirectory") else ""
        print(f"source:   {src.get('url') or '?'} @ {src.get('commit')}{sub}{dirty}")
        print(f"          found via {src.get('detected_from')}")
    else:
        print("source:   unknown (not built from a git checkout, a recorded sdist or CI)")
    print(f"backend:  {bs['backend']}  requires {', '.join(bs['requires']) or '-'}")
    print(
        f"python:   {py['implementation']} {py['version']} on {py['platform']}/{py['machine']}"
        + (f", {py['libc']}" if py.get("libc") else "")
    )
    env = rec.get("environment", [])
    print(f"build env ({len(env)} distributions):")
    for d in env:
        print(f"  {d['name']}=={d['version']}")
    for tool, line in sorted(rec.get("toolchain", {}).items()):
        print(f"tool:     {tool}: {line}")
    for k, v in sorted(rec.get("env", {}).items()):
        print(f"env:      {k}={v}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    c = wp_compare.compare(args.a, args.b, args.diff_lines)
    if args.json:
        print(json.dumps(c.to_dict(), indent=2))
    else:
        _print_comparison(c, "A", "B")
    return _status(c)


def cmd_rebuild(args: argparse.Namespace) -> int:
    try:
        r = rebuild(args.wheel, source=args.source, workdir=args.workdir)
    except RebuildError as exc:
        print(f"rebuild failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(r.to_dict(), indent=2))
    else:
        for w in r.warnings:
            print(f"warning: {w}")
        _print_comparison(r.comparison, "original", "rebuild")
    return _status(r.comparison)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wheelproof", description=__doc__.splitlines()[0])
    ap.add_argument("--version", action="version", version=f"wheelproof {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("inspect", help="show the build record stored in a wheel")
    p.add_argument("wheel")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("diff", help="compare two wheels by content")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--json", action="store_true")
    p.add_argument("--diff-lines", type=int, default=40, help="max diff lines per changed file")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("rebuild", help="rebuild a wheel from its record and compare")
    p.add_argument("wheel")
    p.add_argument("--source", help="use this source tree instead of cloning the recorded commit")
    p.add_argument("--workdir", help="keep the clone, venv and rebuilt wheel here")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_rebuild)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError) as exc:
        print(f"wheelproof: {exc}", file=sys.stderr)
        return 2
