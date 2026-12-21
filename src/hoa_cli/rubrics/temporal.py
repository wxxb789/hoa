"""Chronological windows of indivisible groups for offline hillclimb evaluation."""

import re
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from hoa_cli.io import write_jsonl

from .hillclimb_data import output_paths, read_records

_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)


def _indexed(name: str, rows: list[dict]) -> Iterator[tuple[str, str, datetime, dict]]:
    if not rows:
        raise ValueError(f"{name}: expected at least one record")
    ids = set()
    for row in rows:
        item_id, group, stamp = (
            row.get(key) for key in ("id", "group_id", "timestamp")
        )
        if not isinstance(item_id, str) or not item_id.strip() or item_id in ids:
            raise ValueError(f"{name}: expected unique, non-empty record ids")
        if not isinstance(group, str) or not group.strip() or group != group.strip():
            raise ValueError(
                f"{name}: expected a non-empty group_id without surrounding whitespace"
            )
        try:
            if not isinstance(stamp, str) or not _TIMESTAMP.fullmatch(stamp):
                raise ValueError
            instant = datetime.fromisoformat(stamp).astimezone(UTC)
        except (ValueError, OverflowError):
            raise ValueError(
                f"{name}: expected a valid ISO 8601 timestamp with an explicit UTC offset"
            ) from None
        ids.add(item_id)
        yield item_id, group, instant, row


def validate_windows(*windows: tuple[str, list[dict]]) -> None:
    """Reject non-disjoint or non-strictly ordered windows without disclosing records."""
    groups, ids = set(), set()
    prior_end = None
    for name, rows in windows:
        window_groups = set()
        end = None
        for item_id, group, instant, _ in _indexed(name, rows):
            if group in groups:
                raise ValueError(f"{name}: group leakage across temporal windows")
            if item_id in ids:
                raise ValueError(f"{name}: record id leakage across temporal windows")
            if prior_end is not None and instant <= prior_end:
                raise ValueError(
                    f"{name}: temporal leakage; window must start strictly after the previous window"
                )
            window_groups.add(group)
            ids.add(item_id)
            end = instant if end is None else max(end, instant)
        groups.update(window_groups)
        prior_end = end


def temporal_split(
    source: Path,
    train_out: Path,
    holdout_out: Path,
    *,
    holdout_ratio: float,
    dev_out: Path | None,
    dev_ratio: float | None,
    out_dir: Path | None,
) -> dict:
    """Use the legal cutoff nearest the target holdout size, then the dev size."""
    if (dev_out is None) != (dev_ratio is None):
        raise ValueError("--dev-out and --dev-ratio must be supplied together")
    if not 0 < holdout_ratio < 1:
        raise ValueError("--holdout-ratio must be between 0 and 1, exclusive")
    if dev_ratio is not None and not 0 < dev_ratio < 1 - holdout_ratio:
        raise ValueError(
            "--dev-ratio must be positive and leave room for train and holdout"
        )
    paths = output_paths(
        out_dir,
        (source,),
        train_out,
        *(() if dev_out is None else (dev_out,)),
        holdout_out,
    )
    destinations = set(paths)
    for path in paths:
        if path.is_dir():
            raise ValueError(f"{path}: output is a directory")
        for parent in path.parents:
            if parent in destinations:
                raise ValueError(f"{parent}: output would be a directory for {path}")
    rows = read_records(source, labeled=True, strict=True)
    timed_rows = sorted(_indexed("dataset", rows), key=lambda item: (item[2], item[0]))
    last_in_group = {group: index for index, (_, group, _, _) in enumerate(timed_rows)}
    cuts = []
    last = -1
    for index, ((_, group, instant, _), (_, _, next_instant, _)) in enumerate(
        pairwise(timed_rows)
    ):
        last = max(last, last_in_group[group])
        if last == index and instant < next_instant:
            cuts.append(index + 1)

    holdout_cuts = cuts[1:] if dev_ratio is not None else cuts
    if not holdout_cuts:
        raise ValueError(
            "no strict temporal-group cutoffs; groups or timestamps overlap the required windows"
        )
    total = len(timed_rows)
    holdout_start = min(
        holdout_cuts, key=lambda cut: (abs(total - cut - holdout_ratio * total), cut)
    )
    bounds = [0]
    names = ["train"]
    if dev_ratio is not None:
        bounds.append(
            min(
                (cut for cut in cuts if cut < holdout_start),
                key=lambda cut: (abs(holdout_start - cut - dev_ratio * total), cut),
            )
        )
        names.append("dev")
    bounds.extend((holdout_start, total))
    names.append("holdout")
    counts = {}
    # Serialize every partition before replacing any existing output.
    with ExitStack() as cleanup:
        staged = []
        for name, path, (start, end) in zip(
            names, paths, pairwise(bounds), strict=True
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = (
                Path(cleanup.enter_context(TemporaryDirectory(dir=path.parent)))
                / path.name
            )
            write_jsonl(temp, (timed_rows[index][3] for index in range(start, end)))
            staged.append(temp)
            counts[f"{name}_count"] = end - start
        for temp, path in zip(staged, paths, strict=True):
            temp.replace(path)
    return counts
