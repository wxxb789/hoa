"""Pinned local rate table loading, pricing, and cost provenance aggregation."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..config import ConfigError, config_path, read_skills_config
from .models import UsageRecord

RATE_KEYS = ("input", "output", "cache_read", "cache_write", "reasoning")
DEFAULT_RATES_PATH = Path(__file__).resolve().parents[1] / "data" / "mirror_rates.json"
RATES_ENV = "HOA_MIRROR_RATES_FILE"


@dataclass(frozen=True, slots=True)
class RateEntry:
    input: float
    output: float
    cache_read: float | None = None
    cache_write: float | None = None
    reasoning: float | None = None

    def rate(self, key: str) -> float | None:
        return getattr(self, key)


@dataclass(frozen=True, slots=True)
class RateTable:
    source: str
    effective_date: str
    currency: str
    unit: str
    models: dict[str, RateEntry]
    estimated_models: dict[str, RateEntry]
    path: str


def _rate_value(value: object, *, path: Path, model: str, key: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or value < 0
    ):
        raise ValueError(
            f"{path}: models[{model!r}].{key} must be a finite non-negative number"
        )
    return float(value)


def _parse_entry(raw: object, *, path: Path, model: str) -> RateEntry:
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: rate entry for {model!r} must be an object")
    unknown = sorted(set(raw) - set(RATE_KEYS))
    if unknown:
        raise ValueError(
            f"{path}: rate entry for {model!r} has unsupported key(s): {', '.join(unknown)}"
        )
    if "input" not in raw or "output" not in raw:
        raise ValueError(
            f"{path}: rate entry for {model!r} requires input and output rates"
        )
    return RateEntry(
        input=_rate_value(raw["input"], path=path, model=model, key="input"),
        output=_rate_value(raw["output"], path=path, model=model, key="output"),
        cache_read=_rate_value(
            raw["cache_read"], path=path, model=model, key="cache_read"
        )
        if "cache_read" in raw
        else None,
        cache_write=_rate_value(
            raw["cache_write"], path=path, model=model, key="cache_write"
        )
        if "cache_write" in raw
        else None,
        reasoning=_rate_value(raw["reasoning"], path=path, model=model, key="reasoning")
        if "reasoning" in raw
        else None,
    )


def load_rate_table(path: Path) -> RateTable:
    resolved = path.expanduser()
    if not resolved.is_file():
        raise ValueError(f"rate table not found: {resolved}")
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{resolved}: cannot read rate table: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{resolved}: rate table must be a JSON object")
    header_errors: list[str] = []
    version = raw.get("schema_version")
    if version != "hoa.mirror.rates.v1":
        header_errors.append(
            f"schema_version must be 'hoa.mirror.rates.v1', got {version!r}"
        )
    source = raw.get("source")
    if not isinstance(source, str) or not source.strip():
        header_errors.append(f"source must be a non-empty string, got {source!r}")
    effective_date = raw.get("effective_date")
    if not isinstance(effective_date, str) or not effective_date.strip():
        header_errors.append(
            f"effective_date must be a non-empty ISO date string (YYYY-MM-DD), got {effective_date!r}"
        )
    else:
        try:
            date.fromisoformat(effective_date)
        except ValueError:
            header_errors.append(
                f"effective_date must be a valid ISO date (YYYY-MM-DD), got {effective_date!r}"
            )
    unit = raw.get("unit", "per_million_tokens")
    if unit != "per_million_tokens":
        header_errors.append(f"unit must be 'per_million_tokens', got {unit!r}")
    currency = raw.get("currency", "USD")
    if not isinstance(currency, str) or not currency.strip():
        header_errors.append(f"currency must be a non-empty string, got {currency!r}")
    if header_errors:
        raise ValueError(
            f"{resolved}: invalid rate table header: " + "; ".join(header_errors)
        )

    def parse_model_map(field: str) -> dict[str, RateEntry]:
        raw_map = raw.get(field, {})
        if not isinstance(raw_map, dict):
            raise ValueError(
                f"{resolved}: {field} must be an object mapping model names to rates"
            )
        entries: dict[str, RateEntry] = {}
        for model, entry in raw_map.items():
            if not isinstance(model, str) or not model.strip():
                raise ValueError(
                    f"{resolved}: {field} keys must be non-empty model strings"
                )
            entries[model.strip()] = _parse_entry(
                entry, path=resolved, model=model.strip()
            )
        return entries

    return RateTable(
        source=source.strip(),
        effective_date=effective_date.strip(),
        currency=currency.strip(),
        unit=unit,
        models=parse_model_map("models"),
        estimated_models=parse_model_map("estimated_models"),
        path=str(resolved),
    )


def resolve_rates_path(
    flag: str | Path | None = None, *, env: dict | None = None
) -> Path:
    if flag:
        return Path(flag)
    environ = os.environ if env is None else env
    env_value = (environ.get(RATES_ENV) or "").strip()
    if env_value:
        return Path(env_value).expanduser()
    try:
        cfg = config_path("mirror")
        if cfg.is_file():
            section = read_skills_config(cfg).get("mirror", {})
            value = (
                section.get("rates_file") or section.get("HOA_MIRROR_RATES_FILE") or ""
            ).strip()
            if value:
                return Path(value).expanduser()
    except ConfigError:
        raise
    return DEFAULT_RATES_PATH


def _lookup_exact(
    table: RateTable, provider: str | None, model: str
) -> tuple[RateEntry | None, str | None, str | None]:
    keys: list[str] = []
    if provider:
        keys.append(f"{provider}/{model}")
    keys.append(model)
    for key in keys:
        if key in table.models:
            return table.models[key], "priced", key
    for key in keys:
        if key in table.estimated_models:
            return table.estimated_models[key], "estimated", key
    for key, entry in table.estimated_models.items():
        if key.endswith("/*"):
            prefix = key[:-2]
            if provider and provider == prefix:
                return entry, "estimated", key
            if f"{provider}/{model}" if provider else model:
                candidate = f"{provider}/{model}" if provider else model
                if candidate.startswith(prefix + "/"):
                    return entry, "estimated", key
        elif key.endswith("*"):
            prefix = key[:-1]
            if model.startswith(prefix) or (
                provider and f"{provider}/{model}".startswith(prefix)
            ):
                return entry, "estimated", key
    return None, None, None


def price_record(record: UsageRecord, table: RateTable) -> UsageRecord:
    details = {
        "rate_source": table.source,
        "effective_date": table.effective_date,
        "currency": table.currency,
        "unit": table.unit,
    }
    if not record.has_usage:
        return record.with_cost(None, "unknown", {**details, "reason": "missing usage"})
    if record.model is None:
        return record.with_cost(None, "unknown", {**details, "reason": "missing model"})
    entry, provenance, matched = _lookup_exact(table, record.provider, record.model)
    if entry is None:
        return record.with_cost(
            None,
            "unknown",
            {**details, "reason": f"no local rate for model {record.model!r}"},
        )
    assert matched is not None and provenance is not None
    details = {**details, "matched_key": matched}
    if record.input_tokens is None or record.output_tokens is None:
        return record.with_cost(
            None,
            "unknown",
            {**details, "reason": "missing token breakdown (input/output)"},
        )
    cache_read = record.cache_read_tokens or 0
    cache_write = record.cache_write_tokens or 0
    if cache_read + cache_write > record.input_tokens:
        return record.with_cost(
            None,
            "unknown",
            {**details, "reason": "cache tokens exceed input_tokens total"},
        )
    if cache_read and entry.cache_read is None:
        return record.with_cost(
            None,
            "unknown",
            {
                **details,
                "reason": f"missing rate for cache_read_tokens (model {record.model!r})",
            },
        )
    if cache_write and entry.cache_write is None:
        return record.with_cost(
            None,
            "unknown",
            {
                **details,
                "reason": f"missing rate for cache_write_tokens (model {record.model!r})",
            },
        )
    reasoning = record.reasoning_tokens or 0
    if reasoning > record.output_tokens:
        return record.with_cost(
            None,
            "unknown",
            {**details, "reason": "reasoning_tokens exceed output_tokens total"},
        )
    uncached_input = record.input_tokens - cache_read - cache_write
    input_cost = uncached_input * entry.input
    cache_read_cost = cache_read * (entry.cache_read or 0.0)
    cache_write_cost = cache_write * (entry.cache_write or 0.0)
    reasoning_rate = entry.reasoning if entry.reasoning is not None else entry.output
    output_cost = (
        record.output_tokens - reasoning
    ) * entry.output + reasoning * reasoning_rate
    cost = round(
        (input_cost + cache_read_cost + cache_write_cost + output_cost) / 1_000_000.0,
        12,
    )
    return record.with_cost(cost, provenance, details)


def summarize_cost(records: list[UsageRecord], table: RateTable | None = None) -> dict:
    priced = [
        record
        for record in records
        if record.cost_provenance == "priced" and record.cost_usd is not None
    ]
    estimated = [
        record
        for record in records
        if record.cost_provenance == "estimated" and record.cost_usd is not None
    ]
    unknown = [
        record for record in records if record not in priced and record not in estimated
    ]
    reasons: dict[str, int] = {}
    for record in unknown:
        reason = str(record.cost_details.get("reason") or "unknown cost")
        reasons[reason] = reasons.get(reason, 0) + 1
    known_records = priced + estimated
    priced_usd = (
        round(sum(record.cost_usd or 0.0 for record in priced), 12) if priced else None
    )
    estimated_usd = (
        round(sum(record.cost_usd or 0.0 for record in estimated), 12)
        if estimated
        else None
    )
    total_known = (
        round(sum(record.cost_usd or 0.0 for record in known_records), 12)
        if known_records
        else None
    )
    complete = bool(records) and len(unknown) == 0
    table_source = table.source if table is not None else None
    table_date = table.effective_date if table is not None else None
    if not records:
        provenance = "unknown"
    elif unknown:
        provenance = "unknown"
    elif estimated:
        provenance = "estimated"
    else:
        provenance = "priced"
    return {
        "priced": {
            "usd": priced_usd,
            "records": len(priced),
            "source": table_source if priced else None,
            "effective_date": table_date if priced else None,
        },
        "estimated": {
            "usd": estimated_usd,
            "records": len(estimated),
            "source": table_source if estimated else None,
            "effective_date": table_date if estimated else None,
        },
        "unknown": {
            "usd": None,
            "records": len(unknown),
            "reasons": reasons,
        },
        "total_usd": total_known if complete else None,
        "total_known_usd": total_known,
        "complete": complete,
        "provenance": provenance,
        "records": len(records),
    }
