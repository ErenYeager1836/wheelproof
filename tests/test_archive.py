import hashlib
import io
import tarfile
import zipfile

import pytest

from wheelproof import _archive
from wheelproof.compare import DIFFERENT, EQUIVALENT, IDENTICAL, compare
from wheelproof.record import strip_credentials

DI = "demo-1.0.dist-info"


def make_wheel(path, files, date_time=(2020, 1, 1, 0, 0, 0)):
    lines = []
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(zipfile.ZipInfo(name, date_time), data)
            lines.append(f"{name},{_archive.record_hash(data)},{len(data)}")
        lines.append(f"{DI}/RECORD,,")
        zf.writestr(zipfile.ZipInfo(f"{DI}/RECORD", date_time), "\n".join(lines) + "\n")
    return path


BASE = {
    "demo/__init__.py": b"x = 1\n",
    f"{DI}/METADATA": b"Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n",
    f"{DI}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
}


def test_record_hash_matches_pep376_form():
    assert _archive.record_hash(b"") == "sha256=47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"


def test_add_to_wheel_keeps_existing_entries_and_updates_record(tmp_path):
    w = make_wheel(tmp_path / "demo-1.0-py3-none-any.whl", BASE)
    before = {i.filename: (i.date_time, i.CRC) for i in zipfile.ZipFile(w).infolist()}
    _archive.add_to_wheel(str(w), {"wheelproof.json": b"{}\n", "sboms/x.json": b"[]"})
    with zipfile.ZipFile(w) as zf:
        assert _archive.check_record(zf) == []
        infos = {i.filename: i for i in zf.infolist()}
        for name, (dt, crc) in before.items():
            if name.endswith("RECORD"):
                continue
            assert infos[name].date_time == dt and infos[name].CRC == crc
        assert zf.read(f"{DI}/wheelproof.json") == b"{}\n"
        assert infos[f"{DI}/sboms/x.json"].date_time == infos[f"{DI}/METADATA"].date_time
        assert zf.namelist()[-1] == f"{DI}/RECORD"


def test_add_to_wheel_is_deterministic(tmp_path):
    a = make_wheel(tmp_path / "a.whl", BASE)
    b = make_wheel(tmp_path / "b.whl", BASE)
    for w in (a, b):
        _archive.add_to_wheel(str(w), {"wheelproof.json": b"{}"})
    assert a.read_bytes() == b.read_bytes()


def test_add_to_wheel_refuses_to_overwrite(tmp_path):
    w = make_wheel(tmp_path / "demo.whl", BASE)
    with pytest.raises(ValueError, match="already contains"):
        _archive.add_to_wheel(str(w), {"METADATA": b"x"})


def test_check_record_reports_tampering(tmp_path):
    good = make_wheel(tmp_path / "good.whl", BASE)
    w = tmp_path / "tampered.whl"
    # Copy the wheel with RECORD unchanged, but change one file and add one.
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(w, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "demo/__init__.py":
                data = b"x = 2\n"
            dst.writestr(info.filename, data)
        dst.writestr("demo/extra.py", b"import os\n")
    with zipfile.ZipFile(w) as zf:
        problems = {(e.path, e.problem) for e in _archive.check_record(zf)}
    assert ("demo/extra.py", "not listed in RECORD") in problems
    assert ("demo/__init__.py", "hash does not match RECORD") in problems


def make_sdist(path, mtime=1_600_000_000):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tf:
        files = {"demo-1.0/PKG-INFO": b"Name: demo\n", "demo-1.0/demo.py": b"x=1\n"}
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), mtime
            tf.addfile(info, io.BytesIO(data))
    import gzip

    with open(path, "wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
        gz.write(raw.getvalue())
    return path


def test_add_to_sdist(tmp_path):
    a = make_sdist(tmp_path / "a.tar.gz")
    b = make_sdist(tmp_path / "b.tar.gz")
    for s in (a, b):
        _archive.add_to_sdist(str(s), {"wheelproof-source.json": b'{"commit": "abc"}\n'})
    assert hashlib.sha256(a.read_bytes()).digest() == hashlib.sha256(b.read_bytes()).digest()
    with tarfile.open(a) as tf:
        m = tf.getmember("demo-1.0/wheelproof-source.json")
        assert m.mtime == 1_600_000_000
        assert tf.extractfile(m).read() == b'{"commit": "abc"}\n'
    assert _archive.sdist_has(str(a), "wheelproof-source.json")
    assert not _archive.sdist_has(str(a), "nope.json")


def test_compare_verdicts(tmp_path):
    a = make_wheel(tmp_path / "a.whl", BASE)
    same = make_wheel(tmp_path / "same.whl", BASE)
    later = make_wheel(tmp_path / "later.whl", BASE, date_time=(2024, 5, 5, 0, 0, 0))
    changed = make_wheel(tmp_path / "changed.whl", {**BASE, "demo/__init__.py": b"x = 2\n"})
    extra = make_wheel(tmp_path / "extra.whl", {**BASE, "demo/evil.py": b"import os\n"})

    assert compare(str(a), str(same)).verdict == IDENTICAL
    assert compare(str(a), str(later)).verdict == EQUIVALENT

    c = compare(str(a), str(changed))
    assert c.verdict == DIFFERENT
    assert [x.path for x in c.changed] == ["demo/__init__.py"]
    assert "+x = 2" in c.changed[0].diff

    c = compare(str(a), str(extra))
    assert c.verdict == DIFFERENT and c.only_in_b == ["demo/evil.py"]


def test_compare_ignores_wheelproof_files(tmp_path):
    a = make_wheel(tmp_path / "a.whl", BASE)
    b = make_wheel(tmp_path / "b.whl", BASE)
    _archive.add_to_wheel(str(a), {"wheelproof.json": b'{"python": "3.12"}'})
    _archive.add_to_wheel(str(b), {"wheelproof.json": b'{"python": "3.13"}'})
    c = compare(str(a), str(b))
    assert c.verdict == EQUIVALENT
    assert c.record_errors_a == c.record_errors_b == []


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://user:tok@github.com/o/r.git", "https://github.com/o/r.git"),
        ("https://x-access-token:ghs_1@github.com/o/r", "https://github.com/o/r"),
        ("https://github.com/o/r", "https://github.com/o/r"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
    ],
)
def test_strip_credentials(url, expected):
    assert strip_credentials(url) == expected
