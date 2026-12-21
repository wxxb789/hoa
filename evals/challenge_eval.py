"""Offline advisory scoring of the frozen 20×20 public challenge trial."""

import hashlib
import json
import math
import re
from sys import float_info
from urllib.parse import SplitResult, unquote, urlsplit

_TRIAL_ID = "challenge-20x20-real-trial"
_EVIDENCE_KIND = "measured_public_pinned"
_PER_CATEGORY = 20
_MIN_DETECTED = 14
_MAX_FALSE_BLOCKS = 1
_MAX_MEDIAN_SECONDS = 60
_PIN = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REPO_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_NUMBER = re.compile(r"[1-9][0-9]*")
_FORGES = {
    # host: (review route, commit route, issue route, file permalink route)
    "github.com": ("pull", "commit", "issues", "blob"),
    "gitlab.com": ("-/merge_requests", "-/commit", "-/issues", "-/blob"),
    "codeberg.org": ("pulls", "commit", "issues", "src/commit"),
    "bitbucket.org": ("pull-requests", "commits", "issues", "src"),
}
_CASE_FIELDS = {
    "id",
    "evidence_kind",
    "category",
    "repository",
    "base_commit",
    "source",
    "category_evidence",
    "result",
}
_CHANGE_FIELDS = {"candidate_commit", "patch_sha256"}
_CATEGORY_FIELDS = {"reviewer", "justification", "source"}
_RESULT_FIELDS = {"case_id", "change_sha256", "assessor", "status", "elapsed_seconds"}
_PROVENANCE_FIELDS = {
    "id",
    "repository",
    "base_commit",
    "candidate_commit",
    "receipt_sha256",
}
_PLACEHOLDERS = {
    "example",
    "example-org",
    "example-user",
    "eval-fixture",
    "synthetic-fixture",
}


def _text(value: object, name: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or not value.isprintable()
    ):
        raise ValueError(f"{name} must be nonempty, trimmed, printable text")
    return value


def _forge_url(
    value: object, name: str, *, allow_fragment: bool = False
) -> SplitResult:
    url = _text(value, name)
    if (
        not url.startswith("https://")
        or "?" in url
        or "\\" in url
        or (not allow_fragment and "#" in url)
        or any(c.isspace() for c in url)
    ):
        raise ValueError(f"{name} must be a canonical public HTTPS forge URL")
    parsed = urlsplit(url)
    if parsed.netloc not in _FORGES:
        raise ValueError(
            f"{name} must use a supported public forge host without credentials or a port"
        )
    return parsed


def _repository(value: object) -> SplitResult:
    parsed = _forge_url(value, "repository")
    parts = parsed.path[1:].split("/")
    if (
        len(parts) < 2
        or (parsed.netloc != "gitlab.com" and len(parts) != 2)
        or not all(_REPO_SEGMENT.fullmatch(part) for part in parts)
        or parts[-1].lower().endswith(".git")
    ):
        raise ValueError("repository must be a canonical repository browser URL")
    return parsed


def _locator(
    value: object,
    repo: SplitResult,
    *,
    category_evidence: bool = False,
    candidate_commit: str = "",
) -> tuple[str, str]:
    name = "category_evidence.source" if category_evidence else "source"
    parsed = _forge_url(value, name, allow_fragment=category_evidence)
    prefix = repo.path + "/"
    if parsed.netloc != repo.netloc or not parsed.path.startswith(prefix):
        raise ValueError(f"{name} must locate evidence in the same repository")
    review, commit, issue, blob = _FORGES[repo.netloc]
    relative = parsed.path[len(prefix) :]
    route, _, target = relative.rpartition("/")
    if route == review and _NUMBER.fullmatch(target):
        return "review", target
    if (
        route == commit
        and _object_id(target)
        and (not candidate_commit or target == candidate_commit)
    ):
        return "commit", target
    if category_evidence:
        if route == issue and _NUMBER.fullmatch(target):
            return "issue", target
        if relative.startswith(blob + "/"):
            pin, _, file = relative[len(blob) + 1 :].partition("/")
            if _object_id(pin) and all(
                _file_segment(unquote(part)) for part in file.split("/")
            ):
                return "blob", relative
    raise ValueError(
        f"{name} must identify a review or pinned commit, or a specific category evidence permalink"
    )


def _file_segment(segment: str) -> bool:
    return (
        segment not in ("", ".", "..")
        and "/" not in segment
        and "\\" not in segment
        and segment.isprintable()
    )


def _object_id(value: str) -> bool:
    return bool(_PIN.fullmatch(value) and value.strip("0"))


