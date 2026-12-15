"""Non-destructive triage of unfettered-skills/ against curated and external catalogs."""

from __future__ import annotations

import ipaddress
import os
import re
import subprocess
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

from ..config import Endpoint
from ..decisions.client import evaluate_batch
from ..history.redact import redact_text

SCHEMA_VERSION = 1
BUCKETS = ("promote", "harvest-merge", "superseded")
SUPERSEDED_THRESHOLD = 0.50
HARVEST_THRESHOLD = 0.25
NOVEL_HEADINGS_PROTECT_RATIO = 0.55
NAME_SUPERSEDED_RATIO = 0.72
NAME_SUPERSEDED_MIN_OVERLAP = 0.42

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,4}\s+(.+?)\s*#*\s*$")
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9.!#$%&'*+/=?^_`{|}~@-])"
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*"
    r"\.[A-Za-z]{2,}(?![A-Za-z0-9_-])"
)
_HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9._-])"
    r"(?:"
    r"/(?:home|Users)/[^\\/\s\"'<>`]+(?:[\\/][^\\/\s\"'<>`]+)*"
    r"|"
    r"(?i:[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>`]+(?:[\\/][^\\/\s\"'<>`]+)*)"
    r")"
)
_PRE_REDACT_CRED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]+-----[\s\S]*?-----END [A-Z0-9 ]+-----"), "<REDACTED_PEM_BLOCK>"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[^\r\n]*"), "<REDACTED_PEM_BLOCK>"),
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1<REDACTED_BEARER>"),
    (
        re.compile(
            r"(?i)((?:(?<!\w)|['\"]|[A-Za-z0-9_-]*[_-])"
            r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)"
            r"['\"]?\s*[:=]\s*)"
            r"(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|`[^`\r\n]*`|[^\s,;)\]}\"'`<>]+)"
        ),
        r"\1<REDACTED_SECRET>",
    ),
)
_EXTRA_CRED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{20,}(?![A-Za-z0-9_-])"), "<REDACTED_TOKEN>"),
    (re.compile(r"(?<![A-Za-z0-9_-])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_-])"), "<REDACTED_AWS_KEY>"),
    (re.compile(r"(?<![A-Za-z0-9_-])(?:sk_live_|sk_test_)[A-Za-z0-9]{16,}(?![A-Za-z0-9_-])"), "<REDACTED_KEY>"),
    (re.compile(r"(?i)(https?://)[^/\s:@\"'<>]+:[^/\s@\"'<>]+@"), r"\1<REDACTED_CREDS>@"),
)
_IPV4_RE = re.compile(
    r"(?<![0-9A-Za-z_.-])((?:\d{1,3}\.){3}\d{1,3})(?::[0-9]{1,5})?(?![0-9A-Za-z_:-]|\.[0-9A-Za-z_])"
)
_IPV6_RE = re.compile(
    r"(?<![0-9A-Fa-f:.])(?:\[([0-9A-Fa-f:.]+(?:%[A-Za-z0-9_.-]+)?)\](?::[0-9]{1,5})?"
    r"|([0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*(?:%[A-Za-z0-9_.-]+)?))(?![0-9A-Fa-f:])"
)
_PRIVATE_IPV4_NETS = (
    ipaddress.ip_network((10 << 24, 8)),
    ipaddress.ip_network(((172 << 24) | (16 << 16), 12)),
    ipaddress.ip_network(((192 << 24) | (168 << 16), 16)),
)
_PRIVATE_IPV6_NETS = (
    ipaddress.ip_network((0xFC00 << 112, 7)),
    ipaddress.ip_network((0xFE80 << 112, 10)),
)
_SSH_HOST_RE = re.compile(
    r"(?<![A-Za-z0-9._-])(?:[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(?:\.local|\.internal|\.lan|\.home|\.corp)\b)"
)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "for",
        "from",
        "has",
        "have",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "more",
        "must",
        "no",
        "not",
        "of",
        "on",
        "one",
        "only",
        "or",
        "our",
        "out",
        "over",
        "per",
        "run",
        "set",
        "should",
        "skill",
        "skills",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "this",
        "to",
        "use",
        "used",
        "using",
        "via",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "without",
        "work",
        "you",
        "your",
    }
)

