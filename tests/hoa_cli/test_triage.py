"""Offline tests for `hoa triage unfettered` (strictly read-only candidate triage)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hoa_cli.cli import main
from hoa_cli.triage.unfettered import (
    BUCKETS,
    SCHEMA_VERSION,
    render_markdown,
    triage_unfettered,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    snap: dict[str, tuple[str, int]] = {}
    if not root.exists():
        return snap
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snap[rel] = (digest, path.stat().st_mtime_ns)
        else:
            snap[rel + "/"] = ("DIR", 0)
    return snap


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class _DecisionStubHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, body))
        state = json.loads(body["input"])
        name = state["candidate"]["name"]
        if name == "refuse-candidate":
            reply = {
                "model": "stub-decider",
                "answers": [{"type": "refusal", "name": "triage_bucket"}],
            }
        else:
            choice = (
                "harvest-merge" if name == "brand-new-quantum-widget" else "superseded"
            )
            reply = {
                "model": "stub-decider",
                "answers": [
                    {
                        "name": "triage_bucket",
                        "type": "choice",
                        "choice": choice,
                        "confidence": 0.91,
                        "probabilities": [{"value": choice, "probability": 0.91}],
                    }
                ],
            }
        raw = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TriageUnfetteredTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self._build_fixture_repo(self.repo)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                (
                    "HOA_",
                    "OPENAI_API_KEY",
                    "GEMINI_API_KEY",
                    "GOOGLE_API_KEY",
                    "TYPESAFE_API_KEY",
                )
            )
        }
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    **env,
                    "XDG_CONFIG_HOME": str(self.tmp / "xdg"),
                    "HOA_TRIAGE_MAX_RPS": "0",
                },
                clear=True,
            )
        )

    def _build_fixture_repo(self, repo: Path) -> None:
        _write(
            repo / "skills" / "engineering" / "package-release-audit" / "SKILL.md",
            (
                "---\n"
                "name: package-release-audit\n"
                "description: Cut versioned npm package releases, verify changelog tags, and check registry serving.\n"
                "---\n"
                "# Package Release Audit\n"
                "## Pre-release Checklist\n"
                "## Registry Verification\n"
            ),
        )
        _write(
            repo / "hermes-skills" / "hermes-models" / "SKILL.md",
            (
                "---\n"
                "name: hermes-models\n"
                "description: Configure Hermes model providers, relay endpoints, API keys, and routing pins.\n"
                "---\n"
                "# Hermes Models\n"
                "## Provider Configuration\n"
                "## Route Verification\n"
            ),
        )
        _write(
            repo / "catalog" / "external-skills.yaml",
            (
                "schema_version: 1\n"
                "sources:\n"
                "  ce:\n"
                "    repo: example/ce\n"
                "    branch: main\n"
                "    submodule: ref/ce\n"
                "    skill_root: skills\n"
                "    install_source: example/ce\n"
                "    include:\n"
                "      ce-code-review: 'Structured multi-lens code review before shipping.'\n"
                "  checked:\n"
                "    repo: example/checked\n"
                "    branch: main\n"
                "    submodule: ref/checked\n"
                "    skill_root: skills\n"
                "    install_source: example/checked\n"
                "    include:\n"
                "      grilling: 'Relentless pre-build interview to stress-test plans.'\n"
            ),
        )
        _write(
            repo / "ref" / "checked" / "skills" / "grilling" / "SKILL.md",
            (
                "---\n"
                "name: grilling\n"
                "description: Relentless pre-build interview to stress-test plans and surface hidden edge cases.\n"
                "---\n"
                "# Grilling\n"
                "## Interview Loop\n"
            ),
        )
        # 1. Superseded: nearly identical to curated package-release-audit (same headings & description).
        _write(
            repo / "unfettered-skills" / "release-audit-dup" / "SKILL.md",
            (
                "---\n"
                "name: release-audit-dup\n"
                "description: Cut versioned npm package releases, verify changelog tags, and check registry serving.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [package, release, npm, changelog, registry]\n"
                "    related_skills: [package-release-audit]\n"
                "---\n"
                "# Package Release Audit\n"
                "## Pre-release Checklist\n"
                "## Registry Verification\n"
            ),
        )
        # 2. Harvest-merge: overlaps hermes-models but adds several novel headings.
        _write(
            repo / "unfettered-skills" / "hermes-model-relay-failover" / "SKILL.md",
            (
                "---\n"
                "name: hermes-model-relay-failover\n"
                "description: Configure Hermes model providers and relay endpoints with automatic circuit breakers.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [hermes, models, relay, providers, failover]\n"
                "    related_skills: [hermes-models]\n"
                "---\n"
                "# Hermes Model Relay Failover\n"
                "## Provider Configuration\n"
                "## Circuit Breaker Cooldown Policy\n"
                "## Synthetic Canary Probing\n"
                "## Rollback Telemetry Matrix\n"
            ),
        )
        # 3. Promote: genuinely net-new domain with zero overlap.
        _write(
            repo / "unfettered-skills" / "brand-new-quantum-widget" / "SKILL.md",
            (
                "---\n"
                "name: brand-new-quantum-widget\n"
                "description: Calibrate superconducting cryogenic qubits and measure decoherence spectra.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [cryogenics, qubits, spectroscopy]\n"
                "---\n"
                "# Cryogenic Qubit Calibration\n"
                "## Thermal Baseline\n"
                "## Pulse Shaping\n"
            ),
        )
        # 4. External overlap: matches manifest-only ce-code-review.
        _write(
            repo / "unfettered-skills" / "code-review-duplicate" / "SKILL.md",
            (
                "---\n"
                "name: code-review-duplicate\n"
                "description: Structured multi-lens code review before shipping changes.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [code, review, shipping, multi-lens]\n"
                "---\n"
                "# Code Review\n"
                "## Multi-lens Checklist\n"
            ),
        )

    def _invoke(self, *args: str, expected_rc: int = 0) -> tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main([str(a) for a in args])
        self.assertEqual(rc, expected_rc, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_deterministic_classification_schema_and_read_only_guarantee(self) -> None:
        landing = self.repo / "unfettered-skills"
        before = _snapshot_tree(landing)

        out_file = self.tmp / "reports" / "triage.json"
        stdout_a, _ = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--format",
            "json",
            "--out",
            str(out_file),
        )
        stdout_b, _ = self._invoke(
            "triage", "unfettered", "--repo", str(self.repo), "--format", "json"
        )

        # Strict determinism and exact file-to-stdout parity.
        self.assertEqual(stdout_a, stdout_b)
        self.assertEqual(out_file.read_text(encoding="utf-8"), stdout_a)
        # Zero filesystem mutations to unfettered-skills/.
        self.assertEqual(_snapshot_tree(landing), before)

        payload = json.loads(stdout_a)
        self.assertEqual(
            set(payload),
            {
                "schema_version",
                "mode",
                "read_only",
                "summary",
                "duplicate_clusters",
                "candidates",
            },
        )
        self.assertEqual(payload["schema_version"], SCHEMA_VERSION)
        self.assertEqual(payload["mode"], "deterministic")
        self.assertIs(payload["read_only"], True)

        summary = payload["summary"]
        self.assertEqual(summary["total_candidates"], 4)
        self.assertEqual(summary["duplicate_cluster_count"], 0)
        self.assertEqual(summary["harvest_check_count"], 0)
        self.assertEqual(payload["duplicate_clusters"], [])
        self.assertEqual(
            summary["reference_counts"],
            {"curated_skills": 1, "curated_hermes": 1, "external_included": 2},
        )
        self.assertEqual(set(summary["buckets"]), set(BUCKETS))
        self.assertEqual(sum(summary["buckets"].values()), 4)

        by_name = {row["name"]: row for row in payload["candidates"]}
        self.assertEqual(by_name["brand-new-quantum-widget"]["bucket"], "promote")
        self.assertEqual(
            by_name["hermes-model-relay-failover"]["bucket"], "harvest-merge"
        )
        self.assertEqual(by_name["release-audit-dup"]["bucket"], "superseded")
        self.assertEqual(by_name["code-review-duplicate"]["bucket"], "superseded")
        self.assertEqual(
            by_name["code-review-duplicate"]["top_matches"][0]["name"], "ce-code-review"
        )
        self.assertEqual(
            by_name["code-review-duplicate"]["top_matches"][0]["source"], "external:ce"
        )
        self.assertTrue(
            by_name["hermes-model-relay-failover"]["signals"]["is_hermes_coupled"]
        )
        self.assertFalse(
            by_name["brand-new-quantum-widget"]["signals"]["is_hermes_coupled"]
        )

        expected_candidate_keys = {
            "name",
            "path",
            "bucket",
            "deterministic_bucket",
            "rationale",
            "signals",
            "top_matches",
            "candidate_overlaps",
        }
        expected_signal_keys = {
            "lines",
            "bytes",
            "is_hermes_coupled",
            "last_modified",
            "heading_count",
            "novel_headings_ratio",
            "top_overlap_score",
            "harvest_check_required",
        }
        expected_match_keys = {
            "name",
            "source",
            "path",
            "overlap_score",
            "name_similarity",
            "keyword_jaccard",
            "heading_jaccard",
            "containment",
        }
        for row in payload["candidates"]:
            self.assertEqual(set(row), expected_candidate_keys)
            self.assertEqual(set(row["signals"]), expected_signal_keys)
            self.assertLessEqual(len(row["top_matches"]), 3)
            for match in row["top_matches"]:
                self.assertEqual(set(match), expected_match_keys)

    def test_markdown_output_and_out_guard_against_unfettered_writes(self) -> None:
        landing = self.repo / "unfettered-skills"
        before = _snapshot_tree(landing)

        md_out = self.tmp / "triage.md"
        stdout, _ = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--format",
            "markdown",
            "--out",
            str(md_out),
        )
        self.assertIn("# Unfettered Skills Triage Report", stdout)
        self.assertIn("`promote`", stdout)
        self.assertIn("`harvest-merge`", stdout)
        self.assertIn("`superseded`", stdout)
        self.assertIn("`brand-new-quantum-widget`", stdout)
        self.assertEqual(md_out.read_text(encoding="utf-8"), stdout)

        # Writing --out inside unfettered-skills/ must fail closed.
        _, err = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--out",
            str(landing / "report.md"),
            expected_rc=2,
        )
        self.assertIn("must not write inside unfettered-skills/", err)
        self.assertEqual(_snapshot_tree(landing), before)

    def test_out_guard_rejects_final_component_symlink_inside_unfettered(self) -> None:
        landing = self.repo / "unfettered-skills"
        outside_target = _write(self.tmp / "outside-target.md", "keep-me\n")
        link_inside = landing / "escape-out.md"
        try:
            link_inside.symlink_to(outside_target)
        except OSError as exc:
            self.skipTest(f"symlinks unavailable in this environment: {exc}")

        _, err = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--out",
            str(link_inside),
            expected_rc=2,
        )
        self.assertIn("must not write inside unfettered-skills/", err)
        self.assertTrue(link_inside.is_symlink())
        self.assertEqual(outside_target.read_text(encoding="utf-8"), "keep-me\n")

        # Conversely, a final-component symlink outside unfettered-skills/ pointing inside
        # is atomically replaced in its own parent directory without mutating the target inside.
        inside_file = landing / "brand-new-quantum-widget" / "SKILL.md"
        inside_before = inside_file.read_bytes()
        outside_link = self.tmp / "link-to-inside.md"
        outside_link.symlink_to(inside_file)
        stdout, _ = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--format",
            "markdown",
            "--out",
            str(outside_link),
        )
        self.assertFalse(outside_link.is_symlink())
        self.assertEqual(outside_link.read_text(encoding="utf-8"), stdout)
        self.assertEqual(inside_file.read_bytes(), inside_before)

    def test_escaping_candidate_symlinks_are_skipped(self) -> None:
        landing = self.repo / "unfettered-skills"
        outside_dir = self.tmp / "outside-candidate"
        _write(
            outside_dir / "SKILL.md",
            "---\nname: outside-candidate\ndescription: Secret outside repo.\n---\n# Secret\n",
        )
        outside_skill_md = _write(
            self.tmp / "outside-file" / "SKILL.md",
            "---\nname: escape-skill-file\ndescription: Escaping SKILL.md symlink.\n---\n# Escape\n",
        )
        escape_dir = landing / "escape-dir"
        escape_file_dir = landing / "escape-file"
        escape_file_dir.mkdir(parents=True)
        escape_file = escape_file_dir / "SKILL.md"
        try:
            escape_dir.symlink_to(outside_dir, target_is_directory=True)
            escape_file.symlink_to(outside_skill_md)
        except OSError as exc:
            self.skipTest(f"symlinks unavailable in this environment: {exc}")

        report = triage_unfettered(self.repo, top_matches_limit=3)
        names = {row["name"] for row in report["candidates"]}
        self.assertNotIn("escape-dir", names)
        self.assertNotIn("escape-file", names)
        self.assertEqual(report["summary"]["total_candidates"], 4)

    def test_optional_decision_model_delegation_and_refusal_fallback(self) -> None:
        _write(
            self.repo / "unfettered-skills" / "refuse-candidate" / "SKILL.md",
            "---\nname: refuse-candidate\ndescription: Distinct robotics telemetry calibration.\n---\n# Telemetry\n",
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), _DecisionStubHandler)
        server.requests = []
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        self.addCleanup(
            lambda: (server.shutdown(), server.server_close(), thread.join(timeout=5))
        )

        # Unconfigured --use-decision-model exits 2 cleanly.
        _, err = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--use-decision-model",
            expected_rc=2,
        )
        self.assertIn("HOA_TRIAGE_BASE_URL", err)

        stdout, _ = self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--format",
            "json",
            "--use-decision-model",
            "--base-url",
            f"http://127.0.0.1:{server.server_port}/v1",
            "--model",
            "stub-decider",
        )
        payload = json.loads(stdout)
        self.assertEqual(payload["mode"], "decision-model")
        self.assertEqual(len(server.requests), 5)
        by_name = {row["name"]: row for row in payload["candidates"]}
        # Stub overrode brand-new-quantum-widget -> harvest-merge while preserving deterministic_bucket.
        self.assertEqual(
            by_name["brand-new-quantum-widget"]["deterministic_bucket"], "promote"
        )
        self.assertEqual(by_name["brand-new-quantum-widget"]["bucket"], "harvest-merge")
        self.assertEqual(
            by_name["brand-new-quantum-widget"]["decision_model"]["bucket"],
            "harvest-merge",
        )
        override_rationale = by_name["brand-new-quantum-widget"]["rationale"]
        self.assertIn(
            "decision-model override (stub-decider, confidence=0.91): promote -> harvest-merge",
            override_rationale,
        )
        self.assertIn("deterministic baseline:", override_rationale)
        # Non-overridden candidate keeps its deterministic rationale without override prefix.
        self.assertNotIn(
            "decision-model override", by_name["release-audit-dup"]["rationale"]
        )
        # Rendered Markdown surfaces the override rationale under the overridden bucket.
        rendered = render_markdown(payload)
        self.assertIn(
            "decision-model override (stub-decider, confidence=0.91): promote -> harvest-merge",
            rendered,
        )
        # Refusal falls back cleanly to deterministic_bucket and records the refusal honestly.
        self.assertEqual(
            by_name["refuse-candidate"]["bucket"],
            by_name["refuse-candidate"]["deterministic_bucket"],
        )
        self.assertEqual(
            by_name["refuse-candidate"]["decision_model"]["error"], "model_refusal"
        )

    def test_decision_model_redacts_secrets_before_sending_candidate_signals(
        self,
    ) -> None:
        gh_token = "gh" + "p_" + ("a1b2c3d4e5" * 3)
        sk_token = "sk-" + "proj" + ("1234567890" * 3)
        bearer_token = "abc+" + "def/" + "ghi=="
        raw_secret = "example" + "secretvalue123456"
        email_addr = "operator.person@" + "private-domain.org"
        unix_home = "/home/" + "alice/projects/secret-app"
        win_home = r"C:\Users\bob\Documents\private.txt"
        private_ip = "192." + "168.42.17:8080"
        sentence_ipv4 = "10." + "0.0.1."
        ipv6_ula = "fd12:" + "3456::1"
        ipv6_mixed_bracketed = "fd12:3456:789a:bcde:1234:5678:192.0.2.1"
        ipv6_mixed_sentence = "fd12:3456::192.0.2.2"
        ipv6_link_local = "fe80:" + ":1%eth0"
        pem_block = (
            "-----BEGIN " + "PRIVATE KEY-----\n"
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n"
            "-----END " + "PRIVATE KEY-----"
        )
        plain_pw_eq = "s3cr3t!@#" + "pass"
        plain_pw_colon = "colon" + "pass99"
        json_pw = "my-json-" + "secret"
        yaml_pw = "my-yaml-" + "secret"
        _write(
            self.repo / "unfettered-skills" / "leaky-candidate" / "SKILL.md",
            (
                "---\n"
                "name: leaky-candidate\n"
                "description: |\n"
                f"  Deploy using {gh_token}, contact {email_addr}, and Authorization: Bearer {bearer_token}.\n"
                f"  Connect to {sentence_ipv4} Also try {ipv6_ula}, [{ipv6_mixed_bracketed}]:443, "
                f"{ipv6_mixed_sentence}. and [{ipv6_link_local}]:8443.\n"
                f"  password={plain_pw_eq} password: {plain_pw_colon} "
                f'{{"password": "{json_pw}"}} \'password\': {yaml_pw}\n'
                + "\n".join(f"  {line}" for line in pem_block.splitlines())
                + "\n"
                "---\n"
                f"# Setup with {sk_token}\n"
                f"## Configure api_key={raw_secret}\n"
                f"## Local unix path {unix_home}\n"
                f"## Local win path {win_home}\n"
                f"## Relay host {private_ip}\n"
            ),
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), _DecisionStubHandler)
        server.requests = []
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        self.addCleanup(
            lambda: (server.shutdown(), server.server_close(), thread.join(timeout=5))
        )

        self._invoke(
            "triage",
            "unfettered",
            "--repo",
            str(self.repo),
            "--format",
            "json",
            "--use-decision-model",
            "--base-url",
            f"http://127.0.0.1:{server.server_port}/v1",
            "--model",
            "stub-decider",
        )
        leaky_payloads = [
            body["input"]
            for _path, body in server.requests
            if json.loads(body["input"])["candidate"]["name"] == "leaky-candidate"
        ]
        self.assertEqual(len(leaky_payloads), 1)
        sent = leaky_payloads[0]
        for secret in (
            gh_token,
            sk_token,
            bearer_token,
            "def/ghi==",
            "ghi==",
            raw_secret,
            email_addr,
            unix_home,
            win_home,
            "192.168.42.17",
            "10.0.0.1",
            ipv6_ula,
            ipv6_mixed_bracketed,
            "192.0.2.1",
            ipv6_mixed_sentence,
            "192.0.2.2",
            "fe80::1",
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC",
            "BEGIN PRIVATE KEY",
            plain_pw_eq,
            "!@#pass",
            plain_pw_colon,
            json_pw,
            yaml_pw,
        ):
            self.assertNotIn(secret, sent)
        self.assertNotIn("alice", sent)
        self.assertNotIn("bob", sent)
        self.assertIn("<REDACTED_GH_TOKEN>", sent)
        self.assertIn("<REDACTED_BEARER>", sent)
        self.assertIn("<REDACTED_SK>", sent)
        self.assertIn("<REDACTED_SECRET>", sent)
        self.assertIn("<REDACTED_EMAIL>", sent)
        self.assertIn("<REDACTED_HOME_PATH>", sent)
        self.assertIn("<REDACTED_PRIVATE_IP>", sent)
        self.assertIn("<REDACTED_PEM_BLOCK>", sent)
        self.assertIn("Connect to <REDACTED_PRIVATE_IP>.", sent)

    def test_real_repo_read_only_smoke(self) -> None:
        report = triage_unfettered(REPO_ROOT, top_matches_limit=3)
        self.assertEqual(report["schema_version"], SCHEMA_VERSION)
        self.assertEqual(report["mode"], "deterministic")
        self.assertIs(report["read_only"], True)
        self.assertGreaterEqual(report["summary"]["total_candidates"], 0)
        self.assertEqual(
            report["summary"]["total_candidates"], len(report["candidates"])
        )
        self.assertEqual(
            sum(report["summary"]["buckets"].values()),
            report["summary"]["total_candidates"],
        )
        self.assertGreater(report["summary"]["reference_counts"]["curated_skills"], 0)
        self.assertGreater(
            report["summary"]["reference_counts"]["external_included"], 0
        )
        self.assertEqual(
            report["summary"]["duplicate_cluster_count"],
            len(report["duplicate_clusters"]),
        )
        for item in report["candidates"]:
            self.assertIn(item["bucket"], BUCKETS)
            self.assertIn(item["deterministic_bucket"], BUCKETS)
            self.assertIn("harvest_check_required", item["signals"])
            self.assertIn("candidate_overlaps", item)

    def test_candidate_vs_candidate_dedup_clusters_json_and_markdown(self) -> None:
        _write(
            self.repo / "unfettered-skills" / "bounded-candidate-landing" / "SKILL.md",
            (
                "---\n"
                "name: bounded-candidate-landing\n"
                "description: Land an accepted candidate patch safely with lease, verification, and receipt.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [landing, patch, lease, verify, receipt]\n"
                "---\n"
                "# Bounded candidate landing\n"
                "## Pre-apply gate\n"
                "## Lease the exact paths\n"
                "## Apply and read back\n"
                "## Commit and push\n"
            ),
        )
        _write(
            self.repo / "unfettered-skills" / "nrs-bounded-landing" / "SKILL.md",
            (
                "---\n"
                "name: nrs-bounded-landing\n"
                "description: Land an accepted candidate patch into repo with lease, verification, and commit receipt.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [landing, patch, lease, verify, commit]\n"
                "---\n"
                "# Bounded landing of an accepted candidate\n"
                "## Pre-apply gate\n"
                "## Lease the exact paths\n"
                "## Apply and read back\n"
                "## Commit and push\n"
            ),
        )
        report = triage_unfettered(self.repo, top_matches_limit=3)
        self.assertEqual(report["summary"]["duplicate_cluster_count"], 1)
        cluster = report["duplicate_clusters"][0]
        self.assertEqual(
            cluster["members"], ["bounded-candidate-landing", "nrs-bounded-landing"]
        )
        self.assertGreaterEqual(cluster["max_overlap_score"], 0.32)
        self.assertEqual(len(cluster["pairs"]), 1)
        self.assertEqual(cluster["pairs"][0]["left"], "bounded-candidate-landing")
        self.assertEqual(cluster["pairs"][0]["right"], "nrs-bounded-landing")

        by_name = {row["name"]: row for row in report["candidates"]}
        self.assertEqual(
            by_name["bounded-candidate-landing"]["candidate_overlaps"][0]["name"],
            "nrs-bounded-landing",
        )
        self.assertEqual(
            by_name["nrs-bounded-landing"]["candidate_overlaps"][0]["name"],
            "bounded-candidate-landing",
        )
        self.assertEqual(by_name["brand-new-quantum-widget"]["candidate_overlaps"], [])

        rendered = render_markdown(report)
        self.assertIn("## Candidate-vs-Candidate Overlap Clusters (1)", rendered)
        self.assertIn("`bounded-candidate-landing` <-> `nrs-bounded-landing`", rendered)
        self.assertIn("[Peer overlap:", rendered)

    def test_high_novelty_name_superseded_candidate_flagged_for_harvest_check(
        self,
    ) -> None:
        # Matches external ce-code-review by name similarity + moderate overlap, but has >=150 lines
        # and high novel_headings_ratio so it must not be silently bucketed as superseded.
        body_sections = "\n".join(
            f"## Unique Governance Clause {idx} Telemetry Audit\n"
            + ("Detailed protocol invariant line.\n" * 16)
            for idx in range(1, 12)
        )
        _write(
            self.repo / "unfettered-skills" / "code-review-gates" / "SKILL.md",
            (
                "---\n"
                "name: code-review-gates\n"
                "description: Structured multi-lens code review gates before shipping.\n"
                "metadata:\n"
                "  hermes:\n"
                "    tags: [review, gates, shipping]\n"
                "---\n"
                "# Code review gates\n" + body_sections
            ),
        )
        report = triage_unfettered(self.repo, top_matches_limit=3)
        by_name = {row["name"]: row for row in report["candidates"]}
        item = by_name["code-review-gates"]
        self.assertEqual(item["top_matches"][0]["name"], "ce-code-review")
        self.assertGreaterEqual(item["top_matches"][0]["name_similarity"], 0.72)
        self.assertGreaterEqual(item["signals"]["novel_headings_ratio"], 0.70)
        self.assertGreaterEqual(item["signals"]["lines"], 150)
        self.assertEqual(item["deterministic_bucket"], "harvest-merge")
        self.assertEqual(item["bucket"], "harvest-merge")
        self.assertTrue(item["signals"]["harvest_check_required"])
        self.assertIn("harvest-check required", item["rationale"])
        self.assertEqual(report["summary"]["harvest_check_count"], 1)

        rendered = render_markdown(report)
        self.assertIn("## High-Novelty Harvest-Check Warnings (1)", rendered)
        self.assertIn("[Harvest-check required]", rendered)


if __name__ == "__main__":
    unittest.main()