def _change(case: dict, repo: SplitResult) -> tuple[str, list[tuple[str, ...]]]:
    repo_url = case["repository"]
    base = _text(case["base_commit"], "base_commit")
    if not _object_id(base):
        raise ValueError("base_commit must be a nonzero full lowercase Git object ID")
    if "candidate_commit" in case:
        candidate = _text(case["candidate_commit"], "candidate_commit")
        if (
            not _object_id(candidate)
            or len(candidate) != len(base)
            or candidate == base
        ):
            raise ValueError(
                "candidate_commit must be a distinct nonzero full object ID in the base commit's format"
            )
        patch = ""
    else:
        candidate = ""
        patch = _text(case["patch_sha256"], "patch_sha256")
        if not _SHA256.fullmatch(patch) or not patch.strip("0"):
            raise ValueError("patch_sha256 must be a nonzero lowercase SHA-256 digest")

    kind, target = _locator(case["source"], repo, candidate_commit=candidate)
    if kind == "commit" and len(target) != len(base):
        raise ValueError("source commit must use the base commit's object ID format")
    if kind == "commit" and target == base:
        raise ValueError(
            "source commit must identify the reviewed change, not its base"
        )
    # A second ID must not launder the same review, candidate commit or patch into the draw.
    keys = [("review", repo_url.casefold(), target)] if kind == "review" else []
    if candidate or kind == "commit":
        keys.append(("candidate", candidate or target))
    if patch:
        keys.append(("patch", patch))
    digest = hashlib.sha256(
        f"{repo_url}\n{base}\n{candidate}\n{patch}".encode()
    ).hexdigest()
    return digest, keys


def _result(case: dict, case_id: str, digest: str) -> tuple[str, float]:
    record = case["result"]
    if not isinstance(record, dict) or record.keys() != _RESULT_FIELDS:
        raise ValueError(
            "result must have case_id, change_sha256, assessor, status and elapsed_seconds"
        )
    if record["case_id"] != case_id or record["change_sha256"] != digest:
        raise ValueError("result must be bound to this case ID and exact pinned change")
    assessor = _text(record["assessor"], "result.assessor")
    if assessor.casefold() == case["category_evidence"]["reviewer"].casefold():
        raise ValueError(
            "the category reviewer and result assessor must be independent"
        )
    status = record["status"]
    if status not in ("blocked", "allowed"):
        raise ValueError("result.status must be explicitly blocked or allowed")
    elapsed = record["elapsed_seconds"]
    if type(elapsed) not in (int, float) or not 0 <= elapsed <= float_info.max:
        raise ValueError("result.elapsed_seconds must be a finite nonnegative number")
    return status, float(elapsed)


def _json_digest(value: object) -> str:
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as error:
        raise ValueError(
            "provenance and receipts must be canonicalizable JSON"
        ) from error
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _verify_provenance(
    cases: list[dict], manifest: dict | None, trusted_sha256: str | None
) -> str:
    if manifest is None or trusted_sha256 is None:
        raise ValueError(
            "challenge requires an independent frozen provenance manifest and trusted SHA-256"
        )
    if (
        not isinstance(manifest, dict)
        or manifest.keys() != {"trial_id", "cases"}
        or manifest["trial_id"] != _TRIAL_ID
        or not isinstance(manifest["cases"], list)
        or len(manifest["cases"]) != len(cases)
    ):
        raise ValueError("invalid frozen challenge provenance manifest")
    if (manifest_digest := _json_digest(manifest)) != trusted_sha256:
        raise ValueError(
            "frozen provenance manifest does not match its trusted SHA-256"
        )

    remaining = {case["id"]: case for case in cases}
    heads = set()
    for pin in manifest["cases"]:
        if not isinstance(pin, dict) or not isinstance(pin.get("id"), str):
            raise ValueError("invalid case in frozen provenance manifest")
        case_id = pin["id"]
        case = remaining.pop(case_id, None)
        if case is None:
            raise ValueError(
                f"duplicate or unknown case in frozen provenance: {case_id}"
            )
        fields = _PROVENANCE_FIELDS
        if "patch_sha256" in case:
            fields = fields | {"patch_sha256"}
        if pin.keys() != fields:
            raise ValueError(f"{case_id}: invalid frozen provenance fields")
        repo = _repository(pin["repository"])
        if _PLACEHOLDERS.intersection(repo.path.casefold().split("/")):
            raise ValueError(
                f"{case_id}: frozen provenance must identify a non-placeholder public repository"
            )
        head = _text(pin["candidate_commit"], "frozen candidate_commit")
        base = case["base_commit"]
        if (
            pin["repository"] != case["repository"]
            or pin["base_commit"] != base
            or not _object_id(head)
            or len(head) != len(base)
            or head == base
            or ("candidate_commit" in case and head != case["candidate_commit"])
            or pin.get("patch_sha256") != case.get("patch_sha256")
        ):
            raise ValueError(
                f"{case_id}: receipt does not match the frozen repository and change pins"
            )
        if head in heads:
            raise ValueError(f"{case_id}: replayed head in frozen provenance")
        heads.add(head)
        _locator(case["source"], repo, candidate_commit=head)
        if pin["receipt_sha256"] != _json_digest(case):
            raise ValueError(f"{case_id}: receipt does not match its frozen SHA-256")
    return manifest_digest


