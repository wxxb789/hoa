"""Shared subprocess plumbing for HOA harness checks (stdlib only).

Every check spawns children through this module:
- native executables only (refuses Windows `.cmd`/`.bat` shims without a shell);
- temp-file stdout/stderr capture (immune to Windows grandchild pipe-inheritance hangs);
- 0.25s poll loop (keeps Windows Ctrl-C responsive);
- hard process-tree kill on timeout or interrupt (`taskkill /T /F` / `killpg`);
- `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` on Windows (no console flashes).
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CMD_TIMEOUT_SECS = 300.0
WAIT_POLL_INTERVAL_SECS = 0.25
MAX_LINES_PER_CHECK = 25
MAX_CAPTURE_BYTES = 4_000_000
TAIL_KEEP_BYTES = 1_000_000
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


@dataclass(frozen=True)
class CmdOutcome:
    returncode: int | None
    stdout: str
    stderr: str
    setup_error: bool = False
    timed_out: bool = False
    timeout_detail: str = ""


def creation_flags() -> int:
    if sys.platform != "win32":
        return 0
    return subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def resolve_executable(name: str) -> str | None:
    if os.path.isabs(name) and os.path.isfile(name):
        # Preserve symlink paths (e.g. POSIX uv venv python symlinks) so child
        # interpreters stay inside the active virtual environment.
        return name
    return shutil.which(name)


def normalize_lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line for line in normalized.split("\n") if line.strip()]


def terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        taskkill = shutil.which("taskkill")
        if taskkill is not None:
            try:
                _ = subprocess.run(
                    [taskkill, "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        _ = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _read_temp_output(path: Path) -> str:
    size = path.stat().st_size
    if size <= MAX_CAPTURE_BYTES:
        return path.read_text(encoding="utf-8", errors="replace")
    head_len = MAX_CAPTURE_BYTES - TAIL_KEEP_BYTES
    with path.open("rb") as handle:
        head = handle.read(head_len).decode("utf-8", errors="replace")
        handle.seek(size - TAIL_KEEP_BYTES)
        tail = handle.read(TAIL_KEEP_BYTES).decode("utf-8", errors="replace")
    omitted = size - head_len - TAIL_KEEP_BYTES
    return f"{head}\n... ({omitted} bytes omitted from capture) ...\n{tail}"


def _wait_for_process(
    proc: subprocess.Popen[bytes],
    cmd: Sequence[str],
    timeout: float,
) -> int:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            rc = proc.poll()
            if rc is not None:
                return rc
            raise subprocess.TimeoutExpired(cmd, timeout)
        # Poll in bounded slices so Windows CPython wakes promptly for Ctrl-C.
        try:
            return proc.wait(timeout=min(WAIT_POLL_INTERVAL_SECS, remaining))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout) from None


def run_cmd(
    argv: Sequence[str],
    cwd: Path,
    *,
    timeout: float = DEFAULT_CMD_TIMEOUT_SECS,
    structured_stdout: bool = False,
) -> CmdOutcome:
    """Capture diagnostics, or complete stdout with reversible protocol decoding."""
    executable = resolve_executable(argv[0])
    if executable is None:
        return CmdOutcome(None, "", f"executable not found on PATH: {argv[0]}")

    # Spawn native executables directly without a shell; refuse Windows .cmd/.bat shims.
    if sys.platform == "win32" and Path(executable).suffix.lower() in (".cmd", ".bat"):
        return CmdOutcome(
            None,
            "",
            f"refusing Windows batch shim without shell: {executable}",
            setup_error=True,
        )

    cmd = [executable, *argv[1:]]
    real_cwd = os.path.realpath(cwd)
    with tempfile.TemporaryDirectory(
        prefix="hoa-check-", ignore_cleanup_errors=True
    ) as tmpdir:
        out_path = Path(tmpdir) / "stdout.txt"
        err_path = Path(tmpdir) / "stderr.txt"
        timed_out = False
        timeout_msg = ""
        rc: int | None = None
        try:
            with out_path.open("wb") as out_f, err_path.open("wb") as err_f:
                if sys.platform == "win32":
                    proc = subprocess.Popen(
                        cmd,
                        cwd=real_cwd,
                        stdin=subprocess.DEVNULL,
                        stdout=out_f,
                        stderr=err_f,
                        creationflags=creation_flags(),
                    )
                else:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=real_cwd,
                        stdin=subprocess.DEVNULL,
                        stdout=out_f,
                        stderr=err_f,
                        start_new_session=True,
                    )
                try:
                    rc = _wait_for_process(proc, cmd, timeout)
                except subprocess.TimeoutExpired:
                    terminate_process_tree(proc)
                    timed_out = True
                    timeout_msg = f"command timed out after {timeout:g}s: {argv[0]}"
                    rc = -1
                except KeyboardInterrupt:
                    terminate_process_tree(proc)
                    raise
        except OSError as exc:
            return CmdOutcome(
                None, "", f"failed to launch {argv[0]}: {exc}", setup_error=True
            )
        try:
            if structured_stdout and rc == 0:
                with out_path.open("rb") as capture:
                    payload = capture.read(MAX_CAPTURE_BYTES + 1)
                if len(payload) > MAX_CAPTURE_BYTES:
                    raise OSError(
                        f"structured stdout exceeds {MAX_CAPTURE_BYTES} bytes"
                    )
                stdout = payload.decode("utf-8", errors="surrogateescape")
            else:
                stdout = _read_temp_output(out_path)
            stderr = _read_temp_output(err_path)
        except OSError as exc:
            detail = f"failed to read captured output for {argv[0]}: {exc}"
            if timed_out:
                detail = f"{timeout_msg}\n{detail}"
            return CmdOutcome(
                None,
                "",
                detail,
                setup_error=True,
                timed_out=timed_out,
                timeout_detail=timeout_msg,
            )
        if timed_out:
            combined_err = f"{timeout_msg}\n{stderr}".strip()
            return CmdOutcome(
                -1,
                stdout,
                combined_err,
                timed_out=True,
                timeout_detail=timeout_msg,
            )
        return CmdOutcome(rc, stdout, stderr)


def failure_lines(
    outcome: CmdOutcome, *, tail: bool = False, limit: int = MAX_LINES_PER_CHECK
) -> tuple[str, ...]:
    lines = normalize_lines(f"{outcome.stdout}\n{outcome.stderr}")
    if outcome.timed_out:
        rest = [line for line in lines if line != outcome.timeout_detail]
        budget = limit - 1
        trimmed = rest[-budget:] if tail else rest[:budget]
        return (outcome.timeout_detail, *trimmed)
    return tuple(lines[-limit:] if tail else lines[:limit])
