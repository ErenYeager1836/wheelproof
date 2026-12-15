"""Reading and rewriting wheels and sdists without disturbing their contents."""

from __future__ import annotations

import base64
import csv
import gzip
import hashlib
import io
import os
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass


def record_hash(data: bytes) -> str:
    """Return a hash in the form RECORD files use (PEP 376 / PEP 427)."""
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def dist_info_dir(names: list[str]) -> str:
    """Return the single top-level ``*.dist-info`` directory of a wheel."""
    found = {n.split("/", 1)[0] for n in names if n.split("/", 1)[0].endswith(".dist-info")}
    if len(found) != 1:
        raise ValueError(f"expected exactly one .dist-info directory, found {sorted(found)}")
    return found.pop()


@dataclass(frozen=True)
class RecordError:
    path: str
    problem: str


def check_record(zf: zipfile.ZipFile) -> list[RecordError]:
    """Check a wheel's RECORD against its contents.

    Returns one entry per problem: a file whose hash or size doesn't match, a
    file listed but missing, or a file present but not listed.
    """
    names = [i.filename for i in zf.infolist() if not i.is_dir()]
    record_path = dist_info_dir(names) + "/RECORD"
    if record_path not in names:
        return [RecordError(record_path, "missing")]
    rows = csv.reader(io.StringIO(zf.read(record_path).decode("utf-8")))
    listed: dict[str, tuple[str, str]] = {}
    for row in rows:
        if not row:
            continue
        path, digest, size = (row + ["", ""])[:3]
        listed[path] = (digest, size)
    errors = []
    for name in names:
        if name == record_path or name.endswith((".jws", ".p7s")) and name.startswith(record_path):
            continue
        if name not in listed:
            errors.append(RecordError(name, "not listed in RECORD"))
            continue
        digest, size = listed.pop(name)
        data = zf.read(name)
        if digest and digest != record_hash(data):
            errors.append(RecordError(name, "hash does not match RECORD"))
        elif size and int(size) != len(data):
            errors.append(RecordError(name, "size does not match RECORD"))
    listed.pop(record_path, None)
    errors.extend(RecordError(p, "listed in RECORD but missing") for p in listed)
    return errors


def add_to_wheel(path: str, files: dict[str, bytes]) -> None:
    """Add files to a wheel in place and list them in its RECORD.

    ``files`` maps paths relative to the ``.dist-info`` directory to contents.
    Every existing entry is copied unchanged (same bytes, timestamp,
    permissions and compression). New entries take the timestamp of the
    wheel's METADATA entry, so a deterministic build stays deterministic.
    """
    with zipfile.ZipFile(path) as src:
        infos = src.infolist()
        names = [i.filename for i in infos]
        di = dist_info_dir(names)
        record_name = f"{di}/RECORD"
        new = {f"{di}/{rel}": data for rel, data in files.items()}
        clash = sorted(set(new) & set(names))
        if clash:
            raise ValueError(f"wheel already contains {clash}")
        metadata_info = src.getinfo(f"{di}/METADATA")
        record = src.read(record_name).decode("utf-8")

        lines = [
            line for line in record.splitlines() if line and not line.startswith(record_name + ",")
        ]
        for name, data in new.items():
            lines.append(_csv_row(name, record_hash(data), str(len(data))))
        lines.append(_csv_row(record_name, "", ""))
        new_record = ("\n".join(lines) + "\n").encode("utf-8")

        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".whl")
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp, "w") as dst:
                for info in infos:
                    if info.filename == record_name:
                        continue
                    dst.writestr(info, src.read(info), compress_type=info.compress_type)
                for name, data in new.items():
                    dst.writestr(_entry(name, metadata_info), data)
                dst.writestr(_entry(record_name, metadata_info), new_record)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise


def _entry(name: str, like: zipfile.ZipInfo) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=like.date_time)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def _csv_row(*fields: str) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(fields)
    return buf.getvalue()


def add_to_sdist(path: str, files: dict[str, bytes]) -> None:
    """Add files to the top-level directory of a ``.tar.gz`` sdist in place.

    Existing members are copied unchanged. New members copy the mtime,
    owner and group of the sdist's PKG-INFO, and the gzip header carries no
    timestamp, so a deterministic sdist stays deterministic.
    """
    with tarfile.open(path, "r:gz") as src:
        members = src.getmembers()
        top = members[0].name.split("/", 1)[0]
        try:
            pkg_info = src.getmember(f"{top}/PKG-INFO")
        except KeyError as exc:
            raise ValueError(f"{path} has no {top}/PKG-INFO") from exc
        existing = {m.name for m in members}
        new = {f"{top}/{rel}": data for rel, data in files.items()}
        clash = sorted(set(new) & existing)
        if clash:
            raise ValueError(f"sdist already contains {clash}")
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w", format=src.format or tarfile.PAX_FORMAT) as dst:
            for m in members:
                dst.addfile(m, src.extractfile(m) if m.isfile() else None)
            for name, data in new.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mtime = pkg_info.mtime
                info.mode = 0o644
                info.uid, info.gid = pkg_info.uid, pkg_info.gid
                info.uname, info.gname = pkg_info.uname, pkg_info.gname
                dst.addfile(info, io.BytesIO(data))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tar.gz")
    os.close(fd)
    try:
        with (
            open(tmp, "wb") as fh,
            gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz,
        ):
            gz.write(raw.getvalue())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def sdist_has(path: str, name: str) -> bool:
    """Return True if a ``.tar.gz`` sdist has ``name`` in its top-level directory."""
    with tarfile.open(path, "r:gz") as tf:
        first = tf.next()
        if first is None:
            return False
        top = first.name.split("/", 1)[0]
        try:
            tf.getmember(f"{top}/{name}")
        except KeyError:
            return False
        return True


def read_from_sdist_tree(root: str, name: str) -> bytes | None:
    """Read a file that ``add_to_sdist`` placed at the top of an unpacked sdist."""
    p = os.path.join(root, name)
    if os.path.isfile(p):
        with open(p, "rb") as fh:
            return fh.read()
    return None
