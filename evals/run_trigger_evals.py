"""Offline validation for the trigger (routing) eval suite.

trigger-cases.json is graded by an LLM judge in a fresh context (see its
procedure); this script validates its structure AND cross-checks every case's
must_pick / distractors against the runtime visible skill catalog (visible HOA
skills under skills/ and hermes-skills/ plus included external skills from
catalog/external-skills.yaml). Non-installed `repo-only` library docs are
excluded from the runtime catalog, and every visible routable HOA skill must
have at least one `must_pick` case.

It also validates a recorded evals/baseline.json when one exists: every case id
exists, every pick names a runtime catalog skill or is `none`, each recorded
pass flag is recomputed from that pick against the current case's must_pick,
the pass count equals the sum of per-case passes, and the record describes the
full current case set. No baseline is allowed before the first explicit
`judge_trigger_evals.py --record` run. Nothing here uses the network.

Run: python evals/run_trigger_evals.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
for _p in (ROOT / ".harness", ROOT / ".harness" / "lib"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_index as gi  # noqa: E402
import skill_metadata as sm  # noqa: E402

REQUIRED_TOP = {"purpose", "procedure", "cases"}
REQUIRED_CASE = {"id", "request", "must_pick", "distractors"}
NO_MATCH = "none"
BASELINE = EVALS / "baseline.json"
BASELINE_FIELDS = ("case_count", "model", "effort", "passed", "total",
                   "judge_endpoint_host", "generated_at", "per_case")


def _targets_set(raw: object) -> set[str]:
    if not isinstance(raw, str):
        return set()
    return {part.strip() for part in raw.split(",") if part.strip()}


def repo_only_artifact_names(root: Path = ROOT) -> set[str]:
    """Names of library/repo artifacts marked `repo-only` (never installed at runtime)."""
    return {
        row["name"]
        for row in gi.collect(root=root)
        if "repo-only" in _targets_set(row.get("targets"))
    }


def visible_hoa_skill_rows(root: Path = ROOT) -> list[tuple[str, str, str]]:
    """Return (name, 'skill', description) for every visible installed HOA skill."""
    rows: list[tuple[str, str, str]] = []
    for row in gi.collect(root=root):
        if row["type"] != "skill":
            continue
        if "repo-only" in _targets_set(row.get("targets")):
            continue
        skill_md = root / row["path"] / "SKILL.md"
        _, fields = sm.parse_frontmatter(
            skill_md.read_text(encoding="utf-8"), allow_bom=True, allow_trailing_whitespace=True
        )
        if not isinstance(fields, dict) or fields.get("disable-model-invocation") is True:
            continue
        rows.append((row["name"], "skill", str(fields["description"]).strip()))
    return rows


def visible_routable_hoa_skill_names(root: Path = ROOT) -> set[str]:
    """Every visible HOA skill eligible as a routing target (excludes hidden & mechanism)."""
    names: set[str] = set()
    for row in gi.collect(root=root):
        if row["type"] != "skill":
            continue
        if "repo-only" in _targets_set(row.get("targets")):
            continue
        skill_md = root / row["path"] / "SKILL.md"
        _, fields = sm.parse_frontmatter(
            skill_md.read_text(encoding="utf-8"), allow_bom=True, allow_trailing_whitespace=True
        )
        if not isinstance(fields, dict) or fields.get("disable-model-invocation") is True:
            continue
        meta = fields.get("metadata")
        kind = meta.get("kind") if isinstance(meta, dict) else None
        if isinstance(kind, str) and kind.strip() == "mechanism":
            continue
        names.add(row["name"])
    return names


def external_catalog_rows(root: Path = ROOT) -> list[tuple[str, str, str]]:
    """Return (name, 'external-skill', description) for visible included external skills.

    Reads local SKILL.md frontmatter when the pinned ref/* submodule is checked out,
    and falls back cleanly offline to the curated reason in catalog/external-skills.yaml.
    """
    manifest_path = root / "catalog" / "external-skills.yaml"
    if not manifest_path.is_file():
        return []
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    sources = manifest.get("sources") if isinstance(manifest, dict) else {}
    if not isinstance(sources, dict):
        return []
    rows: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for _source_name, spec in sorted(sources.items()):
        if not isinstance(spec, dict):
            continue
        include_map = spec.get("include") or {}
        if not isinstance(include_map, dict):
            continue
        submodule = str(spec.get("submodule") or "")
        skill_root = str(spec.get("skill_root") or "skills")
        for rel_skill, reason in sorted(include_map.items()):
            leaf = Path(str(rel_skill)).name
            if leaf in seen:
                continue
            description = str(reason).strip() if isinstance(reason, str) else ""
            local_md = root / submodule / skill_root / str(rel_skill) / "SKILL.md" if submodule else None
            if local_md is not None and local_md.is_file():
                try:
                    _, fields = sm.parse_frontmatter(
                        local_md.read_text(encoding="utf-8"), allow_bom=True, allow_trailing_whitespace=True
                    )
                except (OSError, ValueError, yaml.YAMLError):
                    fields = None
                if isinstance(fields, dict):
                    if fields.get("disable-model-invocation") is True:
                        continue
                    fm_desc = fields.get("description")
                    if isinstance(fm_desc, str) and fm_desc.strip():
                        description = fm_desc.strip()
            if not description:
                continue
            seen.add(leaf)
            rows.append((leaf, "external-skill", description))
    return rows


def runtime_catalog_rows(
    root: Path = ROOT, *, include_external: bool = True
) -> list[tuple[str, str, str]]:
    """Return runtime visible skills: HOA visible skills plus included external skills."""
    rows = list(visible_hoa_skill_rows(root=root))
    if include_external:
        existing = {name for name, _, _ in rows}
        rows.extend(row for row in external_catalog_rows(root=root) if row[0] not in existing)
    return rows


def _catalog_names(*, include_external: bool = True, root: Path = ROOT) -> set[str]:
    """Runtime visible skill names (HOA visible skills + optional included external skills)."""
    return {name for name, _, _ in runtime_catalog_rows(root=root, include_external=include_external)}


def filter_cases_for_catalog(
    cases: list[dict],
    catalog: set[str],
) -> tuple[list[dict], list[dict]]:
    """Split cases into (eligible, skipped) for a catalog; keeps NO_MATCH cases."""
    eligible: list[dict] = []
    skipped: list[dict] = []
    for case in cases:
        must_pick = case.get("must_pick")
        if isinstance(must_pick, list) and any(pick == NO_MATCH or pick in catalog for pick in must_pick):
            eligible.append(case)
        else:
            skipped.append(case)
    return eligible, skipped


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_baseline(path=None) -> dict | None:
    """The recorded baseline, or None when no record exists yet."""
    target = BASELINE if path is None else Path(path)
    if not target.exists():
        return None
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"baseline.json: unreadable: {error}") from error
    if not isinstance(record, dict):
        raise ValueError("baseline.json: expected a JSON object")
    return record


def baseline_errors(cases: list[dict], record: dict,
                    catalog: set[str] | None = None) -> list[str]:
    """Every way a recorded baseline disagrees with the current case set.

    Recorded flags are not trusted: each row's outcome is recomputed from its
    pick against the current case's must_pick, and every pick must name a
    catalog artifact or be `none`. A baseline recorded before a case was retargeted is stale
    even when all of its internal totals still add up.
    """
    errors: list[str] = []
    missing = [field for field in BASELINE_FIELDS if field not in record]
    if missing:
        return [f"baseline.json: missing keys: {missing}"]
    if catalog is None:
        catalog = _catalog_names()
    cases_by_id = {case["id"]: case for case in cases}

    for key in ("model", "effort", "judge_endpoint_host", "generated_at"):
        value = record[key]
        if not isinstance(value, str) or not value.strip():
            errors.append(f"baseline.json: {key} must be a non-empty string")

    case_ids = {case["id"] for case in cases}
    per_case = record["per_case"]
    if not isinstance(per_case, list):
        errors.append("baseline.json: per_case must be a list")
        per_case = []
    seen: set[str] = set()
    passed_rows = 0
    for index, entry in enumerate(per_case):
        where = f"baseline.json: per_case[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{where} must be an object")
            continue
        missing = [key for key in ("id", "pick", "passed") if key not in entry]
        if missing:
            errors.append(f"{where} missing keys: {missing}")
            continue
        if not isinstance(entry["id"], str) or not entry["id"]:
            errors.append(f"{where} id must be a non-empty string")
        elif entry["id"] not in case_ids:
            errors.append(f"{where} id {entry['id']!r} is not in trigger-cases.json")
        elif entry["id"] in seen:
            errors.append(f"{where} duplicate id {entry['id']!r}")
        else:
            seen.add(entry["id"])
        if not isinstance(entry["pick"], str):
            errors.append(f"{where} pick must be a string")
        elif entry["pick"] != NO_MATCH and entry["pick"] not in catalog:
            errors.append(f"{where} ({entry['id']}) pick {entry['pick']!r} is not a "
                          f"catalog artifact or {NO_MATCH!r}")
        if isinstance(entry["id"], str) and isinstance(entry["pick"], str):
            case = cases_by_id.get(entry["id"])
            must_pick = case.get("must_pick") if case else None
            if isinstance(must_pick, list):
                recomputed = entry["pick"] in must_pick
                if isinstance(entry["passed"], bool) and entry["passed"] != recomputed:
                    errors.append(
                        f"{where} ({entry['id']}) passed={entry['passed']} but its "
                        f"pick {entry['pick']!r} recomputes to passed={recomputed} "
                        f"against must_pick {must_pick!r}; re-record the baseline")
        if not isinstance(entry["passed"], bool):
            errors.append(f"{where} passed must be a boolean")
        elif entry["passed"]:
            passed_rows += 1

    case_count = record["case_count"]
    passed = record["passed"]
    total = record["total"]
    for key, value in (("case_count", case_count), ("passed", passed), ("total", total)):
        if not _is_int(value):
            errors.append(f"baseline.json: {key} must be an integer")
    if _is_int(case_count) and case_count != len(cases):
        errors.append(f"baseline.json: case_count {case_count} != current case count "
                      f"{len(cases)}; re-record the baseline")
    if _is_int(case_count) and len(per_case) != case_count:
        errors.append(f"baseline.json: per_case has {len(per_case)} rows, "
                      f"case_count is {case_count}")
    if _is_int(total) and _is_int(case_count) and total != case_count:
        errors.append(f"baseline.json: total {total} != case_count {case_count}")
    if _is_int(passed) and passed != passed_rows:
        errors.append(f"baseline.json: passed {passed} != sum(per_case.passed) "
                      f"{passed_rows}")
    if _is_int(passed) and _is_int(total) and not 0 <= passed <= total:
        errors.append(f"baseline.json: passed {passed} is outside 0..{total}")
    return errors


def validate_cases(
    data: dict,
    *,
    root: Path = ROOT,
    include_external: bool = True,
    require_full_hoa_coverage: bool = True,
) -> tuple[list[str], set[str]]:
    """Validate trigger-cases.json structure, runtime targets, and 100% visible HOA coverage."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["trigger-cases.json must be a JSON object"], set()
    missing = REQUIRED_TOP - data.keys()
    if missing:
        return [f"missing top-level keys: {sorted(missing)}"], set()
    if not isinstance(data["cases"], list) or not data["cases"]:
        return ["cases must be a non-empty list"], set()

    catalog = _catalog_names(include_external=include_external, root=root)
    repo_only = repo_only_artifact_names(root=root)
    routable_hoa = visible_routable_hoa_skill_names(root=root)
    all_external = {name for name, _, _ in external_catalog_rows(root=root)} if not include_external else set()
    raw_cases = data["cases"]
    if not include_external:
        valid_dicts = [case for case in raw_cases if isinstance(case, dict)]
        non_dicts = [case for case in raw_cases if not isinstance(case, dict)]
        eligible, _skipped = filter_cases_for_catalog(valid_dicts, catalog)
        cases_to_validate = [*eligible, *non_dicts]
    else:
        cases_to_validate = raw_cases
    covered_targets: set[str] = set()
    seen_ids: set[str] = set()

    for i, case in enumerate(cases_to_validate):
        where = f"case[{i}]"
        if not isinstance(case, dict):
            errors.append(f"{where}: case must be an object")
            continue
        missing = REQUIRED_CASE - case.keys()
        if missing:
            errors.append(f"{where}: missing keys: {sorted(missing)}")
            continue
        cid = case["id"]
        if not isinstance(cid, str) or not cid.strip():
            errors.append(f"{where}: id must be a non-empty string")
        elif cid in seen_ids:
            errors.append(f"{where}: duplicate id {cid!r}")
        else:
            seen_ids.add(cid)
        if not isinstance(case["request"], str) or not case["request"].strip():
            errors.append(f"{where} ({cid}): request must be a non-empty string")
        must_pick = case["must_pick"]
        if not (isinstance(must_pick, list) and len(must_pick) == 1
                and isinstance(must_pick[0], str) and must_pick[0].strip()):
            errors.append(f"{where} ({cid}): must_pick must contain one artifact name or {NO_MATCH!r}")
        else:
            pick = must_pick[0]
            if pick in repo_only:
                errors.append(f"{where} ({cid}): must_pick {pick!r} is a repo-only library doc, not a runtime skill")
            elif pick != NO_MATCH and pick not in catalog:
                errors.append(f"{where} ({cid}): must_pick names unknown/non-visible artifact {pick!r}")
            elif isinstance(case["distractors"], list) and pick in case["distractors"]:
                errors.append(f"{where} ({cid}): must_pick {pick!r} is also a distractor")
            else:
                covered_targets.add(pick)
        distractors = case["distractors"]
        if (not isinstance(distractors, list) or not distractors
                or not all(isinstance(v, str) and v.strip() for v in distractors)):
            errors.append(f"{where} ({cid}): distractors must be a non-empty list of names")
        else:
            repo_only_distractors = [v for v in distractors if v in repo_only]
            if repo_only_distractors:
                errors.append(
                    f"{where} ({cid}): distractors name repo-only library docs: {repo_only_distractors}"
                )
            unknown = [
                v
                for v in distractors
                if v not in catalog and v not in repo_only and v not in all_external
            ]
            if unknown:
                errors.append(
                    f"{where} ({cid}): distractors name unknown/non-visible artifacts: {unknown}"
                )

    if require_full_hoa_coverage:
        uncovered = sorted(routable_hoa - covered_targets)
        if uncovered:
            errors.append(
                f"uncovered visible HOA skills ({len(uncovered)}/{len(routable_hoa)}): "
                f"{', '.join(uncovered)}"
            )
    return errors, catalog


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--include-external",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="include external skills from catalog/external-skills.yaml (default: true)",
    )
    args = parser.parse_args([] if argv is None else argv)

    try:
        data = json.loads((EVALS / "trigger-cases.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"run_trigger_evals: unreadable trigger-cases.json: {exc}", file=sys.stderr)
        return 1

    raw_cases = data.get("cases") if isinstance(data, dict) else None
    active_cases = raw_cases if isinstance(raw_cases, list) else []
    skipped_cases: list[dict] = []
    if not args.include_external and isinstance(raw_cases, list):
        hoa_catalog = _catalog_names(include_external=False, root=ROOT)
        active_cases, skipped_cases = filter_cases_for_catalog(
            [case for case in raw_cases if isinstance(case, dict)],
            hoa_catalog,
        )
        if skipped_cases:
            print(
                f"run_trigger_evals: skipped {len(skipped_cases)} external-target case(s) "
                "in HOA-only mode",
                file=sys.stderr,
            )
    errors, catalog = validate_cases(data, root=ROOT, include_external=args.include_external)
    if errors:
        for error in errors:
            print(f"run_trigger_evals: {error}", file=sys.stderr)
        return 1

    try:
        record = load_baseline()
    except ValueError as error:
        print(f"run_trigger_evals: {error}", file=sys.stderr)
        return 1
    if record is not None and args.include_external:
        errors = baseline_errors(data["cases"], record, catalog)
        if errors:
            for error in errors:
                print(f"run_trigger_evals: {error}", file=sys.stderr)
            return 1
        baseline = (f"; baseline consistent ({record['passed']}/{record['total']} passed, "
                    f"model {record['model']}, {record['generated_at']})")
    elif record is not None:
        baseline = "; baseline check skipped in HOA-only mode"
    else:
        baseline = "; no baseline recorded yet (judge_trigger_evals.py --record)"

    hoa_count = len(visible_routable_hoa_skill_names(root=ROOT))
    print(f"PASS: {len(active_cases)} trigger cases valid "
          f"({hoa_count}/{hoa_count} visible HOA skills covered; "
          f"{len(catalog)} runtime catalog skills; {NO_MATCH!r} allowed in must_pick){baseline}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
