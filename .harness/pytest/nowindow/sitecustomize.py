"""Fail before Windows process creation if a child could open a console."""

from __future__ import annotations

import os

# Every Python child of a test runs this file at startup, so only type checkers import `typing`.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any, NoReturn


def install() -> None:
    if os.name != "nt":
        return

    import _winapi
    import ctypes

    create_process = _winapi.CreateProcess
    if getattr(create_process, "_gdd_no_window_guard", False):
        return
    system = os.system
    has_console = ctypes.WinDLL("kernel32", use_last_error=True).GetConsoleCP

    def refuse(message: str) -> NoReturn:
        if log := os.environ.get("NOWINDOW_GUARD_LOG"):
            with open(log, "a", encoding="utf-8") as handle:
                print(f"pid={os.getpid()} gdd no-window guard: {message}", file=handle)
        raise OSError(f"gdd no-window guard: {message}")

    def create(
        application: str | None,
        command: str | None,
        process_attrs: object,
        thread_attrs: object,
        inherit: bool,
        flags: int,
        *args: Any,  # noqa: ANN401  environment, directory and startup info pass through
        **kwargs: Any,  # noqa: ANN401  passed through unchanged
    ) -> tuple[int, int, int, int]:
        if flags & 0x18 or (not flags & 0x08000000 and not has_console()):
            refuse(f"unsafe CreateProcess flags {flags:#x}: {command!r}")
        return create_process(application, command, process_attrs, thread_attrs, inherit, flags, *args, **kwargs)

    def guarded_system(command: str) -> int:
        if not has_console():
            refuse(f"os.system without an inherited console: {command!r}")
        return system(command)

    def guarded_startfile(path: object, *args: object, **kwargs: object) -> NoReturn:
        refuse(f"os.startfile: {path!r}")

    create._gdd_no_window_guard = True  # ty: ignore[missing-attribute]
    _winapi.CreateProcess = create  # ty: ignore[invalid-assignment]
    os.system = guarded_system  # ty: ignore[invalid-assignment]
    os.startfile = guarded_startfile  # ty: ignore[invalid-assignment]


install()
