# Demo

`docs/demo.gif` is a real run of `demo.sh` in an empty directory, rendered with `termgif.py` (needs Pillow).
It downloads wheelproof's own 0.1.0 wheel from PyPI, rebuilds it from the commit recorded inside it, and then
rebuilds a copy with one line added after the build.

```sh
mkdir /tmp/run && python path/to/termgif.py path/to/demo.sh demo.gif --cwd /tmp/run --cols 104 --rows 31
```