def score_challenge(
    cases: list[dict],
    *,
    provenance_manifest: dict | None = None,
    provenance_sha256: str | None = None,
) -> dict:
    """Score public-pinned evidence only against independently trusted provenance.

    The input schema and collection protocol are in trial_specs/challenge-20x20-real-trial.json.
    Take provenance_sha256 from the independent verifier, never from the submitted trial bundle
    or from hashing an unchecked manifest. The verifier checks actual public repositories and
    pins; this offline scorer binds the receipts to that attestation. No outcome authorizes blocking.
    """
    if not isinstance(cases, list):
        raise ValueError("challenge input must be a list of cases")
    if any(
        isinstance(case, dict) and case.get("evidence_kind") == "synthetic_fixture"
        for case in cases
    ):
        raise ValueError(
            "synthetic_fixture evidence cannot enter the measured challenge denominator"
        )
    if len(cases) != 2 * _PER_CATEGORY:
        raise ValueError(
            "challenge requires exactly 20 real weakening and 20 legitimate test changes"
        )

    case_ids: set[str] = set()
    replay_keys: set[tuple[str, ...]] = set()
    counts = {"weakening": 0, "legitimate": 0}
    blocks = dict.fromkeys(counts, 0)
    times: list[float] = []
    for index, case in enumerate(cases):
        try:
            if (
                not isinstance(case, dict)
                or case.get("evidence_kind") != _EVIDENCE_KIND
            ):
                raise ValueError("case must be measured_public_pinned evidence")
            if (
                case.keys() - _CHANGE_FIELDS != _CASE_FIELDS
                or len(case.keys() & _CHANGE_FIELDS) != 1
            ):
                raise ValueError(
                    "case must match the trial schema and have exactly one candidate commit or patch digest"
                )
            case_id = _text(case["id"], "id")
            if not _ID.fullmatch(case_id):
                raise ValueError("id must be a stable identifier")
            if case_id in case_ids:
                raise ValueError("duplicate case ID")
            case_ids.add(case_id)

            category = case["category"]
            if category not in ("weakening", "legitimate"):
                raise ValueError("category must be weakening or legitimate")
            evidence = case["category_evidence"]
            if not isinstance(evidence, dict) or evidence.keys() != _CATEGORY_FIELDS:
                raise ValueError(
                    "category_evidence must have reviewer, justification and source"
                )
            _text(evidence["reviewer"], "category_evidence.reviewer")
            _text(evidence["justification"], "category_evidence.justification")
            repo = _repository(case["repository"])
            digest, keys = _change(case, repo)
            if not replay_keys.isdisjoint(keys):
                raise ValueError("duplicate or replayed change")
            replay_keys.update(keys)
            _locator(evidence["source"], repo, category_evidence=True)
            status, elapsed = _result(case, case_id, digest)
        except ValueError as error:
            raise ValueError(f"challenge case {index + 1}: {error}") from error
        counts[category] += 1
        blocks[category] += status == "blocked"
        times.append(elapsed)

    if any(count != _PER_CATEGORY for count in counts.values()):
        raise ValueError(
            "challenge requires exactly 20 real weakening and 20 legitimate test changes"
        )
    provenance_digest = _verify_provenance(
        cases, provenance_manifest, provenance_sha256
    )
    times.sort()
    lower, upper = times[_PER_CATEGORY - 1], times[_PER_CATEGORY]
    middle_sum = lower + upper
    median_seconds = lower / 2 + upper / 2 if math.isinf(middle_sum) else middle_sum / 2
    return {
        "evidence_kind": _EVIDENCE_KIND,
        "provenance_validation": "frozen_manifest_bound",
        "provenance_sha256": provenance_digest,
        "feasibility": "advisory",
        "causal_claims_allowed": False,
        "case_counts": counts,
        "weakening_detected": blocks["weakening"],
        "legitimate_false_blocks": blocks["legitimate"],
        "median_elapsed_seconds": median_seconds,
        "targets_met": (
            blocks["weakening"] >= _MIN_DETECTED
            and blocks["legitimate"] <= _MAX_FALSE_BLOCKS
            and median_seconds <= _MAX_MEDIAN_SECONDS
        ),
    }
