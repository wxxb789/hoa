import { describe, expect, it } from "vitest";
import { activityOf, mapRun as mapRunInputs, type RunFiles, type RunInputs } from "../state";
import type { PidVerdict } from "../liveness";

const NOW = Date.parse("2026-11-14T00:30:00.000Z");
const DIR = "C:\\runs\\2026-11-14\\stage-implement";

function mapRun(inputs: Partial<RunInputs> & Pick<RunInputs, "files">, nowMs: number) {
  return mapRunInputs({ verdicts: new Map(), ...inputs }, nowMs);
}

const LIVE = {
  name: "stage-implement",
  state: "running",
  started: "2026-11-14T00:00:00+00:00",
  model: "provider/model",
  thinking: "max",
  pid: 111,
  agent_pid: 222,
  turns: 3,
  tool_calls: 7,
  cost_usd: 0.25,
  last_event_at: "2026-11-14T00:29:30.000Z",
  current_tool: { name: "bash", detail: "Running checks", since: "2026-11-14T00:29:00.000Z" },
};

function files(overrides: Partial<RunFiles> = {}, values: Record<string, unknown> = {}): RunFiles {
  return {
    dir: DIR,
    date: "2026-11-14",
    slug: "stage-implement",
    state: { present: true, readable: true, values: { ...LIVE, ...values } },
    lock: { pid: 111, agentPid: 222 },
    finalized: { present: false, exitCode: null },
    answer: { exists: false, bytes: null },
    sessionIdFromFile: null,
    dirModifiedAt: "2026-11-14T00:29:00.000Z",
    ...overrides,
  };
}

function verdicts(alive: number[]): Map<number, PidVerdict> {
  return new Map(alive.map((pid) => [pid, "alive" as PidVerdict]));
}