TRIAGE_QUESTIONS = [
    {
        "name": "triage_bucket",
        "type": "choice",
        "instructions": (
            "Classify this unfettered skill candidate against its closest curated and "
            "external catalog matches. Choose 'promote' for a genuinely net-new capability "
            "with low overlap, 'harvest-merge' when moderate/high overlap exists but novel "
            "sections or clauses are worth harvesting into an existing skill, or 'superseded' "
            "when an existing curated or external skill already covers the capability."
        ),
        "choices": [
            {
                "value": "promote",
                "description": "Net-new capability with low overlap against curated/external skills.",
            },
            {
                "value": "harvest-merge",
                "description": "Moderate/high overlap with existing skill, with novel clauses worth harvesting.",
            },
            {
                "value": "superseded",
                "description": "High overlap with an existing skill; candidate for owner-approved archival.",
            },
        ],
    }
]


@dataclass(frozen=True)
class SkillDoc:
    """Read-only extracted representation of a candidate or reference skill."""

    name: str
    source: str
    path: str
    description: str
    headings: tuple[str, ...]
    triggers: tuple[str, ...]
    related_skills: tuple[str, ...]
    lines: int
    size_bytes: int
    is_hermes_coupled: bool
    last_modified: str | None = None


def _extract_frontmatter_and_body(text: str) -> tuple[dict[str, Any], str]:
    cleaned = text[1:] if text.startswith("\ufeff") else text
    lines = cleaned.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return {}, cleaned
    for idx, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == "---":
            fm_text = "".join(lines[1:idx])
            body = "".join(lines[idx + 1 :])
            try:
                loaded = yaml.safe_load(fm_text)
            except yaml.YAMLError:
                loaded = {}
            return (loaded if isinstance(loaded, dict) else {}), body
    return {}, cleaned


def _extract_headings(body: str) -> tuple[str, ...]:
    headings: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in body.splitlines():
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not fence_char:
                fence_char, fence_len = marker[0], len(marker)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len:
                fence_char, fence_len = "", 0
                continue
        if fence_char:
            continue
        match = _HEADING_RE.match(line)
        if match:
            heading = match.group(1).strip()
            if heading:
                headings.append(heading)
    return tuple(headings)


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if isinstance(item, (str, int, float)) and str(item).strip()]
    return []


