"""Reconcile overlapping Codex usage records by response identity and source view."""

from __future__ import annotations

from collections.abc import Iterable

from .usage_common import _TOKEN_FIELDS, _empty_tokens


def _append_codex_record(
    records: list[dict],
    exact: dict[str, int],
    record: dict,
    stats: dict,
    *,
    complete_usage: bool = True,
) -> None:
    if response_id := record.get("response_id"):
        index = exact.setdefault(response_id, len(records))
        if index < len(records):
            previous = records[index]
            if record["has_usage"] and not previous["has_usage"]:
                records[index] = record
                previous, record = record, previous
            for key in _TOKEN_FIELDS:
                prior = previous[key]
                value = record[key]
                if prior is None:
                    previous[key] = value
                if key == "total_tokens":
                    # Keep the reported total for comparison, not accounting.
                    prior = previous.get("reported_total_tokens", prior)
                    value = record.get("reported_total_tokens", value)
                if prior is not None and value is not None and value != prior:
                    stats["errors"].append(
                        f"{record['session_id']}: Codex response {response_id!r} has "
                        f"conflicting {key}: {prior} ({previous['source_file']}) "
                        f"vs {value} ({record['source_file']})"
                    )
            if "reported_total_tokens" in record:
                previous.setdefault(
                    "reported_total_tokens", record["reported_total_tokens"]
                )
            if previous["total_tokens"] is None:
                input_tokens = previous["input_tokens"]
                output_tokens = previous["output_tokens"]
                if input_tokens is not None and output_tokens is not None:
                    total = input_tokens + output_tokens
                    reported = previous.get("reported_total_tokens")
                    if reported is not None and reported != total:
                        stats["errors"].append(
                            f"{record['session_id']}: Codex response {response_id!r} "
                            f"has conflicting total_tokens: {reported} reported vs "
                            f"{total} from input and output"
                        )
                    if not complete_usage or (total == 0 and reported):
                        # Anonymous usage may already cover this response. A
                        # positive total with zero base tokens is a context estimate.
                        previous.update(_empty_tokens())
                    else:
                        previous["total_tokens"] = total
                        previous["has_usage"] = True
            for key in (
                "provider",
                "model",
                "task_id",
                "role",
                "stage",
                "attempt",
                "parent_session",
                "latency_ms",
                "timestamp",
                "data_origin",
            ):
                if previous[key] is None:
                    previous[key] = record[key]
            previous["is_subagent"] |= record["is_subagent"]
            checkpoint = record.get("response_checkpoint", 0)
            if checkpoint > previous.get("response_checkpoint", 0):
                previous["response_checkpoint"] = checkpoint
            return
    records.append(record)


