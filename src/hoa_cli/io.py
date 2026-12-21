from collections.abc import Iterable, Iterator
import json
import os
from pathlib import Path
import tempfile
import time


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


STRICT_JSON = json.JSONDecoder(
    object_pairs_hook=_unique_object, parse_constant=_reject_constant
)


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def iter_jsonl(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{number}: invalid JSON") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: expected a JSON object")
            yield row


def read_jsonl(path: Path) -> list[dict]:
    return list(iter_jsonl(path))


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    retries: int = 5,
    retry_delay: float = 0.02,
) -> None:
    """Atomically write bytes to ``path`` via sibling temp file + bounded PermissionError retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp_path = Path(tmp_name)
    replaced = False
    fd_closed = False
    attempts = max(1, retries)
    try:
        try:
            with os.fdopen(fd, "wb") as handle:
                fd_closed = True
                handle.write(data)
                handle.flush()
        finally:
            if not fd_closed:
                os.close(fd)
        for attempt in range(attempts):
            try:
                os.replace(tmp_path, path)
                replaced = True
                break
            except PermissionError:
                if attempt + 1 >= attempts:
                    raise
                time.sleep(retry_delay * (attempt + 1))
    finally:
        if not replaced:
            tmp_path.unlink(missing_ok=True)


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    retries: int = 5,
    retry_delay: float = 0.02,
) -> None:
    """Atomically write UTF-8 text (LF-preserving) via ``atomic_write_bytes``."""
    atomic_write_bytes(
        path,
        text.encode(encoding),
        retries=retries,
        retry_delay=retry_delay,
    )


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as dest:
        for row in rows:
            dest.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
