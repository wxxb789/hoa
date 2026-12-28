"""Bind scoring to an endpoint or an offline replay, independently of its callers."""

import argparse
import json
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TypedDict

from ..config import SUPPORTED_APIS, Endpoint, resolve_endpoint
from ..io import loads_strict_json
from . import client


class DecisionJudge(Protocol):
    @property
    def is_live(self) -> bool: ...

    def evaluate_one(self, questions: list[dict], state: object) -> dict | None: ...

    def evaluate_batch(
        self,
        questions: list[dict],
        states: Iterable[object],
        *,
        cache_namespace: str | None = None,
    ) -> list[dict]:
        """Return an ordered list of reports with an `ok` field, one per state."""
        ...

    def evaluate_record(self, questions: list[dict], record: dict) -> dict | None:
        """Score a pack record; None indicates an unobserved prediction in replay."""
        ...

    def enforce_privacy(self, rubric: dict, records: Iterable[object]) -> None:
        """Preflight all inputs before scoring any of them."""
        ...


def is_marked_local(value: object) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if (
                "privacy_scope" in item
                and item["privacy_scope"] not in ("cloud_safe", "cloud-safe")
            ) or item.get("local_only", False) is not False:
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            text = item.lstrip().lstrip("\ufeff").lstrip()
            if not text.startswith(("{", "[")):
                continue
            try:
                pending.append(loads_strict_json(text))
            except json.JSONDecodeError:
                pass  # Text that resembles JSON but does not encode a record is ordinary text.
    return False


_BATCH_TIMEOUT = 35.0
_ABORTED = "aborted after earlier batch failure"