def _select_codex_representation(
    current: list[dict],
    alternate: list[dict],
    *,
    stats: dict | None = None,
    alternate_view: bool = False,
) -> list[dict]:
    """Merge identifiable responses; keep one view of anonymous overlapping usage."""

    def rank(records: list[dict]) -> tuple[bool, bool, bool, bool, int, bool]:
        first = records[0]
        return (
            any(record["has_usage"] for record in records),
            not first.get("_coverage_placeholder", False),
            first["source"] != "codex-sqlite",
            any(record.get("response_id") for record in records),
            sum(record["total_tokens"] or 0 for record in records),
            first["record_id"].startswith("codex-rollout:"),
        )

    current_rank, alternate_rank = rank(current), rank(alternate)
    if alternate_rank > current_rank:
        current, alternate = alternate, current
        current_rank, alternate_rank = alternate_rank, current_rank
    if stats is not None:

        def anonymous_usage(records: list[dict]) -> Iterable[dict]:
            return (
                record
                for record in records
                if record["has_usage"] and not record.get("response_id")
            )

        def same_exec_file(record: dict, anonymous: dict) -> bool:
            return (
                anonymous["record_id"].startswith("codex-stream:")
                and record["root_index"] == anonymous["root_index"]
                and record["source_file"] == anonymous["source_file"]
            )

        current_anonymous = next(anonymous_usage(current), None)
        overlapping_views = False
        if alternate_view and current_rank[0] and alternate_rank[0]:
            alternate_anonymous = next(anonymous_usage(alternate), None)
            anonymous = current_anonymous or alternate_anonymous
            overlapping_views = anonymous is not None
            if (
                anonymous is not None
                and anonymous["record_id"].startswith("codex-stream:")
                and (current_anonymous is None or alternate_anonymous is None)
            ):
                mixed, keyed = (
                    (current, alternate)
                    if current_anonymous is not None
                    else (alternate, current)
                )
                # An exec file emits anonymous usage only for turns without keyed
                # responses. Match the IDs even when their usage is incomplete.
                stream_ids = {
                    rid
                    for record in mixed
                    if (rid := record.get("response_id"))
                    and same_exec_file(record, anonymous)
                }
                if all(
                    rid in stream_ids
                    for record in keyed
                    if (rid := record.get("response_id"))
                ):
                    current, alternate = mixed, keyed
                    current_anonymous = None  # Retained, but not overlapping.
                    overlapping_views = False

        ambiguous = False
        if overlapping_views:

            def observed(
                records: list[dict],
            ) -> tuple[int, int, dict[str, tuple[int, int]]]:
                input_tokens = output_tokens = 0
                responses: dict[str, tuple[int, int]] = {}
                for record in records:
                    if record["has_usage"]:
                        input_count = record["input_tokens"]
                        output_count = record["output_tokens"]
                        input_tokens += input_count
                        output_tokens += output_count
                        if response_id := record.get("response_id"):
                            responses[response_id] = (input_count, output_count)
                return input_tokens, output_tokens, responses

            # Compare whole views when anonymous usage might already cover the
            # other view's response IDs, rather than unioning their responses.
            identified, other = (
                (alternate, current)
                if current_anonymous is not None
                else (current, alternate)
            )
            identified_input, identified_output, responses = observed(identified)
            other_input, other_output, other_responses = observed(other)
            if (
                len(responses) == len(identified)
                and identified_input >= other_input
                and identified_output >= other_output
                and all(
                    responses.get(rid) == usage
                    for rid, usage in other_responses.items()
                )
            ):
                current, alternate = identified, other
                current_anonymous = None
            else:
                ambiguous = (
                    identified_input != other_input
                    or identified_output != other_output
                    or responses != other_responses
                )
        elif not alternate_view and current_rank[0] and alternate_rank[0]:
            ambiguous = any(
                record["snapshot_mode"] == "delta" or current_rank[3]
                for group in (current, alternate)
                for record in anonymous_usage(group)
            )

        if ambiguous:
            stats["errors"].append(
                f"{alternate[0]['session_id']}: ambiguous Codex usage overlap between "
                f"{current[0]['source_file']} and {alternate[0]['source_file']}"
            )

        exact = {
            record["response_id"]: index
            for index, record in enumerate(current)
            if record.get("response_id")
        }
        for record in alternate:
            response_id = record.get("response_id")
            if not response_id:
                continue
            index = exact.get(response_id)
            if index is None:
                anonymous_overlap = current_anonymous is not None or overlapping_views
            elif current_anonymous is not None:
                previous = current[index]
                anonymous_overlap = not previous["has_usage"] and not same_exec_file(
                    previous, current_anonymous
                )
            else:
                anonymous_overlap = False
            if anonymous_overlap and record["has_usage"]:
                continue
            _append_codex_record(
                current, exact, record, stats, complete_usage=not anonymous_overlap
            )

    # Without a shared turn identity, missing turns may overlap one another, but
    # a token aggregate cannot prove that a missing turn was measured.
    fallback = alternate[0]
    missing = sum(
        not record["has_usage"]
        and not record.get("_coverage_placeholder")
        and not record.get("response_id")
        for record in current
    )
    for record in alternate:
        if (
            not record["has_usage"]
            and not record.get("_coverage_placeholder")
            and not (stats is not None and record.get("response_id"))
        ):
            if missing:
                missing -= 1
            else:
                record.update(
                    _empty_tokens()
                )  # Partial buckets could overlap chosen usage.
                record["source"] = current[0][
                    "source"
                ]  # Keep thread-level task attribution.
                record["session_id"] = current[0]["session_id"]
                current.append(record)
    for record in current:
        for key in (
            "task_id",
            "stage",
            "role",
            "attempt",
            "parent_session",
        ):
            if record[key] is None:
                record[key] = fallback[key]
        record["is_subagent"] |= fallback["is_subagent"]
    return current