def _extract_triggers_and_related(frontmatter: dict[str, Any], body: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    triggers: list[str] = []
    related: list[str] = []
    triggers.extend(_as_str_list(frontmatter.get("triggers")))
    triggers.extend(_as_str_list(frontmatter.get("tags")))
    related.extend(_as_str_list(frontmatter.get("related_skills")))
    meta = frontmatter.get("metadata")
    if isinstance(meta, dict):
        triggers.extend(_as_str_list(meta.get("triggers")))
        triggers.extend(_as_str_list(meta.get("tags")))
        triggers.extend(_as_str_list(meta.get("areas")))
        hermes = meta.get("hermes")
        if isinstance(hermes, dict):
            triggers.extend(_as_str_list(hermes.get("tags")))
            triggers.extend(_as_str_list(hermes.get("triggers")))
            if isinstance(hermes.get("category"), str) and hermes["category"].strip():
                triggers.append(hermes["category"].strip())
            related.extend(_as_str_list(hermes.get("related_skills")))
    # Only fall back to brief body trigger bullets when frontmatter supplied no tags/triggers.
    if not triggers:
        in_trigger_section = False
        for line in body.splitlines():
            heading_match = _HEADING_RE.match(line)
            if heading_match:
                title = heading_match.group(1).lower()
                in_trigger_section = any(cue in title for cue in ("when to use", "trigger", "use when"))
                continue
            if in_trigger_section:
                stripped = line.strip()
                if stripped.startswith(("-", "*")) and len(stripped) > 2:
                    triggers.append(stripped[1:].strip()[:120])
                    if len(triggers) >= 4:
                        break
    return tuple(dict.fromkeys(triggers)), tuple(dict.fromkeys(related))


def _load_skill_doc(
    skill_md: Path,
    *,
    name: str,
    source: str,
    repo_root: Path,
    last_modified: str | None = None,
) -> SkillDoc:
    raw = skill_md.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    fm, body = _extract_frontmatter_and_body(text)
    raw_desc = fm.get("description")
    description = raw_desc.strip() if isinstance(raw_desc, str) else ""
    headings = _extract_headings(body)
    triggers, related = _extract_triggers_and_related(fm, body)
    rel_path = skill_md.relative_to(repo_root).as_posix()
    return SkillDoc(
        name=name,
        source=source,
        path=rel_path,
        description=description,
        headings=headings,
        triggers=triggers,
        related_skills=related,
        lines=len(text.splitlines()),
        size_bytes=len(raw),
        is_hermes_coupled=name.startswith("hermes-"),
        last_modified=last_modified,
    )


def _git_last_modified_map(repo_root: Path, subdir: str = "unfettered-skills") -> dict[str, str]:
    """Return candidate_name -> ISO date (YYYY-MM-DD) from a single read-only git log pass."""
    target = repo_root / subdir
    if not target.is_dir():
        return {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "log", "--format=__COMMIT__%cs", "--name-only", "--", subdir],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    dates: dict[str, str] = {}
    current_date: str | None = None
    prefix = f"{subdir}/"
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("__COMMIT__"):
            current_date = line[len("__COMMIT__") :]
            continue
        if current_date and line.startswith(prefix):
            parts = line[len(prefix) :].split("/")
            if len(parts) >= 2 and parts[0] not in dates:
                dates[parts[0]] = current_date
    return dates


def _is_within_dir(path: Path, root: Path) -> bool:
    try:
        return path.resolve(strict=True).is_relative_to(root)
    except OSError:
        return False


def _sanitize_for_model(text: str) -> str:
    """Scrub secrets, emails, home paths, private IPs, and host identifiers before model calls."""
    if not text:
        return ""
    out = text
    for pattern, repl in _PRE_REDACT_CRED_PATTERNS:
        out = pattern.sub(repl, out)
    out = redact_text(out)
    for pattern, repl in _EXTRA_CRED_PATTERNS:
        out = pattern.sub(repl, out)
    out = _HOME_PATH_RE.sub("<REDACTED_HOME_PATH>", out)
    out = _SSH_HOST_RE.sub("<REDACTED_HOST>", out)
    out = _EMAIL_RE.sub("<REDACTED_EMAIL>", out)

    def _scrub_private_ip(match: re.Match[str]) -> str:
        try:
            addr = ipaddress.ip_address(match.group(1))
        except ValueError:
            return match.group(0)
        if any(addr in net for net in _PRIVATE_IPV4_NETS):
            return "<REDACTED_PRIVATE_IP>"
        return match.group(0)

    out = _IPV4_RE.sub(_scrub_private_ip, out)

    def _scrub_private_ipv6(match: re.Match[str]) -> str:
        bracketed = match.group(1) is not None
        raw_addr = match.group(1) if bracketed else (match.group(2) or "")
        trailing_dot = ""
        if not bracketed and raw_addr.endswith("."):
            raw_addr = raw_addr[:-1]
            trailing_dot = "."
        host = raw_addr.split("%", 1)[0]
        if host.count(":") < 2:
            return match.group(0)
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            return match.group(0)
        if (
            isinstance(addr, ipaddress.IPv6Address)
            and (addr.is_private or addr.is_link_local)
            and any(addr in net for net in _PRIVATE_IPV6_NETS)
        ):
            return f"<REDACTED_PRIVATE_IP>{trailing_dot}"
        return match.group(0)

    out = _IPV6_RE.sub(_scrub_private_ipv6, out)
    return out


def load_unfettered_candidates(repo_root: Path) -> list[SkillDoc]:
    """Read-only scan of unfettered-skills/<name>/SKILL.md."""
    landing = repo_root / "unfettered-skills"
    if not landing.is_dir():
        return []
    resolved_root = repo_root.resolve()
    if not _is_within_dir(landing, resolved_root):
        return []
    resolved_landing = landing.resolve(strict=True)
    modified_dates = _git_last_modified_map(repo_root, "unfettered-skills")
    candidates: list[SkillDoc] = []
    for entry in sorted(landing.iterdir(), key=lambda p: p.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        if not _is_within_dir(entry, resolved_landing):
            continue
        skill_md = entry / "SKILL.md"
        if not skill_md.is_file():
            continue
        if not _is_within_dir(skill_md, resolved_landing):
            continue
        candidates.append(
            _load_skill_doc(
                skill_md,
                name=entry.name,
                source="unfettered",
                repo_root=repo_root,
                last_modified=modified_dates.get(entry.name),
            )
        )
    return candidates


def load_reference_catalog(repo_root: Path) -> tuple[list[SkillDoc], dict[str, int]]:
    """Read-only scan of curated skills/, hermes-skills/, and catalog/external-skills.yaml."""
    refs: list[SkillDoc] = []
    counts = {"curated_skills": 0, "curated_hermes": 0, "external_included": 0}

    skills_root = repo_root / "skills"
    if skills_root.is_dir():
        for category in sorted(p for p in skills_root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            for pkg in sorted(p for p in category.iterdir() if p.is_dir() and not p.name.startswith(".")):
                skill_md = pkg / "SKILL.md"
                if skill_md.is_file():
                    refs.append(
                        _load_skill_doc(skill_md, name=pkg.name, source="curated-skill", repo_root=repo_root)
                    )
                    counts["curated_skills"] += 1

    hermes_root = repo_root / "hermes-skills"
    if hermes_root.is_dir():
        for pkg in sorted(p for p in hermes_root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            skill_md = pkg / "SKILL.md"
            if skill_md.is_file():
                refs.append(
                    _load_skill_doc(skill_md, name=pkg.name, source="curated-hermes", repo_root=repo_root)
                )
                counts["curated_hermes"] += 1

    manifest_path = repo_root / "catalog" / "external-skills.yaml"
    if manifest_path.is_file():
        try:
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ValueError(f"cannot read {manifest_path}: {exc}") from exc
        sources = manifest.get("sources") if isinstance(manifest, dict) else {}
        if isinstance(sources, dict):
            for src_name, spec in sorted(sources.items()):
                if not isinstance(spec, dict):
                    continue
                include_map = spec.get("include") or {}
                if not isinstance(include_map, dict):
                    continue
                submodule = str(spec.get("submodule") or "")
                skill_root = str(spec.get("skill_root") or "skills")
                for rel_skill, reason in sorted(include_map.items()):
                    leaf = Path(str(rel_skill)).name
                    reason_text = str(reason).strip() if isinstance(reason, str) else ""
                    local_md = repo_root / submodule / skill_root / str(rel_skill) / "SKILL.md" if submodule else None
                    if local_md is not None and local_md.is_file():
                        doc = _load_skill_doc(
                            local_md,
                            name=leaf,
                            source=f"external:{src_name}",
                            repo_root=repo_root,
                        )
                        if not doc.description and reason_text:
                            doc = SkillDoc(
                                **{**doc.__dict__, "description": reason_text},
                            )
                        refs.append(doc)
                    else:
                        refs.append(
                            SkillDoc(
                                name=leaf,
                                source=f"external:{src_name}",
                                path=f"{submodule}/{skill_root}/{rel_skill}" if submodule else f"external:{src_name}/{rel_skill}",
                                description=reason_text,
                                headings=(),
                                triggers=(),
                                related_skills=(),
                                lines=0,
                                size_bytes=len(reason_text.encode("utf-8")),
                                is_hermes_coupled=False,
                                last_modified=None,
                            )
                        )
                    counts["external_included"] += 1

    return refs, counts


def _normalize_token(tok: str) -> str:
    if len(tok) >= 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def _tokenize(text: str) -> set[str]:
    result: set[str] = set()
    for raw in _TOKEN_RE.findall(text.lower()):
        if len(raw) < 2 or raw in _STOPWORDS:
            continue
        norm = _normalize_token(raw)
        if len(norm) >= 2 and norm not in _STOPWORDS:
            result.add(norm)
    return result


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _containment(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _bare_name(name: str) -> str:
    stripped = name.lower()
    for prefix in ("hermes-", "hoa-", "ce-", "gdd-"):
        if stripped.startswith(prefix) and len(stripped) > len(prefix):
            return stripped[len(prefix) :]
    return stripped


def _name_similarity(cand_name: str, ref_name: str) -> float:
    left_bare, right_bare = _bare_name(cand_name), _bare_name(ref_name)
    left_tokens = {_normalize_token(t) for t in re.split(r"[-_]+", left_bare) if t}
    right_tokens = {_normalize_token(t) for t in re.split(r"[-_]+", right_bare) if t}
    tok_jac = _jaccard(left_tokens, right_tokens)
    tok_contain = _containment(left_tokens, right_tokens)
    seq_ratio = SequenceMatcher(None, left_bare, right_bare).ratio()
    return round(max(tok_jac, 0.45 * tok_jac + 0.25 * tok_contain + 0.30 * seq_ratio), 4)


def _summary_tokens(doc: SkillDoc) -> set[str]:
    parts = [doc.name.replace("-", " "), doc.description, *doc.triggers]
    return _tokenize(" ".join(parts))


def _heading_tokens(doc: SkillDoc) -> set[str]:
    return _tokenize(" ".join(doc.headings))


def _score_pair(cand: SkillDoc, ref: SkillDoc) -> dict[str, Any]:
    name_sim = _name_similarity(cand.name, ref.name)
    cand_kw = _summary_tokens(cand)
    ref_kw = _summary_tokens(ref)
    kw_jac = round(_jaccard(cand_kw, ref_kw), 4)
    contain = round(_containment(cand_kw, ref_kw), 4)
    cand_hd = _heading_tokens(cand)
    ref_hd = _heading_tokens(ref)
    hd_jac = round(_jaccard(cand_hd, ref_hd), 4) if ref_hd else 0.0
    related_hit = 1.0 if ref.name in cand.related_skills else 0.0
    if ref_hd:
        raw_score = 0.28 * name_sim + 0.30 * kw_jac + 0.27 * contain + 0.15 * hd_jac + 0.18 * related_hit
    else:
        raw_score = 0.32 * name_sim + 0.33 * kw_jac + 0.35 * contain + 0.18 * related_hit
    overlap = round(min(1.0, raw_score), 4)
    return {
        "name": ref.name,
        "source": ref.source,
        "path": ref.path,
        "overlap_score": overlap,
        "name_similarity": name_sim,
        "keyword_jaccard": kw_jac,
        "heading_jaccard": hd_jac,
        "containment": contain,
    }


def _classify_deterministic(
    cand: SkillDoc,
    top_matches: list[dict[str, Any]],
    refs_by_key: dict[tuple[str, str], SkillDoc],
) -> tuple[str, float, str]:
    if not top_matches:
        return "promote", 1.0, "No curated or external reference catalog entries to compare against."
    best = top_matches[0]
    best_ref = refs_by_key[(best["source"], best["name"])]
    cand_hd = _heading_tokens(cand)
    ref_surface = _heading_tokens(best_ref) | _summary_tokens(best_ref)
    novel_ratio = round(len(cand_hd - ref_surface) / len(cand_hd), 4) if cand_hd else 0.0
    score = best["overlap_score"]
    name_sim = best["name_similarity"]
    if (score >= SUPERSEDED_THRESHOLD and novel_ratio < NOVEL_HEADINGS_PROTECT_RATIO) or (
        score >= NAME_SUPERSEDED_MIN_OVERLAP and name_sim >= NAME_SUPERSEDED_RATIO
    ):
        rationale = (
            f"High overlap ({score:.2f}) with {best['name']} ({best['source']}); "
            f"novel headings ratio {novel_ratio:.2f}; candidate for owner-approved archival."
        )
        return "superseded", novel_ratio, rationale
    if score >= HARVEST_THRESHOLD:
        rationale = (
            f"Moderate/high overlap ({score:.2f}) with {best['name']} ({best['source']}) "
            f"with novel headings ratio {novel_ratio:.2f}; inspect for clauses to harvest-merge."
        )
        return "harvest-merge", novel_ratio, rationale
    rationale = (
        f"Low overlap (top {score:.2f} vs {best['name']} in {best['source']}); "
        f"appears net-new for port review."
    )
    return "promote", novel_ratio, rationale


def triage_unfettered(
    repo_root: Path,
    *,
    top_matches_limit: int = 3,
    endpoint: Endpoint | None = None,
) -> dict[str, Any]:
    """Run read-only triage across unfettered-skills/ and return structured report dict."""
    if top_matches_limit < 1:
        raise ValueError("--top-matches must be a positive integer")
    resolved_root = repo_root.resolve()
    candidates = load_unfettered_candidates(resolved_root)
    refs, ref_counts = load_reference_catalog(resolved_root)
    refs_by_key = {(ref.source, ref.name): ref for ref in refs}

    entries: list[dict[str, Any]] = []
    for cand in candidates:
        scored = [_score_pair(cand, ref) for ref in refs]
        scored.sort(key=lambda m: (-m["overlap_score"], -m["keyword_jaccard"], m["source"], m["name"]))
        top = scored[:top_matches_limit]
        det_bucket, novel_ratio, rationale = _classify_deterministic(cand, top, refs_by_key)
        entries.append(
            {
                "name": cand.name,
                "path": cand.path,
                "bucket": det_bucket,
                "deterministic_bucket": det_bucket,
                "rationale": rationale,
                "signals": {
                    "lines": cand.lines,
                    "bytes": cand.size_bytes,
                    "is_hermes_coupled": cand.is_hermes_coupled,
                    "last_modified": cand.last_modified,
                    "heading_count": len(cand.headings),
                    "novel_headings_ratio": novel_ratio,
                    "top_overlap_score": top[0]["overlap_score"] if top else 0.0,
                },
                "top_matches": top,
            }
        )

    mode = "deterministic"
    if endpoint is not None and entries:
        mode = "decision-model"
        candidates_by_name = {c.name: c for c in candidates}
        states = []
        for entry in entries:
            cand = candidates_by_name[entry["name"]]
            states.append(
                {
                    "candidate": {
                        "name": _sanitize_for_model(entry["name"]),
                        "description": _sanitize_for_model(cand.description),
                        "headings": [_sanitize_for_model(h) for h in cand.headings[:12]],
                        "signals": entry["signals"],
                    },
                    "deterministic_bucket": entry["deterministic_bucket"],
                    "top_matches": [
                        {
                            **match,
                            "name": _sanitize_for_model(match["name"]),
                            "source": _sanitize_for_model(match["source"]),
                            "path": _sanitize_for_model(match["path"]),
                        }
                        for match in entry["top_matches"]
                    ],
                }
            )
        results = evaluate_batch(
            endpoint.base_url,
            endpoint.model,
            TRIAGE_QUESTIONS,
            states,
            workers=endpoint.workers,
            max_rps=endpoint.max_rps,
            **endpoint.request_options(),
        )
        for entry, result in zip(entries, results, strict=True):
            if result.get("ok"):
                answer = result["answers"].get("triage_bucket", {})
                choice = answer.get("value")
                if answer.get("type") != "refusal" and choice in BUCKETS:
                    entry["bucket"] = choice
                    confidence = answer.get("confidence")
                    entry["decision_model"] = {
                        "bucket": choice,
                        "confidence": confidence,
                        "probabilities": answer.get("probabilities"),
                        "model": result.get("model"),
                        "api": result.get("api"),
                    }
                    if choice != entry["deterministic_bucket"]:
                        model_label = result.get("model") or endpoint.model
                        conf_note = (
                            f", confidence={confidence:.2f}"
                            if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
                            else ""
                        )
                        entry["rationale"] = (
                            f"decision-model override ({model_label}{conf_note}): "
                            f"{entry['deterministic_bucket']} -> {choice} "
                            f"(deterministic baseline: {entry['rationale']})"
                        )
                else:
                    entry["decision_model"] = {
                        "error": "model_refusal" if answer.get("type") == "refusal" else f"invalid choice {choice!r}",
                        "model": result.get("model"),
                        "api": result.get("api"),
                    }
            else:
                entry["decision_model"] = {"error": result.get("error") or "request_failed"}

    bucket_counts = {bucket: sum(1 for item in entries if item["bucket"] == bucket) for bucket in BUCKETS}
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "read_only": True,
        "summary": {
            "total_candidates": len(entries),
            "reference_counts": ref_counts,
            "buckets": bucket_counts,
        },
        "candidates": entries,
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render a concise owner-actionable Markdown triage report."""
    summary = report["summary"]
    refs = summary["reference_counts"]
    buckets = summary["buckets"]
    lines = [
        "# Unfettered Skills Triage Report",
        "",
        f"- Mode: `{report['mode']}` (strictly read-only; no files in `unfettered-skills/` modified or deleted)",
        f"- Candidates scanned: **{summary['total_candidates']}**",
        (
            f"- Reference catalog: **{refs['curated_skills']}** curated skills, "
            f"**{refs['curated_hermes']}** curated hermes-skills, "
            f"**{refs['external_included']}** included external skills"
        ),
        "",
        "## Bucket Summary",
        "",
        "| Bucket | Count | Owner Action |",
        "|---|---:|---|",
        f"| `promote` | {buckets['promote']} | Net-new candidate; review for `hoa-skill-port` promotion |",
        f"| `harvest-merge` | {buckets['harvest-merge']} | Moderate/high overlap; inspect novel sections for harvest |",
        f"| `superseded` | {buckets['superseded']} | Covered by existing skill; candidate for owner-approved archival |",
    ]

    for bucket in BUCKETS:
        rows = [item for item in report["candidates"] if item["bucket"] == bucket]
        lines.extend(["", f"## `{bucket}` ({len(rows)})", ""])
        if not rows:
            lines.append("_None._")
            continue
        lines.extend(
            [
                "| Candidate | Target Tier | Lines | Last Modified | Top Match | Overlap | Rationale |",
                "|---|---|---:|---|---|---:|---|",
            ]
        )
        for item in rows:
            sig = item["signals"]
            tier = "hermes-skills/" if sig["is_hermes_coupled"] else "skills/"
            modified = sig["last_modified"] or "n/a"
            top = item["top_matches"][0] if item["top_matches"] else None
            match_col = f"`{top['name']}` ({top['source']})" if top else "none"
            score_col = f"{sig['top_overlap_score']:.2f}"
            rationale = item["rationale"].replace("|", "/")
            lines.append(
                f"| `{item['name']}` | `{tier}` | {sig['lines']} | {modified} | {match_col} | {score_col} | {rationale} |"
            )

    lines.append("")
    return "\n".join(lines)
