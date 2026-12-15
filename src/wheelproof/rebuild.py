"""Rebuild a wheel from its build record and compare the result."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Any

from . import backend as wp_backend
from . import compare as wp_compare
from . import record

_RUNNER = r"""
import importlib, json, os, sys
backend, backend_path, outdir = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]
sys.path[:0] = [os.path.abspath(p) for p in backend_path]
module, _, attr = backend.partition(":")
obj = importlib.import_module(module)
for part in filter(None, attr.split(".")):
    obj = getattr(obj, part)
print("WHEELPROOF-RESULT " + json.dumps(obj.build_wheel(outdir)))
"""


class RebuildError(Exception):
    pass


@dataclass
class RebuildResult:
    original: str
    rebuilt: str | None
    comparison: wp_compare.Comparison | None
    warnings: list[str] = field(default_factory=list)
    log: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "original": self.original,
            "rebuilt": self.rebuilt,
            "warnings": self.warnings,
            "comparison": self.comparison.to_dict() if self.comparison else None,
        }


def _run(cmd: list[str], log: list[str], **kw: Any) -> subprocess.CompletedProcess:
    log.append("$ " + " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, **kw)
    log.append(proc.stdout + proc.stderr)
    if proc.returncode != 0:
        raise RebuildError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-4000:]}"
        )
    return proc


def fetch_source(src: dict[str, Any], dest: str, log: list[str]) -> str:
    """Clone the recorded repository at the recorded commit; return the build directory."""
    if not src or not src.get("url") or not src.get("commit"):
        raise RebuildError("the build record names no source repository; pass --source DIR")
    _run(["git", "init", "-q", dest], log)
    _run(["git", "-C", dest, "fetch", "-q", "--depth", "1", src["url"], src["commit"]], log)
    _run(["git", "-C", dest, "checkout", "-q", "FETCH_HEAD"], log)
    return os.path.join(dest, src["subdirectory"]) if src.get("subdirectory") else dest


def _python_for(rec: dict[str, Any], venv: str, log: list[str], warnings: list[str]) -> str:
    want = rec["python"]["version"]
    uv = shutil.which("uv")
    if not uv:
        raise RebuildError("rebuild needs uv on PATH (https://docs.astral.sh/uv/)")
    impl = rec["python"]["implementation"]
    request = f"{impl}@{want}" if impl != "cpython" else want
    try:
        _run([uv, "venv", "-q", "--python", request, venv], log)
    except RebuildError:
        minor = ".".join(want.split(".")[:2])
        warnings.append(f"Python {want} unavailable; rebuilt with the newest {minor}")
        _run([uv, "venv", "-q", "--python", minor, venv], log)
    return os.path.join(venv, "Scripts" if os.name == "nt" else "bin", "python")


def _environment_warnings(rec: dict[str, Any]) -> list[str]:
    out = []
    py = rec["python"]
    if py["platform"] != sys.platform or py["machine"] != platform.machine():
        out.append(
            f"recorded on {py['platform']}/{py['machine']}, rebuilding on "
            f"{sys.platform}/{platform.machine()}"
        )
    lib, ver = platform.libc_ver()
    here = f"{lib} {ver}".strip() or None
    if py.get("libc") != here:
        out.append(f"recorded libc {py.get('libc')}, here {here}")
    have = record.toolchain()
    for tool, line in sorted(rec.get("toolchain", {}).items()):
        if have.get(tool) != line:
            out.append(f"{tool}: recorded '{line}', here '{have.get(tool, 'not found')}'")
    src = rec.get("source") or {}
    if src.get("dirty"):
        out.append("the original build was from a checkout with uncommitted changes")
    return out


def rebuild(wheel: str, source: str | None = None, workdir: str | None = None) -> RebuildResult:
    rec = wp_backend.load_record(wheel)
    if rec is None:
        raise RebuildError(f"{os.path.basename(wheel)} has no wheelproof build record")
    log: list[str] = []
    warnings = _environment_warnings(rec)
    own_tmp = workdir is None
    work = os.path.abspath(workdir) if workdir else tempfile.mkdtemp(prefix="wheelproof-")
    try:
        if source:
            build_dir = os.path.abspath(source)
        else:
            build_dir = fetch_source(rec.get("source") or {}, os.path.join(work, "src"), log)
        py = _python_for(rec, os.path.join(work, "venv"), log, warnings)

        pins = [
            f"{d['name']}=={d['version']}" for d in rec["environment"] if d["name"] != "wheelproof"
        ]
        if pins:
            _run(
                [
                    shutil.which("uv") or "uv",
                    "pip",
                    "install",
                    "-q",
                    "--python",
                    py,
                    "--no-deps",
                    *pins,
                ],
                log,
            )

        drop = set(record.DEFAULT_ENV_VARS) | {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}
        env = {k: v for k, v in os.environ.items() if k not in drop}
        env.update(rec.get("env") or {})
        if rec["build_system"].get("remap_paths"):
            env = record.apply_remap(env, build_dir)
        out = os.path.join(work, "dist")
        os.makedirs(out, exist_ok=True)
        bs = rec["build_system"]
        proc = _run(
            [py, "-c", _RUNNER, bs["backend"], json.dumps(bs.get("backend_path") or []), out],
            log,
            cwd=build_dir,
            env=env,
        )
        marker = [s for s in proc.stdout.splitlines() if s.startswith("WHEELPROOF-RESULT ")]
        if not marker:
            raise RebuildError("the build backend did not report a wheel name")
        rebuilt = os.path.join(out, json.loads(marker[-1].split(" ", 1)[1]))
        result = RebuildResult(
            wheel,
            rebuilt if not own_tmp else None,
            wp_compare.compare(wheel, rebuilt),
            warnings,
            "\n".join(log),
        )
        return result
    finally:
        if own_tmp:
            shutil.rmtree(work, ignore_errors=True)
