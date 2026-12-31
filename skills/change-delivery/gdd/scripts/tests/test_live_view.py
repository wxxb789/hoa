"""Goal 0022: the live run view in state.json (open tool, last event time, bounded activity)."""
import json
import os
import time
from pathlib import Path

import agent_run
import stage_result
from test_agent_run import force_kill
from gdd_test_support import exited, route_fixture, wait_for_json
from runner_cases import HERE, RunnerCase, read, write

SCHEMA = json.loads(read(os.path.join(HERE, "state.schema.json")))
ROUTES = ("claude", "codex", "copilot", "dsh", "omo", "omp", "opencode", "pi")
# Routes whose stream reports a tool start and its end: (fixture line of the first tool start,
# tool name, detail). Fixture lines count only the non-comment lines the stub prints.
PAIRED = {"claude": (2, "Bash", "Print hi"), "codex": (3, "command_execution", "echo hi"),
          "dsh": (5, "bash", "echo hi"), "omp": (9, "bash", "Running requested echo"),
          "pi": (6, "bash", "echo hi")}
# Routes whose fixture holds no tool event, or only calls reported after they finished.
UNPAIRED = {"copilot": None, "omo": None, "opencode": "shell: echo hi"}


def events(route):
    return [line for line in read(route_fixture(route)).splitlines() if line.strip() and not line.startswith("#")]


