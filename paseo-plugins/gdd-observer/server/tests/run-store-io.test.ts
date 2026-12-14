import { appendFile, mkdir, mkdtemp, realpath, rename, rm, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LivenessProbe, PidVerdict } from "../liveness";
import { createRunStore, type StoreConfig } from "../run-store";
import {
  bytesReadOf as harnessBytesReadOf,
  DATE,
  ENDED,
  event,
  fixedLine,
  holdRead as harnessHoldRead,
  LOCK,
  NOW,
  type Read,
  readsOf as harnessReadsOf,
  releaseAllHolds,
  resetIoTracker,
  STARTED,
  STATE_RUNNING,
  TIME_ONE,
  TIME_TWO,
  typesOf,
  writeRun as harnessWriteRun,
} from "./run-store-io-harness";

const io = vi.hoisted(() => ({
  opens: new Map<string, number>(),
  reads: [] as Read[],
  failOpen: new Set<string>(),
  failReaddir: new Set<string>(),
  directories: [] as string[],
  stats: [] as string[],
  holds: [] as {
    path: string;
    position: number;
    snapshot: boolean;
    held: Promise<void>;
    gate: Promise<void>;
    claimed: boolean;
    arrive(): void;
    release(): void;
  }[],
}));

vi.mock("node:fs/promises", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  // Dynamic import required inside hoisted vi.mock factory (static imports are not yet initialized).
  const { wrapFsPromises } = await import("./run-store-io-harness");
  return wrapFsPromises(actual, io);
});

let root = "";
let alternate = "";

beforeEach(async () => {
  root = await realpath(await mkdtemp(join(tmpdir(), "gdd-store-io-")));
  alternate = await realpath(await mkdtemp(join(tmpdir(), "gdd-store-io-alt-")));
  resetIoTracker(io);
});

afterEach(async () => {
  releaseAllHolds(io);
  await rm(root, { recursive: true, force: true });
  await rm(alternate, { recursive: true, force: true });
});

function fakeProbe(alive: number[] = []): LivenessProbe {
  return {
    kind: "posix",
    verdicts(pids) {
      const verdicts = new Map<number, PidVerdict>();
      for (const pid of pids) verdicts.set(pid, alive.includes(pid) ? "alive" : "dead");
      return verdicts;
    },
    async refresh() {},
  };
}

function makeStore(alive: number[] = [], config: Partial<StoreConfig> = {}, now = () => NOW) {
  const settings: StoreConfig = { runRoot: root, tailLines: 5, ...config };
  const logs: string[] = [];
  const store = createRunStore({
    probe: fakeProbe(alive),
    config: () => settings,
    env: {},
    now,
    log: (message) => logs.push(message),
  });
  return { store, settings, logs };
}

function eventPath(dir: string): string {
  return join(dir, "events.ndjson");
}

function expectAppendReads(reads: Read[], oldSize: number, consumed: number, appended: number): void {
  const probes = reads.filter((read) => read.position === consumed - 1 && read.bytes === 1);
  expect(probes).toHaveLength(1);
  for (const read of reads) {
    if (probes.includes(read)) continue;
    expect(read.position).toBeGreaterThanOrEqual(oldSize);
  }
  const content = reads.filter((read) => !probes.includes(read));
  expect(content.reduce((total, read) => total + read.bytes, 0)).toBeLessThanOrEqual(2 * appended);
}

const holdRead = (path: string, position: number, snapshot = false) =>
  harnessHoldRead(io, path, position, snapshot);
const writeRun = (slug: string, files: Record<string, string | Uint8Array>, where = root, date = DATE) =>
  harnessWriteRun(mkdir, writeFile, join, root, slug, files, where, date);
const readsOf = (path: string) => harnessReadsOf(io, path);
const bytesReadOf = (path: string) => harnessBytesReadOf(io, path);
void [appendFile, rename, utimes, ENDED, fixedLine, LOCK, STARTED, STATE_RUNNING, TIME_ONE, TIME_TWO, typesOf, holdRead, eventPath, expectAppendReads, readsOf, bytesReadOf];

