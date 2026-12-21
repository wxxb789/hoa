"""Canonical Mirror records and token arithmetic helpers."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

TOKEN_BUCKETS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
)
ALL_TOKEN_FIELDS = (*TOKEN_BUCKETS, "total_tokens")
ROLES = ("parent", "worker", "stages", "retries", "review", "rework")
SNAPSHOT_MODES = ("delta", "cumulative_deduped")
COST_PROVENANCE = ("priced", "estimated", "unknown")

TOKEN_SCHEMA = {
    "input_tokens": "total input tokens including cache_read_tokens and cache_write_tokens subsets",
    "output_tokens": "total output tokens including reasoning_tokens subset",
    "total_tokens": "input_tokens + output_tokens; subsets are reported alongside and never added again",
    "snapshot_modes": list(SNAPSHOT_MODES),
}


def empty_tokens() -> dict:
    return {key: None for key in ALL_TOKEN_FIELDS}


def _sum_optional(values: list[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def sum_tokens(records: list["UsageRecord"]) -> dict:
    return {
        key: _sum_optional([getattr(record, key) for record in records])
        for key in ALL_TOKEN_FIELDS
    }


def sum_token_dicts(dicts: list[dict]) -> dict:
    return {key: _sum_optional([d.get(key) for d in dicts]) for key in ALL_TOKEN_FIELDS}


@dataclass(frozen=True, slots=True)
class UsageRecord:
    record_id: str
    source: str
    source_file: str
    session_id: str
    task_id: str | None
    parent_session: str | None
    role: str | None
    stage: str | None
    attempt: int | None
    is_subagent: bool
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    reasoning_tokens: int | None
    total_tokens: int | None
    latency_ms: float | None
    timestamp: str | None
    snapshot_mode: str
    has_usage: bool
    data_origin: str | None
    cost_usd: float | None = None
    cost_provenance: str = "unknown"
    cost_details: dict = field(default_factory=dict)
    resolved_task_id: str | None = None
    resolved_role: str | None = None

    def to_public_dict(self) -> dict:
        data = {
            "record_id": self.record_id,
            "source": self.source,
            "session_id": self.session_id,
            "task_id": self.resolved_task_id or self.task_id,
            "role": self.resolved_role or self.role,
            "stage": self.stage,
            "attempt": self.attempt,
            "provider": self.provider,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "timestamp": self.timestamp,
            "snapshot_mode": self.snapshot_mode,
            "has_usage": self.has_usage,
            "cost_usd": self.cost_usd,
            "cost_provenance": self.cost_provenance,
            **{key: getattr(self, key) for key in ALL_TOKEN_FIELDS},
        }
        return data

    def with_cost(
        self, cost_usd: float | None, provenance: str, details: dict
    ) -> "UsageRecord":
        return replace(
            self, cost_usd=cost_usd, cost_provenance=provenance, cost_details=details
        )

    def with_resolution(self, task_id: str, role: str) -> "UsageRecord":
        return replace(self, resolved_task_id=task_id, resolved_role=role)


def record_from_mapping(data: dict) -> UsageRecord:
    def int_or_none(value: object) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def num_or_none(value: object) -> float | None:
        return (
            float(value)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else None
        )

    return UsageRecord(
        record_id=str(data["record_id"]),
        source=str(data["source"]),
        source_file=str(data.get("source_file") or ""),
        session_id=str(data["session_id"]),
        task_id=data.get("task_id") if isinstance(data.get("task_id"), str) else None,
        parent_session=data.get("parent_session")
        if isinstance(data.get("parent_session"), str)
        else None,
        role=data.get("role") if isinstance(data.get("role"), str) else None,
        stage=data.get("stage") if isinstance(data.get("stage"), str) else None,
        attempt=int_or_none(data.get("attempt")),
        is_subagent=bool(data.get("is_subagent")),
        provider=data.get("provider")
        if isinstance(data.get("provider"), str)
        else None,
        model=data.get("model") if isinstance(data.get("model"), str) else None,
        input_tokens=int_or_none(data.get("input_tokens")),
        output_tokens=int_or_none(data.get("output_tokens")),
        cache_read_tokens=int_or_none(data.get("cache_read_tokens")),
        cache_write_tokens=int_or_none(data.get("cache_write_tokens")),
        reasoning_tokens=int_or_none(data.get("reasoning_tokens")),
        total_tokens=int_or_none(data.get("total_tokens")),
        latency_ms=num_or_none(data.get("latency_ms")),
        timestamp=data.get("timestamp")
        if isinstance(data.get("timestamp"), str)
        else None,
        snapshot_mode=str(data.get("snapshot_mode") or "delta"),
        has_usage=bool(data.get("has_usage")),
        data_origin=data.get("data_origin")
        if isinstance(data.get("data_origin"), str)
        else None,
    )
