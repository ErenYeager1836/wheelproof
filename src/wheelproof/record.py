"""Collect the build record: where the source came from and what built it."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
from importlib import metadata
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from . import __version__

SCHEMA = "https://github.com/ErenYeager1836/wheelproof/schema/build-record/v1"
RECORD_NAME = "wheelproof.json"
SBOM_NAME = "sboms/wheelproof.cdx.json"
SDIST_SOURCE_NAME = "wheelproof-source.json"

# Environment variables that change what a build produces. Values are
# recorded; anything not on this list (or added in [tool.wheelproof]) is not,
# so secrets in the build environment never end up in a wheel.
DEFAULT_ENV_VARS = (
    "SOURCE_DATE_EPOCH",
    "PYTHONHASHSEED",
    "CC",
    "CXX",
    "CFLAGS",
    "CXXFLAGS",
    "CPPFLAGS",
    "LDFLAGS",
    "ARCHFLAGS",
    "MACOSX_DEPLOYMENT_TARGET",
    "_PYTHON_HOST_PLATFORM",
    "SETUPTOOLS_SCM_PRETEND_VERSION",
    "RUSTFLAGS",
    "CARGO_BUILD_TARGET",
    "MATURIN_PEP517_ARGS",
    "CMAKE_ARGS",
    "CMAKE_GENERATOR",
    "AUDITWHEEL_PLAT",
)

# Toolchains worth recording when present on PATH, with the flag that prints
# a version.
TOOLS = (
    ("cc", "--version"),
    ("c++", "--version"),
    ("gcc", "--version"),
    ("clang", "--version"),
    ("rustc", "--version"),
    ("cargo", "--version"),
    ("cmake", "--version"),
    ("ninja", "--version"),
    ("gfortran", "--version"),
)


def remap_flags(root: str) -> dict[str, str]:
    """Compiler flags that strip the build directory from compiled output.

    Compilers embed the directory they ran in (DWARF ``DW_AT_comp_dir``,
    ``__FILE__``, Rust panic locations), so two builds of the same commit in
    different directories differ. Mapping that directory to ``.`` removes
    the difference. The returned values are appended to any already set.
    """
    root = os.path.realpath(root)
    c_flag = f"-ffile-prefix-map={root}=."
    return {
        "CFLAGS": c_flag,
        "CXXFLAGS": c_flag,
        "RUSTFLAGS": f"--remap-path-prefix={root}=.",
    }


def apply_remap(env: dict[str, str], root: str) -> dict[str, str]:
    """Return ``env`` with the remap flags for ``root`` appended."""
    out = dict(env)
    for name, flag in remap_flags(root).items():
        out[name] = f"{out[name]} {flag}" if out.get(name) else flag
    return out


def _run(cmd: list[str], cwd: str | None = None) -> str | None:
    try:
        out = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=20, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return out.strip() or None


def strip_credentials(url: str) -> str:
    """Remove user:password@ from a URL; leave scp-style git URLs alone."""
    if "://" not in url:
        return url
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


def source_from_git(root: str) -> dict[str, Any] | None:
    commit = _run(["git", "rev-parse", "HEAD"], cwd=root)
    if not commit or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        return None
    toplevel = _run(["git", "rev-parse", "--show-toplevel"], cwd=root) or root
    subdir = os.path.relpath(os.path.realpath(root), os.path.realpath(toplevel))
    remote = _run(["git", "config", "--get", "remote.origin.url"], cwd=root)
    status = _run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root)
    return {
        "vcs": "git",
        "url": strip_credentials(remote) if remote else None,
        "commit": commit,
        "subdirectory": None if subdir == "." else subdir.replace(os.sep, "/"),
        "dirty": bool(status),
        "detected_from": "git",
    }


def source_from_ci() -> dict[str, Any] | None:
    env = os.environ
    if env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_SHA"):
        server = env.get("GITHUB_SERVER_URL", "https://github.com")
        return {
            "vcs": "git",
            "url": f"{server}/{env['GITHUB_REPOSITORY']}",
            "commit": env["GITHUB_SHA"],
            "subdirectory": None,
            "dirty": None,
            "detected_from": "github-actions",
        }
    if env.get("GITLAB_CI") == "true" and env.get("CI_COMMIT_SHA"):
        return {
            "vcs": "git",
            "url": env.get("CI_PROJECT_URL"),
            "commit": env["CI_COMMIT_SHA"],
            "subdirectory": None,
            "dirty": None,
            "detected_from": "gitlab-ci",
        }
    return None


def detect_source(root: str, from_sdist: bytes | None = None) -> dict[str, Any] | None:
    """Work out where the source being built came from.

    Order: a git checkout, then a record carried inside an sdist (so a wheel
    built from an sdist still names its commit), then CI environment
    variables.
    """
    found = source_from_git(root)
    if found:
        return found
    if from_sdist:
        try:
            carried = json.loads(from_sdist)
        except ValueError:
            carried = None
        if isinstance(carried, dict) and carried.get("commit"):
            return {**carried, "detected_from": "sdist"}
    return source_from_ci()


def build_environment() -> list[dict[str, str]]:
    """List every distribution importable by the build, as name and version."""
    seen: dict[str, dict[str, str]] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if not name:
            continue
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in seen:  # first on sys.path wins, like import does
            continue
        seen[key] = {"name": key, "version": dist.version}
    return sorted(seen.values(), key=lambda d: d["name"])


def toolchain() -> dict[str, str]:
    found = {}
    for tool, flag in TOOLS:
        path = shutil.which(tool)
        if not path:
            continue
        out = _run([path, flag])
        if out:
            found[tool] = out.splitlines()[0]
    return found


def python_info() -> dict[str, Any]:
    libc, libc_version = platform.libc_ver()
    return {
        "implementation": sys.implementation.name,
        "version": platform.python_version(),
        "cache_tag": sys.implementation.cache_tag,
        "platform": sys.platform,
        "machine": platform.machine(),
        "libc": f"{libc} {libc_version}".strip() or None,
        "isolated_env": sys.prefix != sys.base_prefix,
    }


def recorded_env(extra: list[str]) -> dict[str, str]:
    names = list(DEFAULT_ENV_VARS) + [n for n in extra if n not in DEFAULT_ENV_VARS]
    return {n: os.environ[n] for n in names if n in os.environ}


def collect(
    *,
    root: str,
    backend: str,
    backend_path: list[str] | None,
    requires: list[str],
    extra_env: list[str],
    from_sdist: bytes | None,
    remap_paths: bool = True,
) -> dict[str, Any]:
    return {
        "$schema": SCHEMA,
        "generator": f"wheelproof {__version__}",
        "source": detect_source(root, from_sdist),
        "build_system": {
            "backend": backend,
            "backend_path": backend_path or None,
            "requires": requires,
            "remap_paths": remap_paths,
        },
        "python": python_info(),
        "environment": build_environment(),
        "toolchain": toolchain(),
        "env": recorded_env(extra_env),
    }


def to_json(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")


def cyclonedx(record: dict[str, Any], name: str, version: str) -> dict[str, Any]:
    """Describe the build environment as a CycloneDX 1.6 SBOM (PEP 770).

    The package is the SBOM's subject; the build environment goes under
    ``formulation``, which CycloneDX defines for "how this was made".
    """

    def purl(n: str, v: str) -> str:
        return f"pkg:pypi/{n}@{v}"

    subject = re.sub(r"[-_.]+", "-", name).lower()
    components = [
        {
            "type": "library",
            "bom-ref": purl(d["name"], d["version"]),
            "name": d["name"],
            "version": d["version"],
            "purl": purl(d["name"], d["version"]),
        }
        for d in record["environment"]
    ]
    for tool, line in sorted(record["toolchain"].items()):
        components.append(
            {"type": "application", "bom-ref": f"tool:{tool}", "name": tool, "description": line}
        )
    py = record["python"]
    components.append(
        {
            "type": "platform",
            "bom-ref": "python",
            "name": py["implementation"],
            "version": py["version"],
        }
    )
    bom: dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "tools": {
                "components": [
                    {"type": "application", "name": "wheelproof", "version": __version__}
                ]
            },
            "component": {
                "type": "library",
                "bom-ref": purl(subject, version),
                "name": subject,
                "version": version,
                "purl": purl(subject, version),
            },
        },
        "formulation": [{"bom-ref": "build", "components": components}],
    }
    src = record.get("source")
    if src and src.get("url"):
        bom["metadata"]["component"]["externalReferences"] = [
            {"type": "vcs", "url": src["url"], "comment": f"commit {src['commit']}"}
        ]
    return bom
