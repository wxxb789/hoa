"""Read the explicit store in its original format, without writing to it."""

import os
from pathlib import Path
import stat

from ..io import read_strict_json
from ..personal.learn import JOURNAL_NAME, LearnStore, Preference


def _json_store(source: Path) -> dict:
    try:
        store = read_strict_json(source)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(
            f"prefs_store {source}: cannot read UTF-8 JSON ({exc})"
        ) from exc
    if not isinstance(store, dict) or not (store.keys() & {"preferences", "incidents"}):
        raise ValueError(
            f"prefs_store {source}: expected an object with preferences or incidents arrays"
        )
    if "learn" in store:
        raise ValueError(f"prefs_store {source}: cannot mix Learn and legacy records")
    return store


def read_store(source: Path) -> dict | list[Preference]:
    """Return the legacy object or the active projection of a Learn journal."""
    try:
        mode = os.lstat(source).st_mode
        if stat.S_ISLNK(mode):
            raise ValueError(f"prefs_store {source}: store must not be a symlink")
        if stat.S_ISDIR(mode):
            return LearnStore(source).active_preferences()
        if not stat.S_ISREG(mode):
            raise ValueError(
                f"prefs_store {source}: expected a regular file or directory"
            )
        if source.name.casefold() != JOURNAL_NAME.casefold():
            return _json_store(source)
        # A direct journal path still designates its parent as the Learn store root.
        if not stat.S_ISDIR(os.lstat(source.parent).st_mode):
            raise ValueError(
                f"prefs_store {source.parent}: Learn store must be a directory, not a symlink or special file"
            )
        store = LearnStore(source.parent)
        if source.name != JOURNAL_NAME and not os.path.samefile(source, store.journal):
            raise ValueError(
                f"prefs_store {source}: alternate journal spelling must refer to {store.journal}"
            )
        return store.active_preferences()
    except OSError as exc:
        raise ValueError(f"prefs_store {source}: cannot read store ({exc})") from exc