class LiveViewTests(RunnerCase):
    def paused(self, name, route, line, **env):
        """Start `route` with its stream paused after fixture line `line`; return (state reader, release)."""
        release = Path(self.tmp) / f"release-{name}"
        self.start(name, route, env={"STUB_PAUSE_AT": str(line), "STUB_PAUSE_RELEASE": str(release), **env})
        path = Path(self.run_dir(name)) / "state.json"
        return path, release

    def wait_state(self, path, predicate, seconds=30.0):
        return wait_for_json(path, predicate, time.monotonic() + seconds)

    def test_open_tool_is_reported_while_running_and_cleared_by_its_end_line(self):
        for route, (line, name, detail) in PAIRED.items():
            with self.subTest(route=route):
                path, release = self.paused(f"open-{route}", route, line)
                state = self.wait_state(path, lambda s: s.get("current_tool"))
                self.assertEqual((state["current_tool"]["name"], state["current_tool"]["detail"]), (name, detail))
                self.assertGreaterEqual(state["last_event_at"], state["current_tool"]["since"])
                self.assertEqual(stage_result.error(state, SCHEMA), "")
                release.touch()
                final = self.finished(f"open-{route}")
                self.assertIsNone(final["current_tool"], route)
                self.assertEqual(stage_result.error(final, SCHEMA), "")

    def test_routes_without_a_paired_tool_end_never_open_a_tool(self):
        for route, summary in UNPAIRED.items():
            with self.subTest(route=route):
                self.start(f"unpaired-{route}", route)
                final = self.finished(f"unpaired-{route}")
                self.assertIsNone(final["current_tool"])
                summaries = [entry["summary"] for entry in final["activity"]]
                if summary:
                    self.assertIn(summary, summaries)
                self.assertEqual([entry["kind"] for entry in final["activity"]],
                                 [json.loads(raw)["type"] for raw in events(route)])

    def test_a_run_killed_inside_a_tool_finalizes_with_no_open_tool(self):
        path, _release = self.paused("killed-open", "claude", PAIRED["claude"][0])
        self.wait_state(path, lambda s: s.get("current_tool"))
        self.cli("kill", "killed-open")
        final = self.finished("killed-open")
        self.assertIsNone(final["current_tool"])
        self.assertIn("Bash: Print hi", [entry["summary"] for entry in final["activity"]])

    def test_stale_recovery_clears_the_open_tool(self):
        path, _release = self.paused("stale-open", "claude", PAIRED["claude"][0])
        state = self.wait_state(path, lambda s: s.get("current_tool"))
        for key in ("pid", "agent_pid"):
            force_kill(state[key], state[f"{key}_identity"])
        self.assertTrue(agent_run.wait_until(lambda: all(exited(state[key], state[f"{key}_identity"])
                                                         for key in ("pid", "agent_pid")), 10))
        self.assertIn("stale_recovered: true", self.cli("status", "stale-open").stdout)
        self.assertIsNone(json.loads(read(str(path)))["current_tool"])

    def test_malformed_tool_ids_do_not_stop_the_fold(self):
        live = agent_run.LiveView()
        live.observe(json.dumps({"type": "tool_execution_start", "toolCallId": {"bad": 1}, "toolName": "bash"}))
        live.observe(json.dumps({"type": "tool_execution_end", "toolCallId": [1]}))
        live.observe(json.dumps({"type": "item.started", "item": {"id": "m1", "type": "mcp_tool_call",
                                                                    "tool": "search", "arguments": {"q": "x"}}}))
        self.assertEqual(live.snapshot()["current_tool"]["name"], "search")
        self.assertEqual(len(live.snapshot()["activity"]), 3)

    def test_a_line_the_reader_cannot_handle_does_not_stop_the_fold(self) -> None:
        def message(stop: str, tokens: int, *texts: object) -> str:
            return json.dumps({"type": "message_end", "message": {
                "role": "assistant", "stopReason": stop, "usage": {"input": tokens},
                "content": [{"type": "text", "text": text} for text in texts]}})

        cases = {  # (bad line, input tokens folded from the whole stream)
            "text-block": (message("toolUse", 1, 42, "kept"), 3),  # the string part of the same message still folds
            "fold-error": ('{"type": "message_end", "message": {"role": "assistant", "usage": {"input": 1e999}}}', 2),
        }
        for name, (bad, tokens) in cases.items():
            with self.subTest(name=name):
                fixture = os.path.join(self.tmp, f"{name}.ndjson")
                write(fixture, f"{bad}\n{message('stop', 2, 'done')}\n")
                self.start(name, "omp", env={"STUB_FIXTURE": fixture})
                final = self.finished(name)
                self.assertEqual((final["state"], final["exit"]), ("done", 0), final)
                self.assertEqual(read(Path(self.run_dir(name)) / "answer.md"), "done")
                self.assertEqual(final["usage"]["input_tokens"], tokens)
                self.assertNotIn("stream_incomplete", final)

    def test_last_event_time_advances_with_the_stream_and_holds_while_it_pauses(self):
        path, release = self.paused("pause", "omp", 3)
        first = self.wait_state(path, lambda s: s.get("last_event_at") and len(s.get("activity") or []) == 3)
        time.sleep(2 * agent_run.PROGRESS_SECONDS + 0.5)  # two progress ticks while the stream is paused
        held = agent_run.read_state(str(path.parent))
        self.assertEqual(held["last_event_at"], first["last_event_at"])
        release.touch()
        final = self.finished("pause")
        self.assertGreater(final["last_event_at"], first["last_event_at"])
        self.assertEqual(len(final["activity"]), len(events("omp")))

    def test_activity_is_bounded_and_each_summary_is_one_short_line(self):
        long_text = "word " * 100
        lines = [json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse",
                                                                "content": [{"type": "text", "text": f"{n} {long_text}"}]}})
                 for n in range(agent_run.ACTIVITY_MAX + 15)]
        lines.append(json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                                    "content": [{"type": "text", "text": "done"}]}}))
        fixture = os.path.join(self.tmp, "long.ndjson")
        write(fixture, "\n".join(lines) + "\n")
        self.start("long", "omp", env={"STUB_FIXTURE": fixture})
        final = self.finished("long")
        self.assertEqual(len(final["activity"]), agent_run.ACTIVITY_MAX)
        self.assertEqual(final["activity"][-1]["summary"], "done")
        self.assertTrue(all(len(entry["summary"]) <= agent_run.SUMMARY_MAX and "\n" not in entry["summary"]
                            for entry in final["activity"]))
        self.assertEqual(stage_result.error(final, SCHEMA), "")

    def test_tail_reads_state_json_while_running_and_after_finalize(self):
        path, release = self.paused("tail-live", "omp", 9)
        self.wait_state(path, lambda s: s.get("current_tool"))
        lines = self.cli("tail", "tail-live", "3").stdout.splitlines()
        self.assertEqual(lines[-1], "tool_execution_start: bash: Running requested echo")
        self.assertEqual(len(lines), 3)
        release.touch()
        self.finished("tail-live")
        lines = self.cli("tail", "tail-live", "100").stdout.splitlines()
        self.assertEqual(len(lines), len(events("omp")))
        self.assertEqual(lines[-1], "agent_end")
        self.assertIn("message_end: done", lines)

    def test_schema_still_rejects_unknown_fields(self):
        self.start("schema", "omp")
        final = self.finished("schema")
        self.assertEqual(stage_result.error(final, SCHEMA), "")
        self.assertNotEqual(stage_result.error({**final, "live_unknown": 1}, SCHEMA), "")
        bad_tool = {**final, "current_tool": {"name": "x", "detail": "", "since": "t", "extra": 1}}
        self.assertNotEqual(stage_result.error(bad_tool, SCHEMA), "")
