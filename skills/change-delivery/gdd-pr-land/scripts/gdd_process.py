"""Process creation for detached POSIX runners and no-window Windows children."""

import errno
import os
import re
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
NEW_GROUP = 0x00000200  # CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
IS_WINDOWS = os.name == "nt"
# What cmd.exe interprets inside a `.cmd`/`.bat` shim's command line.
CMD_UNSAFE = re.compile(r'[\r\n"&|<>^()%!]')
if IS_WINDOWS:
    import msvcrt
else:
    import fcntl

StrPath = str | os.PathLike[str]
Argv = str | bytes | Sequence[StrPath]


class LockHandle(Protocol):
    """An open file that can be locked."""

    def seek(self, offset: int, /) -> int: ...

    def fileno(self) -> int: ...


def try_file_lock(handle: LockHandle) -> bool:
    """Lock a persistent file until its handle closes; return False on contention."""
    try:
        if IS_WINDOWS:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if isinstance(exc, BlockingIOError) or (IS_WINDOWS and exc.errno == errno.EACCES):
            return False
        raise
    return True


def _options(options: dict[str, Any]) -> dict[str, Any]:
    if IS_WINDOWS:
        flags = options.get("creationflags", 0)
        if flags & 0x18:
            raise ValueError(f"console-creating Windows process flags: {flags:#x}")
        options["creationflags"] = flags | NO_WINDOW
        if hasattr(subprocess, "STARTUPINFO"):
            startup = options.get("startupinfo") or subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            options["startupinfo"] = startup
    if options.get("text") or options.get("universal_newlines"):
        options.setdefault("encoding", "utf-8")
        options.setdefault("errors", "replace")
    return options


def _command(argv: Argv) -> Argv:
    if (IS_WINDOWS and not isinstance(argv, (str, bytes)) and argv[1:2] == ["/c"]
            and len(argv) >= 3 and os.path.splitext(argv[2])[1].lower() in (".cmd", ".bat")):
        # /s strips the outer quotes, leaving the quoted shim path and arguments intact.
        return subprocess.list2cmdline([argv[0], "/d", "/s", "/c"]) + ' "' + subprocess.list2cmdline(argv[2:]) + '"'
    return argv


def command_prefix(path: str, interpreter: str = sys.executable) -> list[str]:
    """argv that runs `path`: a `.py` through `interpreter`, a Windows `.cmd`/`.bat` shim through %COMSPEC%."""
    path, ext = os.path.abspath(path), os.path.splitext(path)[1].lower()
    if ext == ".py":
        return [interpreter, path]
    if IS_WINDOWS and ext in (".cmd", ".bat"):
        return [os.environ.get("COMSPEC") or "cmd.exe", "/c", path]
    return [path]


def shim_hazard(binary: str, argv: Sequence[str]) -> str:
    """Why argv cannot pass through cmd.exe to a Windows `.cmd`/`.bat` shim, or ""."""
    if not IS_WINDOWS or os.path.splitext(binary)[1].lower() not in (".cmd", ".bat"):
        return ""
    for number, arg in enumerate(argv, 1):
        if found := "".join(sorted(set(CMD_UNSAFE.findall(arg)))):
            return f"{binary} is a .cmd shim and argument {number} contains {found!r}"
    return ""


def caller_env(env: Mapping[str, str]) -> dict[str, str]:
    """`env` without the venv `uv run --script` activated for this process.

    Commands run for a repo need the caller's python, not a stdlib-only interpreter shadowing it.
    """
    env = dict(env)
    venv = env.get("VIRTUAL_ENV")
    if ("UV_RUN_RECURSION_DEPTH" in env and venv and os.path.isdir(venv)
            and os.path.samefile(venv, sys.prefix)):
        bindir = os.path.normcase(os.path.join(venv, "Scripts" if IS_WINDOWS else "bin"))
        env["PATH"] = os.pathsep.join(entry for entry in env.get("PATH", "").split(os.pathsep)
                                      if os.path.normcase(entry.rstrip("\\/")) != bindir)
        for key in ("VIRTUAL_ENV", "VIRTUAL_ENV_PROMPT", "UV_RUN_RECURSION_DEPTH"):
            env.pop(key, None)
    return env


def run(
    argv: Argv,
    **options: Any,  # noqa: ANN401  forwarded verbatim to subprocess.run
) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(_command(argv), **_options(options))


def popen(
    argv: Argv,
    **options: Any,  # noqa: ANN401  forwarded verbatim to subprocess.Popen
) -> subprocess.Popen[Any]:
    return subprocess.Popen(_command(argv), **_options(options))


def daemonize(argv: list[str], cwd: StrPath, env: Mapping[str, str], log_path: Path) -> int:
    """Return the POSIX grandchild PID (or a pre-exec error) over a close-on-exec pipe."""
    with log_path.open("ab", buffering=0) as log, open(os.devnull, "rb") as null:
        read_fd, write_fd = os.pipe()
        try:
            first = os.fork()
        except OSError:
            os.close(read_fd)
            os.close(write_fd)
            raise
        if first == 0:
            os.close(read_fd)
            try:
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                os.setsid()
                if os.fork():
                    os._exit(0)
                os.chdir(cwd)
                for target, source in enumerate((null, log, log)):
                    os.dup2(source.fileno(), target)
                os.write(write_fd, f"{os.getpid()}\n".encode("ascii"))
                os.execve(argv[0], argv, env)
            except BaseException as exc:
                os.write(write_fd, str(exc).encode("utf-8", "replace")[:2048])
            finally:
                os._exit(1)
        os.close(write_fd)
        with os.fdopen(read_fd, "rb") as pipe:
            payload = pipe.read()
        _, status = os.waitpid(first, 0)
        pid, sep, error = payload.partition(b"\n")
        if status or not sep or not pid.isdigit() or error:
            raise OSError(f"setsid: {error.decode('utf-8') or payload.decode('utf-8') or 'fork failed'}")
        return int(pid)
