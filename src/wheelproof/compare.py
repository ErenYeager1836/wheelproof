"""Compare two wheels by content, ignoring how the zip was packed."""

from __future__ import annotations

import difflib
import hashlib
import zipfile
from dataclasses import dataclass, field
from typing import Any

from . import _archive, record

IDENTICAL = "identical"  # byte-for-byte the same file
EQUIVALENT = "equivalent"  # same files with the same contents
DIFFERENT = "different"


@dataclass
class Changed:
    path: str
    size_a: int
    size_b: int
    diff: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    verdict: str
    only_in_a: list[str]
    only_in_b: list[str]
    changed: list[Changed]
    record_errors_a: list[str]
    record_errors_b: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "only_in_a": self.only_in_a,
            "only_in_b": self.only_in_b,
            "changed": [
                {"path": c.path, "size_a": c.size_a, "size_b": c.size_b, "diff": c.diff}
                for c in self.changed
            ],
            "record_errors_a": self.record_errors_a,
            "record_errors_b": self.record_errors_b,
        }


def _ignored(di: str) -> set[str]:
    # RECORD only restates the hashes of the other files, and wheelproof's own
    # files describe the build rather than the package.
    return {f"{di}/RECORD", f"{di}/{record.RECORD_NAME}", f"{di}/{record.SBOM_NAME}"}


def _contents(zf: zipfile.ZipFile) -> dict[str, bytes]:
    names = [i.filename for i in zf.infolist() if not i.is_dir()]
    skip = _ignored(_archive.dist_info_dir(names))
    return {n: zf.read(n) for n in names if n not in skip}


def _text_diff(a: bytes, b: bytes, path: str, limit: int) -> list[str]:
    try:
        ta, tb = a.decode("utf-8"), b.decode("utf-8")
    except UnicodeDecodeError:
        ha, hb = hashlib.sha256(a).hexdigest()[:16], hashlib.sha256(b).hexdigest()[:16]
        return [f"binary: sha256 {ha} -> {hb}"]
    lines = list(
        difflib.unified_diff(
            ta.splitlines(), tb.splitlines(), f"a/{path}", f"b/{path}", lineterm="", n=1
        )
    )
    if len(lines) > limit:
        lines = lines[:limit] + [f"... {len(lines) - limit} more lines"]
    return lines


def compare(path_a: str, path_b: str, diff_lines: int = 40) -> Comparison:
    with open(path_a, "rb") as fa, open(path_b, "rb") as fb:
        if fa.read() == fb.read():
            with zipfile.ZipFile(path_a) as za:
                errs = [f"{e.path}: {e.problem}" for e in _archive.check_record(za)]
            return Comparison(IDENTICAL, [], [], [], errs, errs)
    with zipfile.ZipFile(path_a) as za, zipfile.ZipFile(path_b) as zb:
        ca, cb = _contents(za), _contents(zb)
        errs_a = [f"{e.path}: {e.problem}" for e in _archive.check_record(za)]
        errs_b = [f"{e.path}: {e.problem}" for e in _archive.check_record(zb)]
    only_a = sorted(set(ca) - set(cb))
    only_b = sorted(set(cb) - set(ca))
    changed = [
        Changed(p, len(ca[p]), len(cb[p]), _text_diff(ca[p], cb[p], p, diff_lines))
        for p in sorted(set(ca) & set(cb))
        if ca[p] != cb[p]
    ]
    verdict = EQUIVALENT if not (only_a or only_b or changed) else DIFFERENT
    return Comparison(verdict, only_a, only_b, changed, errs_a, errs_b)
