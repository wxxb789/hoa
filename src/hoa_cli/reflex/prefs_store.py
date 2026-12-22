"""Read the explicit store in its original format, without writing to it."""

from pathlib import Path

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
    return store


def read_store(source: Path) -> dict | list[Preference]:
    """Return the legacy object or the active projection of a Learn journal."""
    try:
        if source.is_dir():
            return LearnStore(source).active_preferences()
        if source.name != JOURNAL_NAME:
            return _json_store(source)
        try:
            return LearnStore(source.parent).active_preferences()
        except ValueError as journal_error:
            # Legacy stores did not have a filename restriction.
            try:
                store = _json_store(source)
            except ValueError:
                raise journal_error from None
            if "learn" in store:
                raise
            return store
    except OSError as exc:
        raise ValueError(f"prefs_store {source}: cannot read store ({exc})") from exc
