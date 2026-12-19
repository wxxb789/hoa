# Stack Overlay: Python

- Register `sys.modules[spec.name] = mod` before `exec_module` on dynamic imports (`from __future__ import annotations` + `@dataclass` fails on CI Python 3.13 otherwise); test under the CI-pinned Python version.
- Run path/symlink/containment guards **before** `.resolve()`.
- Write repo files with `write_bytes` or `newline="\n"` on Windows (`write_text` writes CRLF).
- Omit shebangs on non-executable Python scripts (avoids Linux CI `ruff EXE001`).
- Classify errors via typed exceptions or AST checks, never brittle stderr substrings.
- Keep `uv.lock` pinned to public PyPI (`https://pypi.org/simple`) with zero private/non-public registry URLs.
