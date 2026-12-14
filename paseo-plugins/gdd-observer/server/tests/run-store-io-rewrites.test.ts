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

describe("run store file revisions (rewrites & concurrency)", () => {
  it("recounts a same-size rewrite the metadata exposes instead of keeping stale numbers", async () => {
    const width = 260;
    const message = {
      role: "assistant",
      provider: "ghc",
      model: "gpt-6.1-sol",
      usage: { cost: { total: 0.5 } },
      content: [{ type: "text", text: "Rewritten progress" }],
    };
    const before = fixedLine("turn_end", width).repeat(3);
    const after =
      fixedLine("turn_end", width) +
      fixedLine("message_end", width, { message }) +
      fixedLine("turn_end", width);
    expect(Buffer.byteLength(after)).toBe(Buffer.byteLength(before));
    // A line boundary sits where the counters had consumed the log, so only the metadata differs.
    expect(before.charCodeAt(2 * width - 1)).toBe(0x0a);
    expect(after.charCodeAt(2 * width - 1)).toBe(0x0a);

    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": before,
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);
    await utimes(events, TIME_ONE, TIME_ONE);

    const cold = await store.listRuns();
    expect(cold.runs[0].turns).toBe(3);
    expect(cold.runs[0].costUsd).toBe(0);
    const firstFollow = await store.follow(id);
    expect(firstFollow.events).toEqual([]);

    const seen = io.reads.length;
    await writeFile(events, after, "utf8");
    await utimes(events, TIME_TWO, TIME_TWO);

    const warm = await store.listRuns();
    const secondFollow = await store.follow(id);

    expect(warm.runs[0].turns).toBe(2);
    expect(warm.runs[0].costUsd).toBeCloseTo(0.5, 6);
    expect(warm.runs[0].eventLines).toBe(3);
    expect(warm.runs[0].model.observed.map((usage) => usage.model)).toEqual(["gpt-6.1-sol"]);
    expect(secondFollow.events).toMatchObject([{ role: "assistant", detail: "Rewritten progress" }]);

    const recount = io.reads.slice(seen).filter((read) => read.path === events);
    expect(recount.some((read) => read.position === 0)).toBe(true);
    expect(recount.reduce((total, read) => total + read.bytes, 0)).toBeGreaterThanOrEqual(
      Buffer.byteLength(after),
    );
  });

  it("recounts a same-size replacement and a shrunken log from byte zero", async () => {
    const width = 40;
    const original = fixedLine("turn_end", width).repeat(5);
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": original,
    });
    const { store } = makeStore([222]);
    const events = eventPath(dir);

    const cold = await store.listRuns();
    expect(cold.runs[0].turns).toBe(5);

    const replacement = join(dir, "events.replacement");
    await writeFile(
      replacement,
      fixedLine("turn_end", width) +
        fixedLine("session", width) +
        fixedLine("turn_end", width) +
        fixedLine("session", width) +
        fixedLine("session", width),
      "utf8",
    );
    await rename(replacement, events);

    const seenReplacement = io.reads.length;
    const replaced = await store.listRuns();
    expect(replaced.runs[0].turns).toBe(2);
    expect(replaced.runs[0].eventLines).toBe(5);
    expect(
      io.reads.slice(seenReplacement).some((read) => read.path === events && read.position === 0),
    ).toBe(true);

    await writeFile(events, fixedLine("turn_end", width), "utf8");
    const seenShrink = io.reads.length;
    const shrunk = await store.listRuns();
    expect(shrunk.runs[0].turns).toBe(1);
    expect(shrunk.runs[0].eventLines).toBe(1);
    expect(io.reads.slice(seenShrink).some((read) => read.path === events && read.position === 0)).toBe(
      true,
    );
  });

  it("rebuilds the followed tail when the counting pass detects an in-place splice", async () => {
    const before =
      event({
        type: "tool_execution_start",
        toolCallId: "a",
        toolName: "bash",
        intent: "stale intent",
      }) +
      fixedLine("turn_end", 40, { timestamp: "2026-11-14T00:00:01.000Z" }) +
      fixedLine("turn_end", 40, { timestamp: "2026-11-14T00:00:02.000Z" });
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": before,
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    const cold = await store.follow(id, 10);
    expect(typesOf(cold.events)).toEqual(["tool_execution_start"]);
    expect(cold.summary?.turns).toBe(2);

    // The launcher's splice, written in place and larger than what it replaces: only the boundary
    // the counters consumed — or a marker in the new bytes — says the retained prefix is gone.
    const spliced =
      event({ type: "truncated", dropped_bytes: 5000, retained_bytes: 120 }) +
      event({ type: "turn_end" }) + fixedLine("tool_execution_start", 200, {
        toolName: "read", timestamp: "2026-11-14T00:30:00.000Z",
      });
    expect(Buffer.byteLength(spliced)).toBeGreaterThan(Buffer.byteLength(before));
    expect(spliced.charCodeAt(Buffer.byteLength(before) - 1)).not.toBe(0x0a);
    await writeFile(events, spliced, "utf8");

    const warm = await store.follow(id, 10);
    expect(warm.summary?.turns).toBe(1);
    expect(warm.summary?.eventsTruncated).toBe(true);
    expect(warm.summary?.eventsDroppedBytes).toBe(5000);
    expect(typesOf(warm.events)).toEqual(["truncated", "tool_execution_start"]);
    expect(warm.events[1].at).toBe("2026-11-14T00:30:00.000Z");
    expect(warm.events.some((entry) => entry.intent === "stale intent")).toBe(false);
  });

  it("never publishes an invalidated tail from an append read that resumes after the recount", async () => {
    const before =
      event({
        type: "tool_execution_start",
        toolCallId: "a",
        toolName: "bash",
        intent: "stale intent",
      }) +
      fixedLine("turn_end", 40, { timestamp: "2026-11-14T00:00:01.000Z" }) +
      fixedLine("turn_end", 40, { timestamp: "2026-11-14T00:00:02.000Z" });
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": before,
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    // The warm follow is what leaves the events a later splice removes in the tail cache.
    const warm = await store.follow(id, 10);
    expect(typesOf(warm.events)).toEqual(["tool_execution_start"]);
    expect(warm.summary?.turns).toBe(2);

    const appended = event({ type: "turn_end", timestamp: "2026-11-14T00:10:00.000Z" });
    await appendFile(events, appended, "utf8");
    const oldSize = Buffer.byteLength(before);
    const consumed = oldSize + Buffer.byteLength(appended);

    // A splice written in place and larger than both the log it replaces and the prefix the counting
    // pass consumed: only the byte that prefix called a boundary can report the loss.
    const spliced =
      event({ type: "truncated", dropped_bytes: 5000, retained_bytes: 120 }) +
      event({ type: "turn_end" }) + fixedLine("tool_execution_start", 400, {
        toolName: "read", timestamp: "2026-11-14T00:30:00.000Z",
      });
    expect(Buffer.byteLength(spliced)).toBeGreaterThan(consumed);
    expect(spliced.charCodeAt(consumed - 1)).not.toBe(0x0a);
    // No line boundary between the held size and the splice's last byte, so the held pass's
    // extension read parses no line of its own: what it can show is the prefix it already held.
    expect(spliced.slice(oldSize, -1)).not.toContain("\n");

    // The counting pass's append read and the tail pass's extension read both begin at `oldSize`, so
    // only the order they arrive in tells them apart. The first snaps its bytes before the splice
    // lands, which keeps the counting pass on the log it started with; the second parks the tail
    // pass with that log's prefix in hand. The read at byte 0 is the recount a concurrent follow
    // makes once it finds the consumed boundary gone, and it drops the tail cache on the way there.
    const appendRead = holdRead(events, oldSize, true);
    const extensionRead = holdRead(events, oldSize);
    const recountRead = holdRead(events, 0);

    const older = store.follow(id, 10);
    await appendRead.held;
    await writeFile(events, spliced, "utf8");
    appendRead.release();
    await extensionRead.held;

    const concurrent = store.follow(id, 10);
    await recountRead.held;
    recountRead.release();
    extensionRead.release();
    const [olderFollow, concurrentFollow] = await Promise.all([older, concurrent]);

    // The older pass counted a revision the splice then replaced, and that revision's counters are
    // what its summary may report. Its tail may not be that revision's prefix: published under the
    // spliced file's revision, it would outlive every later poll.
    expect(olderFollow.summary?.turns).toBe(3);
    expect(concurrentFollow.summary?.turns).toBe(1);
    expect(concurrentFollow.summary?.eventsTruncated).toBe(true);
    expect(concurrentFollow.summary?.eventsDroppedBytes).toBe(5000);

    for (const follow of [olderFollow, concurrentFollow]) {
      expect(typesOf(follow.events)).toEqual(["truncated", "tool_execution_start"]);
      expect(follow.events[1].at).toBe("2026-11-14T00:30:00.000Z");
      expect(follow.events.some((entry) => entry.intent === "stale intent")).toBe(false);
      expect(follow.events.some((entry) => entry.at === "2026-11-14T00:10:00.000Z")).toBe(false);
    }

    // The unchanged poll after both is the one that must not keep serving what the splice removed,
    // and the tail it serves has to describe the log its own summary counted.
    const later = await store.follow(id, 10);
    expect(later.events).toEqual(olderFollow.events);
    expect(later.events).toEqual(concurrentFollow.events);
    expect(later.summary).toMatchObject({ turns: 1, toolCalls: 1, eventLines: 3 });
  });

  it("re-reads state, stats, answer and model files when their content changes", async () => {
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": event({ type: "turn_end" }),
      "answer.md": "one\n",
    });
    const { store } = makeStore([222]);

    const cold = await store.listRuns();
    expect(cold.runs[0].state).toBe("running");
    expect(cold.runs[0].liveness).toBe("running");
    expect(cold.runs[0].model.requested).toBe("provider/model");
    expect(cold.runs[0].countersFrom).toBe("events");
    expect(cold.runs[0].answerChars).toBe(4);

    await writeFile(
      join(dir, "state.json"),
      JSON.stringify({
        name: "stage-implement",
        state: "done",
        started: STARTED,
        ended: ENDED,
        duration_s: 300,
        turns: 8,
        tool_calls: 15,
        cost_usd: 0.4,
        model: "ghc/gpt-6.1-sol",
        pid: 111,
        agent_pid: 222,
      }),
      "utf8",
    );
    await writeFile(join(dir, "finalized"), "0", "utf8");
    await writeFile(
      join(dir, "events.stats.json"),
      JSON.stringify({
        total_bytes: 100,
        retained_bytes: 100,
        dropped_bytes: 0,
        truncated: false,
      }),
      "utf8",
    );
    await writeFile(join(dir, "answer.md"), "a longer answer\n", "utf8");

    const warm = await store.listRuns();
    const run = warm.runs[0];
    expect(run.state).toBe("done");
    expect(run.liveness).toBe("settled");
    expect(run.countersFrom).toBe("state");
    expect(run.turns).toBe(8);
    expect(run.toolCalls).toBe(15);
    expect(run.costUsd).toBeCloseTo(0.4, 6);
    expect(run.model.requested).toBe("ghc/gpt-6.1-sol");
    expect(run.answerChars).toBe(16);
    expect(run.warnings).not.toContain("state-missing");
    expect(warm.stats.byState.done).toBe(1);
    expect(warm.stats.turns).toBe(8);
  });

  it("re-reads the answer tail after a same-size rewrite", async () => {
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "answer.md": "one\n",
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const answer = join(dir, "answer.md");
    await utimes(answer, TIME_ONE, TIME_ONE);

    const cold = await store.follow(id);
    expect(cold.answerTail).toBe("one");

    await writeFile(answer, "two\n", "utf8");
    await utimes(answer, TIME_TWO, TIME_TWO);

    const warm = await store.follow(id);
    expect(warm.answerTail).toBe("two");
  });

  it("retries a missing log and a failed read instead of freezing a verdict", async () => {
    const missingDir = await writeRun("crash-without-log", { lock: JSON.stringify({ pid: 555 }) });
    const { store } = makeStore([]);
    const events = eventPath(missingDir);

    const missing = await store.listRuns();
    const missingRun = missing.runs.find((run) => run.slug === "crash-without-log");
    expect(missingRun?.countersFrom).toBe("none");
    expect(missingRun?.warnings).toContain("log-unreadable");

    await writeFile(events, fixedLine("turn_end", 40).repeat(3), "utf8");
    const created = await store.listRuns();
    const createdRun = created.runs.find((run) => run.slug === "crash-without-log");
    expect(createdRun?.countersFrom).toBe("events");
    expect(createdRun?.turns).toBe(3);

    // A run whose first read fails has nothing folded yet, so the failure is reported, and the
    // next pass reads the log from its start rather than remembering a verdict.
    const unreadableDir = await writeRun("unreadable-log", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": fixedLine("turn_end", 40).repeat(3),
    });
    const unreadableEvents = eventPath(unreadableDir);
    io.failOpen.add(unreadableEvents);
    const failed = await store.listRuns();
    const failedRun = failed.runs.find((run) => run.slug === "unreadable-log");
    expect(failedRun?.warnings).toContain("log-unreadable");
    expect(failedRun?.turns).toBeNull();
    const failedFollow = await store.follow(`${DATE}/unreadable-log`);
    expect(failedFollow.found).toBe(true);
    expect(failedFollow.events).toEqual([]);

    io.failOpen.delete(unreadableEvents);
    const recovered = await store.listRuns();
    const recoveredRun = recovered.runs.find((run) => run.slug === "unreadable-log");
    expect(recoveredRun?.warnings).not.toContain("log-unreadable");
    expect(recoveredRun?.turns).toBe(3);
    expect(recoveredRun?.eventLines).toBe(3);
  });

  it("keeps counters and tails exact when callers overlap", async () => {
    const lines = Array.from({ length: 200 }, (_, index) =>
      event({
        type: "tool_execution_start",
        toolCallId: `t${index}`,
        toolName: "read",
        args: { path: `file-${index}` },
        pad: "x".repeat(1000),
      }),
    );
    const log = lines.join("") + event({ type: "turn_end" });
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": log,
      "answer.md": "answer\n",
    });
    const { store } = makeStore([222], { tailLines: 100 });
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    const [listA, followA, followB, listB] = await Promise.all([
      store.listRuns(),
      store.follow(id, 120),
      store.follow(id, 60),
      store.listRuns(),
    ]);
    for (const list of [listA, listB]) {
      expect(list.runs[0].turns).toBe(1);
      expect(list.runs[0].eventLines).toBe(201);
    }
    expect(followA.summary?.eventLines).toBe(201);
    expect(followA.events).toHaveLength(120);
    expect(followB.events).toHaveLength(60);
    expect(followA.events.slice(-60)).toEqual(followB.events);

    await appendFile(events, event({ type: "turn_end" }) + event({
      type: "message_end", message: { role: "assistant", content: [{ type: "text", text: "Finished" }] },
    }), "utf8");
    const [listC, followC, followD] = await Promise.all([
      store.listRuns(),
      store.follow(id, 120),
      store.follow(id, 60),
    ]);
    expect(listC.runs[0].turns).toBe(2);
    expect(listC.runs[0].eventLines).toBe(203);
    expect(followC.events).toHaveLength(120);
    expect(followD.events).toHaveLength(60);
    expect(followC.events.slice(-60)).toEqual(followD.events);
    expect(followC.events[119]).toMatchObject({ role: "assistant", detail: "Finished" });
    expect(followC.events[119].at).toBeNull();
  });

  it("bounds both tails to their byte window and extends them with appended bytes", async () => {
    const huge = fixedLine("tool_execution_start", 400 * 1024, { toolName: "read" });
    const appendedEvent = event({ type: "tool_execution_start", toolName: "bash", timestamp: "2026-11-14T00:00:01.000Z" });
    const answer = `${Array.from({ length: 9000 }, (_, index) => `line ${String(index).padStart(4, "0")}`).join("\n")}\n`;
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": huge,
      "answer.md": answer,
    });
    const { store } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    // The longest tail a caller may ask for, which is the request the window bounds are about.
    const cold = await store.follow(id, 2000);
    // The window is the last 256 KiB, which lies inside the one enormous line: no complete line.
    expect(cold.events).toEqual([]);
    const answerTail = cold.answerTail ?? "";
    const answerLines = answerTail.split("\n");
    expect(answerLines).toHaveLength(2000);
    expect(answerLines[answerLines.length - 1]).toBe("line 8999");
    expect(answerLines[0] > "line 6000").toBe(true);
    expect(Buffer.byteLength(answerTail)).toBeLessThanOrEqual(64 * 1024);

    const seen = io.reads.length;
    await appendFile(events, appendedEvent, "utf8");
    await appendFile(join(dir, "answer.md"), "line 9000\n", "utf8");

    const warm = await store.follow(id, 2000);
    expect(typesOf(warm.events)).toEqual(["tool_execution_start"]);
    expect(warm.events[0].at).toBe("2026-11-14T00:00:01.000Z");
    const extended = warm.answerTail ?? "";
    expect(extended.endsWith("line 9000")).toBe(true);
    expect(extended.split("\n")).toHaveLength(2000);
    expect(Buffer.byteLength(extended)).toBeLessThanOrEqual(64 * 1024);

    // Each file pays only for its own append: the counter probe plus the new bytes, once per reader.
    const added = io.reads.slice(seen);
    expectAppendReads(
      added.filter((read) => read.path === events),
      Buffer.byteLength(huge),
      Buffer.byteLength(huge),
      Buffer.byteLength(appendedEvent),
    );
    const answerReads = added.filter((read) => read.path === join(dir, "answer.md"));
    expect(answerReads.reduce((total, read) => total + read.bytes, 0)).toBeLessThanOrEqual(
      Buffer.byteLength("line 9000\n"),
    );
  });

  it("clears run caches on a root change and on dispose", async () => {
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson": fixedLine("turn_end", 40).repeat(3),
    });
    await writeRun(
      "stage-implement",
      {
        "state.json": STATE_RUNNING,
        lock: LOCK,
        "events.ndjson": fixedLine("turn_end", 40),
      },
      alternate,
    );
    const { store, settings, logs } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = eventPath(dir);

    await store.listRuns();
    await store.follow(id);
    const warmReads = readsOf(events).length;

    settings.runRoot = alternate;
    const other = await store.listRuns();
    expect(other.runRoot).toBe(alternate);
    expect(other.runs[0].turns).toBe(1);
    expect(readsOf(events).length).toBe(warmReads);
    expect(logs.some((message) => message.includes("run root changed"))).toBe(true);

    settings.runRoot = root;
    const seenReturn = io.reads.length;
    const back = await store.listRuns();
    expect(back.runRoot).toBe(root);
    expect(back.runs[0].turns).toBe(3);
    expect(
      io.reads.slice(seenReturn).some((read) => read.path === events && read.position === 0),
    ).toBe(true);

    store.dispose();
    const seenDispose = io.reads.length;
    const afterDispose = await store.listRuns();
    expect(afterDispose.runs[0].turns).toBe(3);
    expect(
      io.reads.slice(seenDispose).some((read) => read.path === events && read.position === 0),
    ).toBe(true);
  });

  it("keeps exact all-run stats across a warmed scan", async () => {
    await writeRun("done-run", {
      "state.json": JSON.stringify({
        name: "done-run",
        state: "done",
        started: STARTED,
        ended: ENDED,
        turns: 4,
        tool_calls: 6,
        cost_usd: 0.25,
        pid: 111,
      }),
      finalized: "0",
      "events.ndjson": event({ type: "turn_end" }),
    });
    await writeRun("running-run", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "events.ndjson":
        event({ type: "turn_end" }) +
        event({ type: "tool_execution_start", toolCallId: "a", toolName: "read" }),
    });
    const { store } = makeStore([222]);

    const cold = await store.listRuns();
    const warm = await store.listRuns();

    expect(cold.stats.total).toBe(2);
    expect(cold.stats.byState.done).toBe(1);
    expect(cold.stats.byState.running).toBe(1);
    expect(cold.stats.turns).toBe(5);
    expect(cold.stats.toolCalls).toBe(7);
    expect(cold.stats.costUsd).toBeCloseTo(0.25, 6);
    expect(warm.stats).toEqual(cold.stats);
    expect(warm.runs).toEqual(cold.runs);
  });
});