@dataclass(frozen=True, slots=True)
class HttpDecisionJudge:
    """Score states on an endpoint.

    A batch's states share one pacer and 429 cooldown; each state has its own retry and 429 budgets.
    """

    endpoint: Endpoint
    cache_dir: Path | None = None
    cache_backend: str | None = None
    cache_namespace: str = "default"
    retries: int = client.DEFAULT_RETRIES
    rate_limit_retries: int | None = None
    fail_fast: bool = False
    limiter: client.BatchRateLimiter | None = None
    transport: client.Transport | None = None  # None sends through client.post_json

    is_live = True

    @classmethod
    def for_pack(cls, endpoint: Endpoint) -> "HttpDecisionJudge":
        _require_native_probabilities(endpoint)
        return cls(endpoint, limiter=client.BatchRateLimiter(max_rps=endpoint.max_rps))

    def enforce_privacy(self, rubric: dict, records: Iterable[object]) -> None:
        if client.direct_loopback(self.endpoint.base_url):
            return
        inputs = {
            field: rubric[field]
            for field in ("privacy_scope", "local_only", "questions")
            if field in rubric
        }
        if is_marked_local(inputs) or any(
            is_marked_local(record) for record in records
        ):
            raise ValueError(
                "local_only data require a direct loopback HTTP(S) endpoint"
            )

    def evaluate_one(
        self,
        questions: list[dict],
        state: object,
        *,
        input_json: object | None = None,
        advisory_metadata: bool = False,
    ) -> dict:
        return client.evaluate_one(
            self.endpoint.base_url,
            self.endpoint.model,
            questions,
            state,
            cache_dir=self.cache_dir,
            cache_backend=self.cache_backend,
            cache_namespace=self.cache_namespace,
            limiter=self.limiter,
            input_json=input_json,
            advisory_metadata=advisory_metadata,
            transport=self.transport,
            **self.endpoint.request_options(),
        )

    def evaluate_batch(
        self,
        questions: list[dict],
        states: Iterable[object],
        *,
        cache_namespace: str | None = None,
        workers: int | None = None,
    ) -> list[dict]:
        workers = self.endpoint.workers if workers is None else workers
        if workers < 1:
            raise ValueError("workers must be a positive integer")
        if self.retries < 0:
            raise ValueError("retries must be non-negative")
        max_429_retries = (
            self.retries if self.rate_limit_retries is None else self.rate_limit_retries
        )
        if max_429_retries < 0:
            raise ValueError("rate_limit_retries must be non-negative")
        # Validate the cache once and keep the backend detected from the path for every state.
        store = client.cache_store(self.cache_dir, self.cache_backend)
        limiter = (
            self.limiter
            if self.limiter is not None
            else client.BatchRateLimiter(max_rps=self.endpoint.max_rps)
        )
        abort = threading.Event() if self.fail_fast else None
        namespace = self.cache_namespace if cache_namespace is None else cache_namespace

        def attempt(state: object) -> dict:
            return client.evaluate_one(
                self.endpoint.base_url,
                self.endpoint.model,
                questions,
                state,
                timeout=_BATCH_TIMEOUT,
                cache_dir=self.cache_dir,
                cache_namespace=namespace,
                cache_backend=None if store is None else store.backend,
                limiter=limiter,
                abort=abort,
                transport=self.transport,
                **self.endpoint.request_options(),
            )

        def fail(error: Exception) -> dict:
            if abort is not None:
                abort.set()
            return {"ok": False, "error": str(error)}

        def evaluate(state: object) -> dict:
            retried = rate_limited = 0
            while True:
                if abort is not None and abort.is_set():
                    return {"ok": False, "error": _ABORTED}
                try:
                    return {"ok": True, **attempt(state)}
                except client.RetryableEndpointError as exc:
                    if exc.status_code == 429:
                        limiter.record_rate_limit(exc.retry_after)
                        if rate_limited >= max_429_retries:
                            return fail(exc)
                        rate_limited += 1
                    elif retried >= self.retries:
                        return fail(exc)
                    else:
                        limiter.sleep_retry(retried, retry_after=exc.retry_after)
                        retried += 1
                except client.REQUEST_ERRORS as exc:
                    return fail(exc)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(evaluate, states))

    def evaluate_record(self, questions: list[dict], record: dict) -> dict:
        _require_native_probabilities(self.endpoint)
        state = record["state"]
        prediction = self.evaluate_one(
            questions,
            state,
            input_json=state
            if self.endpoint.api == "decisions"
            and isinstance(state, dict)
            and "image_references" in state
            else None,
            advisory_metadata=True,
        )
        # The wire client uses 0 for omitted base usage, so a zero here is not verified.
        usage = prediction.get("usage")
        if isinstance(usage, dict):
            for key in ("input_tokens", "output_tokens"):
                if usage.get(key) == 0:
                    del usage[key]
        return prediction


def _require_native_probabilities(endpoint: Endpoint) -> None:
    if endpoint.api == "chat-completions":
        raise ValueError(
            "Decision Packs require native decision probabilities, not chat-completions labels"
        )


@dataclass(frozen=True, slots=True)
class ReplayDecisionJudge:
    """Evaluate locally using a callable that must not send inputs to an endpoint."""

    score: Callable[[list[dict], object], dict | None]

    is_live = False

    @classmethod
    def from_field(cls, field: str) -> "ReplayDecisionJudge":
        def score(questions: list[dict], record: object) -> dict | None:
            if not isinstance(record, dict):
                raise ValueError("fixture replay requires a record")
            return record.get(field)

        return cls(score)

    def enforce_privacy(self, rubric: dict, records: Iterable[object]) -> None:
        # The adapter never sends inputs anywhere.
        return None

    def evaluate_one(self, questions: list[dict], state: object) -> dict | None:
        return self.score(questions, state)

    def evaluate_batch(
        self,
        questions: list[dict],
        states: Iterable[object],
        *,
        cache_namespace: str | None = None,
    ) -> list[dict]:
        results = []
        for state in states:
            try:
                prediction = self.evaluate_one(questions, state)
            except (OSError, RuntimeError, ValueError) as exc:
                results.append({"ok": False, "error": str(exc)})
            else:
                results.append(
                    {"ok": False, "error": "missing replay prediction"}
                    if prediction is None
                    else {"ok": True, **prediction}
                )
        return results

    def evaluate_record(self, questions: list[dict], record: dict) -> dict | None:
        return self.evaluate_one(questions, record)


