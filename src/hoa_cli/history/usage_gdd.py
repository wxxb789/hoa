"""Read-only usage extractors for GDD ledgers and persisted runs."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from .usage_common import (
    _as_str,
    _empty_tokens,
    _first,
    _nonneg_int,
    _nonneg_number,
    _normalize_tokens,
    _record,
    _source_stats,
)

GDD_COLUMNS = (
    "ts",
    "repo",
    "goal",
    "stage",
    "base_sha",
    "head_sha",
    "pr",
    "gates",
    "rounds_simplify",
    "rounds_review",
    "findings",
    "next_action",
    "note",
)
AGENT_GDD_STAGES = frozenset(
    {"implement", "verify", "simplify", "apply", "review", "fix"}
)
# The persisted terminal states accepted by gdd_plan.py, not live process probes.
TERMINAL_GDD_RUN_STATES = ("done", "failed", "killed", "stale")


def _has_gdd_run(note: str) -> bool:
    return any(token.startswith("run=") for token in note.split())


def read_gdd_ledger(path: Path) -> tuple[list[dict], dict]:
    stats = _source_stats("gdd-ledger", path.name)
    rows: list[dict] = []
    try:
        with path.open("rb") as handle:
            stats["files"] = 1
            for index, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    cells = line.decode("utf-8").rstrip("\n\r").split("\t")
                except UnicodeDecodeError:
                    stats["errors"].append(f"{path.name}:{index}: invalid UTF-8")
                    stats["skipped_lines"] += 1
                    continue
                if index == 1 and tuple(cells) == GDD_COLUMNS:
                    continue
                if len(cells) != len(GDD_COLUMNS):
                    stats["errors"].append(
                        f"{path.name}:{index}: expected {len(GDD_COLUMNS)} columns, got {len(cells)}"
                    )
                    stats["skipped_lines"] += 1
                    continue
                row = dict(zip(GDD_COLUMNS, cells, strict=True))
                if row["stage"].strip() not in AGENT_GDD_STAGES and _has_gdd_run(
                    row["note"]
                ):
                    stats["errors"].append(
                        f"{path.name}:{index}: invalid dispatch stage {row['stage']!r}"
                    )
                    stats["skipped_lines"] += 1
                    continue
                rows.append(row)
    except FileNotFoundError:
        stats["status"] = "not-found"
    except OSError as exc:
        stats["errors"].append(f"{path.name}: unreadable TSV ({exc.strerror})")
    return rows, stats


def _gdd_run_tokens(usage: object, agent: str | None) -> tuple[dict, bool]:
    if not isinstance(usage, dict):
        return _empty_tokens(), False
    # OMP/Pi/Omo share agent_run.fold_message_events; Claude's result also
    # reports uncached input. Codex's turn.completed input already includes cache.
    # OpenCode adds its separately reported reasoning to the observed total.
    additive = agent in ("omp", "pi", "omo", "claude", "opencode")
    tokens, complete = _normalize_tokens(usage, input_includes_cache=not additive)
    recorded = _nonneg_int(usage.get("total_tokens"))
    if not any(tokens.values()) and not recorded:
        # A GDD accumulator starts at all zeroes even when no usage was observed.
        return _empty_tokens(), False
    if (
        not additive
        and agent != "codex"
        and (tokens["cache_read_tokens"] or tokens["cache_write_tokens"])
    ):
        tokens["input_tokens"] = tokens["total_tokens"] = None
        return tokens, False
    if recorded == 0:
        tokens["total_tokens"] = None
        return tokens, False
    if complete and recorded is not None and recorded != tokens["total_tokens"]:
        difference = recorded - tokens["total_tokens"]
        if (
            additive
            and agent != "opencode"
            and difference > 0
            and tokens["cache_write_tokens"] is None
        ):
            # The bundled launcher keeps the cache writes in the total, but
            # its additive adapters do not persist a separate write counter.
            tokens["input_tokens"] += difference
            tokens["cache_write_tokens"] = difference
        else:
            # Keep the recorded total, not a contradictory or invented breakdown.
            tokens = _empty_tokens()
        tokens["total_tokens"] = recorded
    elif recorded and not any(value is not None for value in tokens.values()):
        tokens["total_tokens"] = recorded
    return tokens, tokens["total_tokens"] is not None


def read_gdd_run_states(
    root: Path, files: Iterable[tuple[Path, Path]], *, label: str = "gdd-runs"
) -> tuple[list[dict], dict]:
    stats = _source_stats("gdd-runs", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path, realpath in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            stats["errors"].append(f"{rel}: {exc}")
            continue
        if not isinstance(state, dict):
            stats["errors"].append(f"{rel}: expected object")
            continue
        name = path.parent.name
        runner_session_id = _as_str(state.get("session_id"))
        agent = _as_str(state.get("agent"))
        agent = agent.casefold() if agent else None
        terminal = state.get("state") in TERMINAL_GDD_RUN_STATES
        tokens, has_usage = (
            _gdd_run_tokens(state.get("usage"), agent)
            if terminal
            else (_empty_tokens(), False)
        )
        duration = _nonneg_number(state.get("duration_s")) if terminal else None
        latency = duration * 1000.0 if duration is not None else None
        started = _as_str(state.get("started"))
        run_dir = state.get("run_dir")
        model = _as_str(_first(state.get("observed_model"), state.get("model")))
        provider = _as_str(
            _first(state.get("observed_provider"), state.get("provider"))
        )
        record = _record(
            record_id=f"gdd-run:{label}:{rel}",
            source="gdd-run",
            source_file=rel,
            session_id=runner_session_id or name,
            task_id=None,
            parent_session=None,
            role=None,
            stage=None,
            attempt=None,
            is_subagent=False,
            provider=provider,
            model=model,
            tokens=tokens,
            latency_ms=latency,
            timestamp=started or _as_str(state.get("ended")),
            snapshot_mode="cumulative_deduped",
            has_usage=has_usage,
            data_origin=_as_str(state.get("data_origin")),
        )
        record.update(
            run_name=name,
            runner_session_id=runner_session_id,
            agent=agent,
            run_dir=run_dir
            if isinstance(run_dir, str) and run_dir
            else str(realpath.parent),
            started=started,
            resumed_from=_as_str(state.get("resumed_from")),
            terminal=terminal,
        )
        records.append(record)
        sessions[rel] = has_usage
        stats["turns_total"] += 1
        if has_usage:
            stats["turns_with_usage"] += 1
        stats["snapshot_modes"]["cumulative_deduped"] += 1
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def gdd_roles_for_rows(rows: list[dict]) -> list[dict]:
    """Assign one primary role and stage attempt index per ledger row (ordered as recorded)."""
    counts: dict[str, int] = defaultdict(int)
    seen_stage: set[str] = set()
    enriched: list[dict] = []
    for row in rows:
        stage = str(row.get("stage") or "").strip()
        note = str(row.get("note") or "").lstrip()
        if (
            stage not in AGENT_GDD_STAGES
            or note.startswith("exit=")
            or (stage == "verify" and not _has_gdd_run(note))
        ):
            continue
        counts[stage] += 1
        attempt = counts[stage]
        if stage == "review":
            role = "review" if attempt == 1 else "retries"
        elif stage in ("simplify", "apply", "fix"):
            role = "rework"
        elif stage in seen_stage:
            role = "retries"
        else:
            role = "stages"
        seen_stage.add(stage)
        enriched.append({**row, "_role": role, "_attempt": attempt})
    return enriched
