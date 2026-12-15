"""PEP 517 build backend that wraps another backend and records the build.

Use it in ``pyproject.toml``::

    [build-system]
    requires = ["wheelproof", "hatchling"]
    build-backend = "wheelproof.backend"

    [tool.wheelproof]
    backend = "hatchling.build"

Every hook is passed to the wrapped backend unchanged. After the wrapped
backend has written a wheel, ``wheelproof.json`` and a CycloneDX SBOM are
added to its ``.dist-info`` directory and listed in RECORD. After it has
written an sdist, ``wheelproof-source.json`` (the source commit) is added at
its top level, so a wheel later built from that sdist still names its commit.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import zipfile
from typing import Any

from . import _archive, record

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


class ConfigError(Exception):
    pass


def _pyproject() -> dict[str, Any]:
    try:
        with open("pyproject.toml", "rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ConfigError("wheelproof.backend needs a pyproject.toml in the source tree") from exc


def _config() -> dict[str, Any]:
    data = _pyproject()
    cfg = data.get("tool", {}).get("wheelproof", {})
    backend = cfg.get("backend")
    if not isinstance(backend, str) or not backend:
        raise ConfigError(
            'set [tool.wheelproof] backend = "<module>" to the build backend to wrap, '
            'for example "hatchling.build" or "setuptools.build_meta"'
        )
    if backend.split(":")[0].startswith("wheelproof"):
        raise ConfigError("[tool.wheelproof] backend cannot be wheelproof itself")
    backend_path = cfg.get("backend-path") or []
    extra_env = cfg.get("record-env") or []
    if not all(isinstance(p, str) for p in backend_path):
        raise ConfigError("[tool.wheelproof] backend-path must be a list of strings")
    if not all(isinstance(e, str) for e in extra_env):
        raise ConfigError("[tool.wheelproof] record-env must be a list of strings")
    remap = cfg.get("remap-paths", True)
    if not isinstance(remap, bool):
        raise ConfigError("[tool.wheelproof] remap-paths must be true or false")
    requires = data.get("build-system", {}).get("requires", [])
    return {
        "backend": backend,
        "backend_path": backend_path,
        "extra_env": extra_env,
        "requires": list(requires),
        "remap_paths": remap,
    }


def _load(backend: str, backend_path: list[str]) -> Any:
    for p in reversed(backend_path):
        full = os.path.abspath(p)
        if full not in sys.path:
            sys.path.insert(0, full)
    module, _, attr = backend.partition(":")
    obj = importlib.import_module(module)
    for part in filter(None, attr.split(".")):
        obj = getattr(obj, part)
    return obj


def _inner() -> Any:
    cfg = _config()
    return _load(cfg["backend"], cfg["backend_path"])


def _collect(cfg: dict[str, Any]) -> dict[str, Any]:
    return record.collect(
        root=os.getcwd(),
        backend=cfg["backend"],
        backend_path=cfg["backend_path"],
        requires=cfg["requires"],
        extra_env=cfg["extra_env"],
        from_sdist=_archive.read_from_sdist_tree(os.getcwd(), record.SDIST_SOURCE_NAME),
        remap_paths=cfg["remap_paths"],
    )


def _stamp_wheel(path: str, cfg: dict[str, Any], rec: dict[str, Any]) -> None:
    with zipfile.ZipFile(path) as zf:
        di = _archive.dist_info_dir(zf.namelist())
    name, version = di[: -len(".dist-info")].rsplit("-", 1)
    rec["wheel"] = os.path.basename(path)
    if rec["wheel"].endswith("-none-any.whl"):
        # A pure-Python wheel contains no compiled code, so the compilers on
        # PATH don't affect it.
        rec["toolchain"] = {}
    _archive.add_to_wheel(
        path,
        {
            record.RECORD_NAME: record.to_json(rec),
            record.SBOM_NAME: record.to_json(record.cyclonedx(rec, name, version)),
        },
    )


# Mandatory hooks ------------------------------------------------------------


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    cfg = _config()
    inner = _load(cfg["backend"], cfg["backend_path"])
    rec = _collect(cfg)  # before remapping, so the record holds the user's own flags
    saved = dict(os.environ)
    if cfg["remap_paths"]:
        os.environ.update(record.apply_remap(dict(os.environ), os.getcwd()))
    try:
        name = inner.build_wheel(wheel_directory, config_settings, metadata_directory)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    _stamp_wheel(os.path.join(wheel_directory, name), cfg, rec)
    return name


def build_sdist(sdist_directory, config_settings=None):
    cfg = _config()
    inner = _load(cfg["backend"], cfg["backend_path"])
    name = inner.build_sdist(sdist_directory, config_settings)
    path = os.path.join(sdist_directory, name)
    src = record.detect_source(
        os.getcwd(), _archive.read_from_sdist_tree(os.getcwd(), record.SDIST_SOURCE_NAME)
    )
    if src and name.endswith(".tar.gz") and not _archive.sdist_has(path, record.SDIST_SOURCE_NAME):
        carried = {k: v for k, v in src.items() if k != "detected_from"}
        _archive.add_to_sdist(path, {record.SDIST_SOURCE_NAME: record.to_json(carried)})
    return name


# Optional hooks: present only when the wrapped backend has them -------------


def _passthrough(name: str):
    def hook(*args, **kwargs):
        return getattr(_inner(), name)(*args, **kwargs)

    hook.__name__ = name
    return hook


_OPTIONAL = {
    "get_requires_for_build_wheel",
    "get_requires_for_build_sdist",
    "prepare_metadata_for_build_wheel",
    "get_requires_for_build_editable",
    "prepare_metadata_for_build_editable",
    # Editable wheels point at the working tree; there is nothing to rebuild,
    # so they pass through unrecorded.
    "build_editable",
}


def __getattr__(name: str):
    if name in _OPTIONAL:
        if hasattr(_inner(), name):
            return _passthrough(name)
    raise AttributeError(name)


def load_record(path: str) -> dict[str, Any] | None:
    """Return the build record stored in a wheel, or None if it has none."""
    with zipfile.ZipFile(path) as zf:
        di = _archive.dist_info_dir(zf.namelist())
        try:
            return json.loads(zf.read(f"{di}/{record.RECORD_NAME}"))
        except KeyError:
            return None
