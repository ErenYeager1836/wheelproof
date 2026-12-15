# wheelproof design

## Problem

To check that a published wheel matches its source, someone has to rebuild
it. Studies of rebuilding PyPI releases in 2026 found that the most common
reason a rebuild can't even start is not knowing which commit to build, and
the most common reason a native rebuild doesn't match is a different
version of a build tool. Both facts exist at build time and are thrown away.

## Approach

Record them at build time, in the wheel, from inside the build backend.

A wrapper backend was chosen over the alternatives:

- **A frontend plugin** (pip, build, uv) would need one implementation per
  frontend, and cibuildwheel, maturin's own frontend and others would each
  need their own.
- **A post-build tool** that stamps wheels after the fact can't see the
  build environment: by then the isolated environment is gone.
- **Changing each backend** is the long-term answer (and what a future
  standard would ask for), but a wrapper works today with every backend and
  shows what the standard's content should be.

The wrapper sees exactly what the wrapped backend sees: the same `sys.path`
(so the same isolated environment), the same working directory and the same
environment variables.

## The record (`wheelproof.json`, schema v1)

```json
{
  "$schema": "https://github.com/ErenYeager1836/wheelproof/schema/build-record/v1",
  "generator": "wheelproof 0.1.0",
  "wheel": "demo-1.0-py3-none-any.whl",
  "source": {
    "vcs": "git",
    "url": "https://github.com/you/demo",
    "commit": "f36fbb5bacc88e4bd08c312fd7a51711f2a571fc",
    "subdirectory": null,
    "dirty": false,
    "detected_from": "git"
  },
  "build_system": {
    "backend": "hatchling.build",
    "backend_path": null,
    "requires": ["wheelproof", "hatchling==1.27.0"],
    "remap_paths": true
  },
  "python": {
    "implementation": "cpython", "version": "3.13.18", "cache_tag": "cpython-313",
    "platform": "linux", "machine": "x86_64", "libc": "glibc 2.39",
    "isolated_env": true
  },
  "environment": [{"name": "hatchling", "version": "1.27.0"}],
  "toolchain": {},
  "env": {"SOURCE_DATE_EPOCH": "1700000000"}
}
```

Decisions:

- **No timestamps or hostnames.** The record must not make an otherwise
  reproducible wheel irreproducible across machines that share a setup.
  (It does differ across Python patch versions, which is correct.)
- **Environment variables by allowlist.** Build environments hold tokens.
  Only variables known to change build output are recorded, plus any the
  project lists in `record-env`.
- **Distributions by name and version, not hash.** `importlib.metadata`
  can't recover the hash of the file a distribution was installed from.
  The rebuild's output comparison is what catches a substituted dependency.
- **Toolchain only for platform wheels.** A `none-any` wheel contains no
  compiled code, so the compilers on `PATH` are noise that would produce
  rebuild warnings.
- **Source detection order: git, sdist, CI.** A wheel built by pip from an
  sdist runs in an unpacked temporary directory with no `.git`. The sdist
  carries `wheelproof-source.json` for that case. CI variables are the last
  resort because they name the triggering commit, which isn't always the
  built one.
- **Credentials are stripped** from `https://user:token@host/...` remote
  URLs, which CI checkouts sometimes use.

The SBOM restates the environment as CycloneDX 1.6, with the build
environment under `formulation`. It exists so that SBOM tooling that knows
nothing about wheelproof can read the build environment from the PEP 770
location.

## Writing into the wheel

`RECORD` must list every file with its hash. wheelproof rewrites the zip:
every existing entry is copied with its original bytes, timestamp,
permissions and compression, the new files are appended with the
timestamp of `METADATA`, and `RECORD` is rewritten last with the new
entries. If the wrapped backend produces a byte-identical wheel twice,
wheelproof's output is byte-identical too (tested).

## Path remapping

Compiled code embeds the build directory. A rebuild always runs in a
different directory, so without help every C, C++ or Rust extension would
differ. The backend appends `-ffile-prefix-map=<dir>=.` (C/C++) and
`--remap-path-prefix=<dir>=.` (Rust) to the user's flags for the duration
of the build, and the rebuild applies the same transformation for its own
directory. The record stores the user's flags *before* remapping and a
`remap_paths` boolean, so the rebuild can reproduce the transformation
rather than the original directory.

This changes what the build produces compared with not using wheelproof.
That is deliberate: the alternative is that native rebuilds never match.
`remap-paths = false` turns it off; the test suite checks that the C
extension then differs after a rebuild, which shows the remapping is what
makes it match.

## Rebuild

1. Clone the recorded commit (`git fetch --depth 1 <url> <commit>`).
2. `uv venv --python <exact version>`, falling back to the newest of the
   same minor version with a warning.
3. `uv pip install --no-deps` every recorded distribution except
   wheelproof itself.
4. Reset the allowlisted variables to the recorded values (and drop
   `PYTHONPATH`, `PYTHONHOME`, `VIRTUAL_ENV`), apply remapping.
5. Call the wrapped backend's `build_wheel` directly with no isolation,
   so the environment is exactly the one installed in step 3.
6. Compare.

## Comparison

Two wheels are `equivalent` when they contain the same file names with the
same bytes, ignoring `RECORD` (which restates those hashes) and
wheelproof's own two files (which describe the build, not the package).
Zip order, timestamps and compression are ignored. Each wheel's `RECORD`
is checked against its contents independently, because a wheel whose
`RECORD` doesn't match is broken or tampered with regardless of what it's
compared to.

## Not done yet

- Recording system libraries and headers, or the container image digest
  for manylinux builds.
- Recording build dependency hashes (needs the frontend's cooperation).
- A normalisation layer for known-benign differences (for example
  `WHEEL`'s `Generator` line across backend versions). The rebuild pins
  the backend version, so this hasn't been needed for matching rebuilds.
- Reading other producers' records, if a standard emerges.