describe("run store file revisions (reads & appends)", () => {
  it("walks the archive once for overlapping list requests", async () => {
    await writeRun("live", { "state.json": STATE_RUNNING, "events.ndjson": event({ type: "turn_end" }) });
    const { store } = makeStore([]);
    const lists = await Promise.all(Array.from({ length: 4 }, () => store.listRuns()));
    expect(lists.map(({ stats }) => stats.turns)).toEqual([1, 1, 1, 1]);
    expect(io.directories.filter((path) => path === root)).toHaveLength(1);
  });

  it("returns exact list changes, removals and new order, or a full snapshot for an expired revision", async () => {
    const state = (ended: string, turns: number) => JSON.stringify({ state: "done", ended, turns });
    await writeRun("keep", { "state.json": state(STARTED, 1) });
    await writeRun("remove", { "state.json": state(ENDED, 2) });
    const { store } = makeStore([]);
    const first = await store.listUpdate();
    expect(first).toHaveProperty("runs");

    await rm(join(root, DATE, "remove"), { recursive: true });
    await writeRun("add", { "state.json": state(ENDED, 3) });
    const second = await store.listUpdate(first.revision);
    expect(second).toMatchObject({
      changes: [{ id: `${DATE}/add` }],
      removed: [`${DATE}/remove`],
      order: [`${DATE}/add`, `${DATE}/keep`],
      stats: { total: 2, turns: 4 },
    });
    expect(second).not.toHaveProperty("runs");

    await writeRun("keep", { "state.json": state(STARTED, 4) });
    const third = await store.listUpdate(second.revision);
    expect(third).toMatchObject({ changes: [{ id: `${DATE}/keep`, turns: 4 }], removed: [] });
    expect(third).not.toHaveProperty("order");
    expect(await store.listUpdate(first.revision)).toMatchObject({
      revision: third.revision,
      runs: [{ id: `${DATE}/add` }, { id: `${DATE}/keep` }],
    });
  });

  it("does not open finalized logs with launcher counters until followed", async () => {
    const log = event({
      type: "message_end",
      message: { role: "assistant", provider: "ghc", model: "gpt-6.1-sol", content: [{ type: "text", text: "Starting tests" }] },
    }) + event({ type: "turn_end" }) + event({
      type: "tool_execution_start", toolName: "bash", intent: "Run tests",
    });
    const events = eventPath(await writeRun("done", {
      "state.json": '{"turns":8,"tool_calls":15,"cost_usd":0.4}',
      "events.ndjson": log,
      finalized: "0",
    }));
    const missing = eventPath(await writeRun("missing", {
      "state.json": '{"cost_usd":0}',
      finalized: "0",
    }));
    const legacy = eventPath(await writeRun("legacy", {
      "state.json": '{}',
      "events.ndjson": event({ type: "turn_end" }),
      finalized: "0",
    }));
    let clock = NOW;
    const id = `${DATE}/done`;
    const { store } = makeStore([], {}, () => clock);
    const cold = await store.listRuns();
    expect(io.opens.get(events)).toBeUndefined();
    expect(readsOf(events)).toEqual([]);
    expect(cold.runs.find((run) => run.id === id)).toMatchObject({
      eventsBytes: Buffer.byteLength(log), eventLines: 0, model: { observed: [] },
      turns: 8, toolCalls: 15, costUsd: 0.4, countersFrom: "state",
    });
    expect(io.opens.get(missing)).toBeUndefined();
    expect(cold.runs.find((run) => run.slug === "missing")).toMatchObject({
      eventsBytes: 0, costUsd: 0, countersFrom: "state",
      warnings: expect.arrayContaining(["log-unreadable"]),
    });
    expect(bytesReadOf(legacy)).toBeGreaterThan(0);
    expect(cold.runs.find((run) => run.slug === "legacy")).toMatchObject({
      turns: 1, countersFrom: "events", eventLines: 1,
    });

    const followed = await store.follow(id);
    expect(bytesReadOf(events)).toBeGreaterThan(0);
    expect(typesOf(followed.events)).toEqual(["message_end", "tool_execution_start"]);
    expect(followed.summary).toMatchObject({ eventLines: 3, currentTool: null, currentToolIntent: null });
    expect(followed.summary?.model.observed.map((usage) => usage.model)).toEqual(["gpt-6.1-sol"]);
    const opens = io.opens.get(events);
    io.reads.length = 0;
    expect((await store.listRuns()).runs.find((run) => run.id === id)).toEqual(followed.summary);

    await appendFile(events, event({ type: "turn_end" }));
    clock += 30_000;
    expect((await store.listRuns()).runs.find((run) => run.id === id)).toMatchObject({
      eventLines: 0, model: { observed: [] }, turns: 8,
    });
    expect(io.opens.get(events)).toBe(opens);
    expect(readsOf(events)).toEqual([]);
  });

  it("reuses finalized summaries but checks for in-place edits on a bounded cadence", async () => {
    const state = join(await writeRun("done", {
      "state.json": '{"name":"done","turns":1}',
      "events.ndjson": event({ type: "turn_end" }),
      finalized: "0",
    }), "state.json");
    let clock = NOW;
    const { store } = makeStore([], {}, () => clock);
    expect((await store.listRuns()).stats.turns).toBe(1);
    expect(io.stats.filter((path) => path === join(root, DATE, "done", "events.ndjson"))).toHaveLength(1);
    io.stats.length = 0;
    expect((await store.listRuns()).stats.turns).toBe(1);
    expect(io.stats).not.toContain(state);

    await writeFile(state, '{"name":"done","turns":2}');
    await utimes(state, TIME_TWO, TIME_TWO);
    clock += 30_000;
    expect((await store.listRuns()).stats.turns).toBe(2);
    await rm(join(root, DATE, "done"), { recursive: true });
    expect((await store.listRuns()).stats.total).toBe(0);
  });

  it("preserves warm caches through transient traversal errors", async () => {
    const dir = await writeRun("live", { "state.json": STATE_RUNNING, "events.ndjson": event({ type: "turn_end" }) });
    const { store } = makeStore([]);
    expect((await store.listRuns()).stats.turns).toBe(1);
    io.reads.length = 0;
    for (const failedPath of [root, join(root, DATE)]) {
      io.failReaddir.add(failedPath);
      const failed = await store.listRuns();
      expect(failed.warnings[0]).toContain(failedPath);
      expect(failed.runs.map(({ slug }) => slug)).toEqual(["live"]);
      expect(failed.stats.turns).toBe(1);
      io.failReaddir.delete(failedPath);
      expect((await store.listRuns()).stats.turns).toBe(1);
    }
    expect(readsOf(eventPath(dir))).toEqual([]);
  });

  it("evicts visited tails without changing the followed output", { timeout: 20_000 }, async () => {
    const { store } = makeStore([]);
    const activity = event({ type: "tool_execution_start", toolName: "read", args: { path: "work" } });
    const hot = await writeRun("hot", { "events.ndjson": activity, "answer.md": "hot answer\n" });
    const cold = await writeRun("cold", { "events.ndjson": activity, "answer.md": "cold answer\n" });
    const hotFollow = await store.follow(`${DATE}/hot`);
    const coldFollow = await store.follow(`${DATE}/cold`);
    const largeLog = fixedLine("tool_execution_start", 128, { toolName: "read", args: { path: "work" } }).repeat(2048);
    const largeAnswer = "answer\n".repeat(10_000);
    await Promise.all(Array.from({ length: 28 }, (_, i) => writeRun(`visit-${i}`, {
      "events.ndjson": largeLog, "answer.md": largeAnswer,
    })));
    for (let i = 0; i < 28; i += 1) {
      await store.follow(`${DATE}/hot`);
      await store.follow(`${DATE}/visit-${i}`);
    }
    io.reads.length = 0;
    expect(await store.follow(`${DATE}/hot`)).toEqual(hotFollow);
    expect(readsOf(eventPath(hot))).toEqual([]);
    expect(await store.follow(`${DATE}/cold`)).toEqual(coldFollow);
    expect(bytesReadOf(eventPath(cold))).toBeGreaterThan(0);
    expect(bytesReadOf(join(cold, "answer.md"))).toBeGreaterThan(0);
  });

  it("bounds large append reads while keeping counters and tails equal to a fresh follow", async () => {
    const dir = await writeRun("live", { "events.ndjson": event({ type: "turn_end" }), "answer.md": "original\n" });
    const { store } = makeStore([]);
    await store.follow(`${DATE}/live`);
    const appended = fixedLine("turn_end", 1024).repeat(1000);
    await appendFile(eventPath(dir), appended);
    await appendFile(join(dir, "answer.md"), "测量\r\n".repeat(32_000) + "last line\n");
    io.reads.length = 0;
    const warm = await store.follow(`${DATE}/live`);
    expect(warm.summary?.turns).toBe(1001);
    expect(warm.answerTail?.endsWith("last line")).toBe(true);
    expect(io.reads.every(({ bytes }) => bytes <= 256 * 1024)).toBe(true);
    expect(bytesReadOf(eventPath(dir))).toBeLessThanOrEqual(Buffer.byteLength(appended) + 256 * 1024 + 1);
    expect(bytesReadOf(join(dir, "answer.md"))).toBeLessThanOrEqual(64 * 1024);
    expect(warm).toEqual(await makeStore([]).store.follow(`${DATE}/live`));
  });

  it("answers an unchanged list and follow without reading the retained log again", async () => {
    const log =
      event({ type: "turn_end" }) +
      event({ type: "tool_execution_start", toolCallId: "a", toolName: "read" }) +
      event({ type: "turn_end" });
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": log,
      "answer.md": "partial answer\n",
      "session.id": "session-1\n",
      "lineage.json": '{"goal":"ship","stage":"implement","parentAgentId":"owner"}',
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);
    const lineagePath = join(dir, "lineage.json");
    await utimes(lineagePath, TIME_ONE, TIME_ONE);

    const cold = await store.listRuns();
    expect(cold.runs[0].turns).toBe(2);
    expect(cold.runs[0].eventLines).toBe(3);
    expect(cold.runs[0].sessionId).toBe("session-1");
    // The cold pass reads the log once, which is what makes the warm assertions below mean anything.
    expect(io.opens.get(events)).toBe(1);
    expect(bytesReadOf(events)).toBe(Buffer.byteLength(log));
    expect(readsOf(lineagePath)).toHaveLength(1);
    expect(cold.runs[0].lineage?.parentAgentId).toBe("owner");

    const statsBefore = io.stats.length;
    const firstFollow = await store.follow(id);
    expect(typesOf(firstFollow.events)).toEqual(["tool_execution_start"]);
    expect(firstFollow.lineage).toEqual(cold.runs[0].lineage);
    expect(io.stats.slice(statsBefore).filter((path) => path === lineagePath)).toEqual([lineagePath]);
    expect(firstFollow.answerTail).toBe("partial answer");

    const opensBefore = io.opens.get(events) ?? 0;
    const readsBefore = readsOf(events).length;
    const stateReadsBefore = readsOf(join(dir, "state.json")).length;
    const lineageReadsBefore = readsOf(lineagePath).length;

    const warm = await store.listRuns();
    const secondFollow = await store.follow(id);

    expect(warm.runs[0].turns).toBe(2);
    expect(secondFollow.events).toEqual(firstFollow.events);
    expect(secondFollow.answerTail).toBe("partial answer");
    // No open means no one-byte boundary probe either; no read means no parse of retained bytes.
    expect(io.opens.get(events)).toBe(opensBefore);
    expect(readsOf(events).length).toBe(readsBefore);
    expect(readsOf(join(dir, "state.json")).length).toBe(stateReadsBefore);
    expect(readsOf(lineagePath)).toHaveLength(lineageReadsBefore);
  });

  it("reads only appended bytes and shows the event a split line completes", async () => {
    const marker = "SECRET-MARKER-io-1";
    const full = JSON.stringify({ type: "tool_execution_start", toolName: "read", args: { path: "work" } });
    const log = event({ type: "turn_end" }) + full.slice(0, 10);
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": log,
      "answer.md": marker,
    });
    const { store, logs } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    const cold = await store.listRuns();
    expect(cold.runs[0].turns).toBe(1);
    expect(cold.runs[0].eventLines).toBe(1);
    // An unfinished line that is not yet valid JSON is not shown, exactly as before the cache.
    const firstFollow = await store.follow(id);
    expect(firstFollow.events).toEqual([]);

    const seen = io.reads.length;
    const appended = `${full.slice(10)}\n` + event({ type: "turn_end" });
    await appendFile(events, appended, "utf8");

    const warm = await store.listRuns();
    const secondFollow = await store.follow(id);

    expect(warm.runs[0].turns).toBe(2);
    expect(warm.runs[0].eventLines).toBe(3);
    expect(secondFollow.events).toMatchObject([{ tool: "read", detail: '{"path":"work"}' }]);
    expect(logs.filter((message) => message.includes("recount"))).toEqual([]);
    expect(logs.join("\n")).not.toContain(marker);

    const added = io.reads.slice(seen).filter((read) => read.path === events);
    // The ten bytes of the unfinished line were read but never counted, so they are not consumed.
    const consumed = Buffer.byteLength(log) - Buffer.byteLength(full.slice(0, 10));
    expectAppendReads(added, Buffer.byteLength(log), consumed, Buffer.byteLength(appended));
  });

  it("shows a valid unfinished event once it is complete and never twice", async () => {
    const tool = JSON.stringify({
      type: "tool_execution_start",
      toolCallId: "a",
      toolName: "bash",
      intent: "Run the suite",
    });
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": event({ type: "turn_end" }) + tool,
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    const cold = await store.follow(id);
    // The event is complete JSON without its newline, which is still an event the client shows.
    expect(typesOf(cold.events)).toEqual(["tool_execution_start"]);
    expect(cold.events[0].intent).toBe("Run the suite");

    await appendFile(events, `\n${event({ type: "turn_end" })}`, "utf8");
    const warm = await store.listRuns();
    const rest = await store.follow(id);

    expect(warm.runs[0].turns).toBe(2);
    expect(warm.runs[0].toolCalls).toBe(1);
    expect(warm.runs[0].eventLines).toBe(3);
    expect(rest.events).toEqual(cold.events);
  });

  it("counts and displays an event whose character arrives in two writes", async () => {
    const line =
      JSON.stringify({
        type: "tool_execution_start",
        toolCallId: "a",
        toolName: "bash",
        intent: "café ☕",
      }) + "\n";
    const full = Buffer.from(event({ type: "turn_end" }) + line, "utf8");
    const cutoff = full.indexOf(Buffer.from("é", "utf8")) + 1;
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": full.subarray(0, cutoff),
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    const cold = await store.listRuns();
    expect(cold.runs[0].turns).toBe(1);
    expect(cold.runs[0].toolCalls).toBe(0);
    const half = await store.follow(id);
    expect(half.events).toEqual([]);

    const seen = io.reads.length;
    await appendFile(events, full.subarray(cutoff));
    const warm = await store.listRuns();
    const rest = await store.follow(id);

    expect(warm.runs[0].toolCalls).toBe(1);
    expect(warm.runs[0].eventLines).toBe(2);
    expect(typesOf(rest.events)).toEqual(["tool_execution_start"]);
    expect(rest.events[0].intent).toBe("café ☕");
    // Everything up to and including the first line's newline was counted; the rest of the file is
    // the unfinished line, whose bytes arrive in this append.
    const consumed = full.indexOf(0x0a) + 1;
    expectAppendReads(
      io.reads.slice(seen).filter((read) => read.path === events),
      cutoff,
      consumed,
      full.length - cutoff,
    );
  });

  it("serves a changed tail length immediately from the same held bytes", async () => {
    const log = Array.from({ length: 12 }, (_, index) =>
      event({ type: "tool_execution_start", toolName: "read", timestamp: `2026-11-14T00:00:${String(index).padStart(2, "0")}.000Z` }),
    ).join("");
    const answer = `${Array.from({ length: 12 }, (_, index) => `line ${index}`).join("\n")}\n`;
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": log,
      "answer.md": answer,
    });
    const { store } = makeStore([222], { tailLines: 3 });
    const id = `${DATE}/stage-implement`;

    const short = await store.follow(id);
    expect(short.events).toHaveLength(3);
    expect(short.events[2].at).toBe("2026-11-14T00:00:11.000Z");
    expect(short.answerTail?.split("\n")).toEqual(["line 9", "line 10", "line 11"]);

    // One more same-length poll holds the revisions fixed before the measurement: the first pass
    // after the writer's writes can still see metadata the filesystem has not settled (a change time
    // that moves once more on this platform), and a cache must read again when a revision really
    // moved. This is not a retry or a wait — it is the poll that follows in the live store.
    const warmed = await store.follow(id);
    expect(warmed.events).toEqual(short.events);
    const seen = io.reads.length;

    const long = await store.follow(id, 12);
    expect(long.events).toHaveLength(12);
    expect(long.events[0].at).toBe("2026-11-14T00:00:00.000Z");
    expect(long.answerTail?.split("\n")).toEqual(
      Array.from({ length: 12 }, (_, index) => `line ${index}`),
    );
    // A changed limit must be served from what is already held: the failure names any read made.
    expect(
      io.reads
        .slice(seen)
        .map((read) => `${read.path.slice(dir.length + 1)}@${read.position}+${read.bytes}`),
    ).toEqual([]);

    const single = await store.follow(id, 1);
    expect(single.events.map((entry) => entry.at)).toEqual(["2026-11-14T00:00:11.000Z"]);
    expect(single.answerTail).toBe("line 11");
    expect(
      io.reads
        .slice(seen)
        .map((read) => `${read.path.slice(dir.length + 1)}@${read.position}+${read.bytes}`),
    ).toEqual([]);
  });

});