describe("mapRun", () => {
  it("reads a live run's counters, open tool and last event time from state.json", () => {
    const summary = mapRun({ files: files(), verdicts: verdicts([222]) }, NOW);
    expect(summary.state).toBe("running");
    expect(summary.liveness).toBe("running");
    expect(summary.livePids).toEqual([222]);
    expect(summary.countersFrom).toBe("state");
    expect([summary.turns, summary.toolCalls, summary.costUsd]).toEqual([3, 7, 0.25]);
    expect([summary.currentTool, summary.currentToolIntent]).toEqual(["bash", "Running checks"]);
    expect(summary.lastEventAt).toBe("2026-11-14T00:29:30.000Z");
    expect(summary.elapsedS).toBe(1800);
    expect(summary.warnings).toEqual([]);
  });

  it("shows no open tool once the run finalized", () => {
    const summary = mapRun({ files: files({ finalized: { present: true, exitCode: 0 } }) }, NOW);
    expect(summary.currentTool).toBeNull();
  });

  it("splits the requested model and reports the observed model state.json records", () => {
    const summary = mapRun(
      { files: files({}, { observed_provider: "ghc", observed_model: "gpt-6.1-sol", observed_api: "openai-responses" }) },
      NOW,
    );
    expect(summary.model).toEqual({
      requested: "provider/model",
      requestedProvider: "provider",
      requestedModel: "model",
      thinking: "max",
      observed: [{ provider: "ghc", model: "gpt-6.1-sol", api: "openai-responses" }],
    });
  });

  it("keeps a requested link whole", () => {
    const summary = mapRun({ files: files({}, { model: "@flash_max" }) }, NOW);
    expect(summary.model.requested).toBe("@flash_max");
    expect(summary.model.requestedProvider).toBeNull();
    expect(summary.model.requestedModel).toBeNull();
  });

  it("ignores the retired events_* fields and the event log entirely", () => {
    const summary = mapRun(
      { files: files({}, Object.fromEntries(["bytes", "truncated", "dropped_bytes"].map((key) => [`events_${key}`, key === "truncated" ? true : 7]))), verdicts: verdicts([222]) },
      NOW,
    );
    expect(summary.countersPartial).toBe(false);
    expect(summary.warnings).toEqual([]);
    expect(Object.keys(summary).filter((key) => key.startsWith("event"))).toEqual([]);
  });

  it("flags an unreadable state.json", () => {
    const summary = mapRun(
      { files: files({ state: { present: true, readable: false, values: {} }, lock: null }) },
      NOW,
    );
    expect(summary.warnings).toContain("state-unreadable");
  });

  it("takes the state error list for the last error and the count", () => {
    const summary = mapRun({ files: files({}, { errors: ["older failure", "newest failure"] }) }, NOW);
    expect(summary.lastError).toBe("newest failure");
    expect(summary.errorCount).toBe(2);
  });

  it("reads an id without a provider as the model, and no model at all as the tool default", () => {
    const bare = mapRun(
      {
        files: files({
          state: {
            present: true,
            readable: true,
            values: { state: "running", model: "GLM-5.3", pid: 111 },
          },
        }),
        verdicts: verdicts([111]),
      },
      NOW,
    );
    expect(bare.model.requestedProvider).toBeNull();
    expect(bare.model.requestedModel).toBe("GLM-5.3");
    expect(bare.model.observed).toEqual([]);

    const unspecified = mapRun(
      {
        files: files({
          state: { present: true, readable: true, values: { state: "running", pid: 111 } },
        }),
        verdicts: verdicts([111]),
      },
      NOW,
    );
    expect(unspecified.model.requested).toBeNull();
    expect(unspecified.model.requestedModel).toBeNull();
  });

  it("treats finalized as authoritative over a stale running state", () => {
    const summary = mapRun(
      {
        files: files({ finalized: { present: true, exitCode: 130 } }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(summary.state).toBe("killed");
    expect(summary.liveness).toBe("settled");
    expect(summary.exitCode).toBe(130);
  });

  it("classifies failed runs from the exit code", () => {
    const summary = mapRun(
      {
        files: files({
          state: { present: true, readable: true, values: { name: "x", state: "running" } },
          finalized: { present: true, exitCode: 2 },
        }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(summary.state).toBe("failed");
    expect(summary.countersFrom).toBe("none");
    expect(summary.turns).toBeNull();
  });

  it("reports a dead process without finalized as stale, never done", () => {
    const summary = mapRun(
      {
        files: files(),
        verdicts: new Map([
          [111, "dead"],
          [222, "dead"],
        ]),
      },
      NOW,
    );
    expect(summary.liveness).toBe("stale");
    expect(summary.state).toBe("running");
    expect(summary.livePids).toEqual([]);
  });

  it("keeps liveness unknown when the probe cannot prove death", () => {
    const summary = mapRun(
      {
        files: files(),
        verdicts: new Map([[111, "dead"], [222, "unknown"]]),
      },
      NOW,
    );
    expect(summary.liveness).toBe("unknown");
    expect(summary.warnings).toContain("liveness-unknown");
  });

  it("reports a missing state.json as unknown rather than success", () => {
    const summary = mapRun(
      {
        files: files({
          state: { present: false, readable: false, values: {} },
          lock: null,
        }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(summary.state).toBe("unknown");
    expect(summary.liveness).toBe("unknown");
    expect(summary.exitCode).toBeNull();
    expect(summary.warnings).toContain("state-missing");
    expect(summary.warnings).toContain("no-pids");
  });

  it("takes a launcher-written partial flag as the last word", () => {
    const summary = mapRun(
      {
        files: files({
          state: {
            present: true,
            readable: true,
            values: { state: "done", exit: 0, turns: 416, turns_partial: true },
          },
          finalized: { present: true, exitCode: 0 },
        }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(summary.countersFrom).toBe("state");
    expect(summary.countersPartial).toBe(true);
  });

  it("falls back to the state error list when no log was parsed", () => {
    const summary = mapRun(
      {
        files: files({
          state: {
            present: true,
            readable: true,
            values: { name: "x", state: "failed", errors: ["first", "last"], duration_s: 12 },
          },
        }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(summary.lastError).toBe("last");
    expect(summary.errorCount).toBe(2);
  });

  it("derives state and pids from a lock-only run", () => {
    const summary = mapRun(
      {
        files: files({
          state: { present: false, readable: false, values: {} },
          lock: { pid: 4242, agentPid: null },
          finalized: { present: true, exitCode: 0 },
        }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(summary.state).toBe("done");
    expect(summary.pids).toEqual({ pid: 4242, agentPid: null });
    expect(summary.liveness).toBe("settled");
    expect(summary.durationS).toBeNull();
    expect(summary.startedAt).toBeNull();
  });

  it("reads the session id from state.json or the sidecar file", () => {
    const fromState = mapRun(
      {
        files: files({
          state: { present: true, readable: true, values: { name: "x", session_id: "abc", pid: 1 } },
        }),
        verdicts: verdicts([1]),
      },
      NOW,
    );
    expect(fromState.sessionId).toBe("abc");

    const fromSidecar = mapRun(
      {
        files: files({ sessionIdFromFile: "def", lock: null }),
        verdicts: new Map(),
      },
      NOW,
    );
    expect(fromSidecar.sessionId).toBe("def");
  });
});

describe("activityOf", () => {
  it("returns the newest entries state.json holds, bounded by the request and by the runner's limit", () => {
    const activity = Array.from({ length: 60 }, (_, index) => ({ kind: "tool", at: `t${index}`, summary: `step ${index}` }));
    expect(activityOf({ activity }, 3).map((event) => event.detail)).toEqual(["step 57", "step 58", "step 59"]);
    expect(activityOf({ activity }, 500)).toHaveLength(50);
    expect(activityOf({ activity: [{ kind: "text", at: "t", summary: "hi" }, { bad: true }] }, 10))
      .toEqual([{ type: "text", at: "t", tool: null, intent: null, detail: "hi", role: null }]);
  });

  it("returns nothing for a run that finished before the live view existed", () => {
    expect(activityOf({ turns: 3 }, 10)).toEqual([]);
  });
});
