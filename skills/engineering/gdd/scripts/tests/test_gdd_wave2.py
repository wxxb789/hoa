"""Unit tests for Wave 2 GDD mechanics: tier presets, auto_stack, L23 failover, L38 escalation, L32/L53 C1 proof, and L52 observed model + cross-model gate."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import agent_run
import gdd_plan
import probe_mandate
from test_gdd import read, write
from test_run_plan import GDD, RunPlanCase

PR_MERGE_CHECK_PATH = os.path.join(SCRIPTS, "pr-merge-check.py")
ROUTES_ROOT = Path(SCRIPTS).parents[1]


def _load_module(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TierAndAutoStackTests(RunPlanCase):
    def test_setup_named_tier_from_defaults_and_goal_sizing_auto_select(self):
        guidance_path = os.path.join(self.repo, "worker-guide.md")
        write(guidance_path, "# Sliced Worker Guide\n")
        defaults = {
            "notes": ["global note"],
            "tiers": {
                "cohesive": {
                    "roles": {"implement": {"model": "frontier-model"}},
                    "budgets": {"rounds": {"implement": 2}},
                    "auto_stack": False,
                },
                "sliced": {
                    "roles": {"implement": {"model": "fast-worker"}},
                    "budgets": {"rounds": {"implement": 3}},
                    "worker_guidance_file": "worker-guide.md",
                    "auto_stack": True,
                },
            },
        }
        defaults_path = os.path.join(self.tmp, "tier-defaults.json")
        write(defaults_path, json.dumps(defaults))
        write(
            os.path.join(self.tmp, "config", "hoa", "skills.toml"),
            f"[gdd]\nrun_plan_defaults = {json.dumps(defaults_path)}\n",
        )

        # Explicit --tier sliced selects the sliced preset and writes resolved plan without 'tiers'.
        done = self.setup_without_file("--tier", "sliced")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("tier: sliced", done.stdout)
        saved = json.loads(read(self.plan_path()))
        self.assertEqual(saved["tier"], "sliced")
        self.assertEqual(saved["roles"]["implement"]["model"], "fast-worker")
        self.assertEqual(saved["worker_guidance_file"], "worker-guide.md")
        self.assertTrue(saved["auto_stack"])
        self.assertNotIn("tiers", saved)

        # Unknown --tier fails closed.
        bad = self.setup_without_file("--tier", "nonexistent")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("nonexistent", bad.stderr)

        # Omitting --tier auto-selects from goal header `Sizing: cohesive` when configured.
        goal_file = os.path.join(self.repo, "docs", "goals", "0001-first.md")
        write(goal_file, "# Goal 0001\nStatus: ready\nSizing: cohesive\n\n## Done when\n- ok\n")
        auto_done = self.setup_without_file()
        self.assertEqual(auto_done.returncode, 0, auto_done.stdout + auto_done.stderr)
        saved_auto = json.loads(read(self.plan_path()))
        self.assertEqual(saved_auto["tier"], "cohesive")
        self.assertEqual(saved_auto["roles"]["implement"]["model"], "frontier-model")
        self.assertFalse(saved_auto["auto_stack"])

    def test_auto_stack_attaches_portable_overlay_only_when_enabled(self):
        # Make the fixture repo look like a Python project so auto_stack detects `python`.
        write(os.path.join(self.repo, "pyproject.toml"), '[project]\nname = "demo"\n')
        write(
            os.path.join(self.repo, "docs", "goals", "0001-test.md"),
            "# Goal 0001\nStatus: ready\n\n## Done when\n- ok\n",
        )
        # Default (off): zero overhead — no auto-stack guidance file generated.
        dry_off = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "implement", "--dry-run", "--force",
        )
        self.assertEqual(dry_off.returncode, 0, dry_off.stderr)
        prompt_off = read(dry_off.stdout.splitlines()[0].split("prompt: ", 1)[1])
        self.assertNotIn("auto-stack-implement.md", prompt_off)

        # Opt-in via GDD_AUTO_STACK=1 on authoring stage injects composed python stack overlay.
        dry_on = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "implement", "--dry-run", "--force",
            env={"GDD_AUTO_STACK": "1"},
        )
        self.assertEqual(dry_on.returncode, 0, dry_on.stderr)
        prompt_on = read(dry_on.stdout.splitlines()[0].split("prompt: ", 1)[1])
        self.assertIn("auto-stack-implement.md", prompt_on)
        stack_file = Path(self.state_home) / "hoa" / "gdd" / "tasks" / "workrepo-0001" / "guidance" / "auto-stack-implement.md"
        self.assertTrue(stack_file.is_file())
        self.assertIn("<!-- hoa:stack=python -->", stack_file.read_text(encoding="utf-8"))

        # Read-only review stage ignores GDD_AUTO_STACK (zero overhead).
        dry_rev = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "review",
            "--base", self.base, "--head", self.head, "--dry-run", "--force",
            env={"GDD_AUTO_STACK": "1"},
        )
        self.assertEqual(dry_rev.returncode, 0, dry_rev.stderr)
        prompt_rev = read(dry_rev.stdout.splitlines()[0].split("prompt: ", 1)[1])
        self.assertNotIn("auto-stack-review.md", prompt_rev)


class FailoverAndEscalationTests(RunPlanCase):
    def test_l23_failover_selects_fallback_role_and_does_not_spend_semantic_round(self):
        plan = {
            "roles": {
                "implement": {
                    "agent": "omp",
                    "model": "primary-worker",
                    "fallback_roles": [
                        {"agent": "omp", "model": "backup-worker-1"},
                        {"agent": "omp", "model": "backup-worker-2"},
                    ],
                }
            },
            "budgets": {"rounds": {"implement": 1}},
        }
        self.assertEqual(self.setup(plan).returncode, 0)

        # Craft a failed 429 rate-limited prior run and record its dispatch row (fills cap=1).
        failed_name = "workrepo-0001-implement-a1-abcdef"
        self.craft_usage_run(
            failed_name,
            state="failed",
            exit_code=1,
            extra={"model": "primary-worker", "error": "HTTP 429 Too Many Requests: rate limit exceeded"},
        )
        self.append_dispatch("implement", failed_name)

        # Without --failover-from, round cap=1 refuses a second implement dispatch.
        blocked = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "implement", "--force",
        )
        self.assertEqual(blocked.returncode, 3)

        # With --failover-from, dispatch succeeds past cap=1, selects backup-worker-1, and records lineage+ledger.
        done = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "implement",
            "--failover-from", failed_name, "--force",
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"failover: from={failed_name}", done.stdout)
        run_dir = next(
            line.split("run_dir: ", 1)[1].strip()
            for line in done.stdout.splitlines()
            if line.startswith("run_dir: ")
        )
        state = json.loads(read(os.path.join(run_dir, "state.json")))
        self.assertEqual(state.get("model"), "backup-worker-1")
        lineage = json.loads(read(os.path.join(run_dir, "lineage.json")))
        self.assertEqual(lineage.get("failover_from"), failed_name)
        rows = self.ledger()
        self.assertIn(f"failover_from={failed_name}", rows[-1]["note"])

        # Round count still equals 1 because the failover row does not charge an extra semantic round.
        ledger_path = os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv")
        rounds = gdd_plan.ledger_rounds(ledger_path, "workrepo", "0001", "implement", exact=True)
        self.assertEqual(rounds, 1)

        # Refuses failover from a succeeded ('done') run.
        done_name = "workrepo-0001-implement-a2-111111"
        self.craft_usage_run(done_name, state="done", exit_code=0, extra={"model": "primary-worker"})
        refused = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "implement",
            "--failover-from", done_name, "--force",
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("done", refused.stderr)

    def test_l38_escalation_on_finding_threshold_and_advisory_when_unconfigured(self):
        findings_path = os.path.join(self.tmp, "findings.json")
        write(
            findings_path,
            json.dumps({
                "findings": [
                    {"id": "F1", "severity": "P1", "status": "open"},
                    {"id": "F2", "severity": "P1", "status": "open"},
                    {"id": "F3", "severity": "P2", "status": "open"},
                    {"id": "F4", "severity": "P2", "status": "resolved"},
                ]
            }),
        )

        # Configured escalation_role triggers automatic switch on open findings (3 >= threshold 3).
        plan_esc = {
            "roles": {
                "fix": {
                    "agent": "omp",
                    "model": "fast-fixer",
                    "escalation_role": {"agent": "omp", "model": "frontier-fixer", "thinking": "high"},
                }
            },
            "budgets": {"escalate_finding_threshold": 3, "escalate_after_rounds": 2},
        }
        self.assertEqual(self.setup(plan_esc).returncode, 0)
        done = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "fix",
            "--findings", findings_path, "--base", self.base, "--head", self.head, "--force",
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("escalation: switched to roles.fix.escalation_role", done.stdout)
        run_dir = next(
            line.split("run_dir: ", 1)[1].strip()
            for line in done.stdout.splitlines()
            if line.startswith("run_dir: ")
        )
        state = json.loads(read(os.path.join(run_dir, "state.json")))
        self.assertEqual(state.get("model"), "frontier-fixer")
        self.assertEqual(state.get("thinking"), "high")
        lineage = json.loads(read(os.path.join(run_dir, "lineage.json")))
        self.assertTrue(lineage.get("escalated"))
        self.assertIn("escalated=true", self.ledger()[-1]["note"])

        # Without escalation_role configured, prints a clear stderr advisory and keeps base role.
        plan_adv = {
            "roles": {"fix": {"agent": "omp", "model": "fast-fixer"}},
            "budgets": {"escalate_finding_threshold": 3},
        }
        self.assertEqual(self.setup(plan_adv).returncode, 0)
        done_adv = self.run_tool(
            GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", "fix",
            "--findings", findings_path, "--base", self.base, "--head", self.head, "--force", "--over-budget",
        )
        self.assertEqual(done_adv.returncode, 0, done_adv.stdout + done_adv.stderr)
        self.assertIn("advisory: escalation trigger reached", done_adv.stderr)
        run_dir_adv = next(
            line.split("run_dir: ", 1)[1].strip()
            for line in done_adv.stdout.splitlines()
            if line.startswith("run_dir: ")
        )
        state_adv = json.loads(read(os.path.join(run_dir_adv, "state.json")))
        self.assertEqual(state_adv.get("model"), "fast-fixer")


class ProbeMandateL32Tests(unittest.TestCase):
    def _row(self, **overrides):
        base = {
            "guarantee": "rejects empty token",
            "valid_input_verified": True,
            "base_normal_rc": 0,
            "base_mutant_rc": 1,
            "head_normal_rc": 0,
            "head_mutant_rc": 1,
            "named_test_row": "test_rejects_empty_token",
            "failure_phase": "assertion",
        }
        base.update(overrides)
        return base

    def test_single_row_backward_compatibility_and_named_test_row_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "single.json"
            p.write_text(json.dumps(self._row()), encoding="utf-8")
            ok, results = probe_mandate.verify_c1_proof_file(p)
            self.assertTrue(ok)
            self.assertEqual(len(results), 1)

            # When red_output is supplied, named_test_row must appear in it.
            p2 = Path(tmp) / "mismatch.json"
            p2.write_text(
                json.dumps(self._row(red_output="FAILED other_unrelated_test - AssertionError")),
                encoding="utf-8",
            )
            ok2, results2 = probe_mandate.verify_c1_proof_file(p2)
            self.assertFalse(ok2)
            self.assertTrue(any("does not appear in red_output" in m for m in results2[0]["problems"]))

    def test_multi_row_rejects_duplicate_red_logs_and_missing_mutant_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            red1 = "FAILED test_row_a - AssertionError: expected reject"
            red2 = "FAILED test_row_b - AssertionError: expected reject"
            sha1 = hashlib.sha256(red1.encode("utf-8")).hexdigest()
            sha2 = hashlib.sha256(red2.encode("utf-8")).hexdigest()

            # Distinct red logs + distinct mutant_ids pass cleanly.
            good = Path(tmp) / "good.json"
            good.write_text(
                json.dumps([
                    self._row(named_test_row="test_row_a", red_output=red1, red_log_sha256=sha1, mutant_id="mut-1"),
                    self._row(named_test_row="test_row_b", red_output=red2, red_log_sha256=sha2, mutant_id="mut-2"),
                ]),
                encoding="utf-8",
            )
            ok_good, _ = probe_mandate.verify_c1_proof_file(good)
            self.assertTrue(ok_good)

            # Copy-pasted identical red log claimed for two mutants is rejected.
            dup = Path(tmp) / "dup.json"
            dup.write_text(
                json.dumps([
                    self._row(named_test_row="test_row_a", red_log_sha256=sha1, mutant_id="mut-1"),
                    self._row(named_test_row="test_row_b", red_log_sha256=sha1, mutant_id="mut-2"),
                ]),
                encoding="utf-8",
            )
            ok_dup, res_dup = probe_mandate.verify_c1_proof_file(dup)
            self.assertFalse(ok_dup)
            self.assertTrue(any("duplicate red_log_sha256" in m for m in res_dup[1]["problems"]))

            # Multi-row without red_log_sha256/red_output or mutant_id/mutant_diff fails closed.
            missing = Path(tmp) / "missing.json"
            missing.write_text(
                json.dumps([
                    self._row(named_test_row="test_row_a"),
                    self._row(named_test_row="test_row_b"),
                ]),
                encoding="utf-8",
            )
            ok_missing, res_missing = probe_mandate.verify_c1_proof_file(missing)
            self.assertFalse(ok_missing)
            self.assertTrue(any("red_log_sha256" in m for m in res_missing[0]["problems"]))
            self.assertTrue(any("mutant_id" in m for m in res_missing[0]["problems"]))


class L52ObservedModelAndCrossModelTests(unittest.TestCase):
    def test_route_parsers_extract_observed_model_and_provider_into_state(self):
        cases = [
            ("claude", {"type": "system", "subtype": "init", "session_id": "s1", "model": "rev-model-a", "provider": "prov-a"}, "rev-model-a", "prov-a"),
            ("codex", {"type": "thread.started", "thread_id": "t1", "model": "rev-model-b", "provider": "prov-b"}, "rev-model-b", "prov-b"),
            ("copilot", {"type": "session.start", "data": {"sessionId": "c1", "model": "rev-model-c", "provider": "prov-c"}}, "rev-model-c", "prov-c"),
            ("opencode", {"type": "step_finish", "sessionID": "o1", "part": {"reason": "stop", "modelID": "rev-model-d", "providerID": "prov-d"}}, "rev-model-d", "prov-d"),
            ("dsh", {"type": "session", "sessionId": "d1", "model": "rev-model-e", "provider": "prov-e"}, "rev-model-e", "prov-e"),
        ]
        for route_name, event, exp_model, exp_prov in cases:
            spec = agent_run.load_route(route_name, root=ROUTES_ROOT)
            acc = agent_run.new_acc()
            spec.fold(acc, event)
            self.assertEqual(acc["observed_model"], exp_model, route_name)
            self.assertEqual(acc["observed_provider"], exp_prov, route_name)

        # Finalize records both model_observed and provider_observed while preserving requested model.
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            agent_run.write_json(
                str(run_dir / "state.json"),
                {"name": "r1", "agent": "omp", "state": "running", "model": "req-model", "started": agent_run.now_iso()},
            )
            agent_run.write_json(str(run_dir / "run.json"), {"agent": "omp"})
            acc = agent_run.new_acc()
            acc["observed_model"] = "resolved-model"
            acc["observed_provider"] = "resolved-provider"
            acc["success_marker"] = "stop"
            final = agent_run.finalize(str(run_dir), 0, acc, spec=agent_run.load_route("omp", root=ROUTES_ROOT))
            self.assertEqual(final["model"], "req-model")
            self.assertTrue(final["model_observed"])
            self.assertTrue(final["provider_observed"])
            self.assertEqual(final["observed_model"], "resolved-model")
            self.assertEqual(final["observed_provider"], "resolved-provider")
            self.assertEqual(gdd_plan.reported_field(final, "model", "req-model", observed=True), "resolved-model")

    def test_pr_merge_check_cross_model_gate_rejects_self_review_and_passes_distinct_models(self):
        pmc = _load_module("pr_merge_check_wave2", PR_MERGE_CHECK_PATH)

        # Off by default -> zero overhead (returns None, []).
        facts_off, reasons_off = pmc.evaluate_cross_model({"model": "alpha-model"}, None, require_cross_model=False)
        self.assertIsNone(facts_off)
        self.assertEqual(reasons_off, [])

        # Same model (even with provider prefix or effort suffix) -> blocked as self-review.
        facts_same, reasons_same = pmc.evaluate_cross_model(
            {"model": "prov-x/alpha-model:high"}, "alpha-model", require_cross_model=True,
        )
        self.assertFalse(facts_same["pass"])
        self.assertEqual(reasons_same, ["self-review"])

        # Distinct models -> passes cleanly.
        facts_diff, reasons_diff = pmc.evaluate_cross_model(
            {"model": "reviewer-model-v2"}, "author-model-v1", require_cross_model=True,
        )
        self.assertTrue(facts_diff["pass"])
        self.assertEqual(reasons_diff, [])


if __name__ == "__main__":
    unittest.main()