_ENDPOINT_FIELDS = (
    ("provider", "provider shortcut: openai, gemini, or typesafe"),
    ("base-url", "decision endpoint base URL"),
    ("model", "endpoint model identifier"),
    ("api", "wire API (default: decisions)"),
    ("effort", "chat-completions reasoning effort (default: low)"),
)


class _CacheOptions(TypedDict):
    cache_dir: Path | None
    cache_backend: str | None


@dataclass(frozen=True, slots=True)
class EndpointCliSpec:
    skill: str
    shared: bool = True
    fallback_prefixes: tuple[str, ...] = ()
    include_workers: bool = True
    include_cache: Literal["dir", "backend"] | None = None
    suppress_defaults: bool = False

    def add_arguments(
        self, parser: argparse.ArgumentParser, *, tier: str | None = None
    ) -> None:
        default = argparse.SUPPRESS if self.suppress_defaults else None
        prefix = f"{tier}-" if tier else ""
        for name, help_text in _ENDPOINT_FIELDS:
            parser.add_argument(
                f"--{prefix}{name}",
                default=default,
                help=help_text,
                choices=SUPPORTED_APIS if name == "api" else None,
            )
        if tier:
            return
        if self.include_workers:
            parser.add_argument(
                "--workers",
                type=int,
                default=default,
                help="concurrent requests (default: 6)",
            )
        parser.add_argument(
            "--max-rps",
            type=float,
            default=default,
            help="max requests per second across workers (default: 4; 0 disables)",
        )
        if self.include_cache:
            parser.add_argument(
                "--cache-dir",
                type=Path,
                default=default,
                help="optional cache path (JSON directory or SQLite file)",
            )
        if self.include_cache == "backend":
            parser.add_argument(
                "--cache-backend",
                choices=client.CACHE_BACKENDS,
                default=default,
                help="disk cache backend (default: SQLite for .sqlite/.db files, JSON otherwise)",
            )

    def cache_options(self, args: argparse.Namespace) -> _CacheOptions:
        directory = getattr(args, "cache_dir", None) if self.include_cache else None
        backend = (
            getattr(args, "cache_backend", None)
            if self.include_cache == "backend"
            else None
        )
        if backend is not None and directory is None:
            raise ValueError("--cache-backend requires --cache-dir")
        return {"cache_dir": directory, "cache_backend": backend}

    def resolve(self, args: argparse.Namespace) -> Endpoint:
        return self._resolve(args, self._flags(args))

    def resolve_live(
        self, args: argparse.Namespace, *, tier: str | None = None
    ) -> Endpoint | None:
        flags = self._flags(args, tier)
        if not (
            args.live or any(flags[name] for name in ("provider", "base_url", "model"))
        ):
            return None
        return self._resolve(args, flags)

    @staticmethod
    def _flags(args: argparse.Namespace, tier: str | None = None) -> dict:
        fields = (name.replace("-", "_") for name, _ in _ENDPOINT_FIELDS)
        return {
            name: (getattr(args, f"{tier}_{name}", None) if tier else None)
            or getattr(args, name, None)
            for name in fields
        }

    def _resolve(self, args: argparse.Namespace, flags: dict) -> Endpoint:
        return resolve_endpoint(
            self.skill,
            flag_base_url=flags["base_url"],
            flag_model=flags["model"],
            flag_api=flags["api"],
            flag_effort=flags["effort"],
            flag_provider=flags["provider"],
            flag_workers=getattr(args, "workers", None)
            if self.include_workers
            else None,
            flag_max_rps=getattr(args, "max_rps", None),
            shared=self.shared,
            fallback_prefixes=self.fallback_prefixes,
        )
