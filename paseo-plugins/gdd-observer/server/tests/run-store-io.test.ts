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
    await writeRun("live", { "state.json": STATE_RUNNING });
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

  it("reuses finalized summaries but checks for in-place edits on a bounded cadence", async () => {
    const state = join(await writeRun("done", {
      "state.json": '{"name":"done","turns":1}',
      finalized: "0",
    }), "state.json");
    let clock = NOW;
    const { store } = makeStore([], {}, () => clock);
    expect((await store.listRuns()).stats.turns).toBe(1);
    expect(io.stats.filter((path) => path === state)).toHaveLength(1);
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
    const dir = await writeRun("live", { "state.json": STATE_RUNNING });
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
    void dir;
  });

  it("evicts visited tails without changing the followed output", { timeout: 20_000 }, async () => {
    const { store } = makeStore([]);
    const activity = JSON.stringify({ activity: [{ kind: "tool_execution_start", at: STARTED, summary: "read: work" }] });
    const hot = await writeRun("hot", { "state.json": activity, "answer.md": "hot answer\n" });
    const cold = await writeRun("cold", { "state.json": activity, "answer.md": "cold answer\n" });
    const hotFollow = await store.follow(`${DATE}/hot`);
    const coldFollow = await store.follow(`${DATE}/cold`);
    const largeAnswer = "answer\n".repeat(10_000);
    await Promise.all(Array.from({ length: 28 }, (_, i) => writeRun(`visit-${i}`, {
      "state.json": activity, "answer.md": largeAnswer,
    })));
    for (let i = 0; i < 28; i += 1) {
      await store.follow(`${DATE}/hot`);
      await store.follow(`${DATE}/visit-${i}`);
    }
    io.reads.length = 0;
    expect(await store.follow(`${DATE}/hot`)).toEqual(hotFollow);
    expect(readsOf(join(hot, "answer.md"))).toEqual([]);
    expect(await store.follow(`${DATE}/cold`)).toEqual(coldFollow);
    expect(bytesReadOf(join(cold, "answer.md"))).toBeGreaterThan(0);
  });

  it("serves a changed tail length immediately from the same held bytes", async () => {
    const activity = Array.from({ length: 12 }, (_, index) => ({
      kind: "tool_execution_start", at: `2026-11-14T00:00:${String(index).padStart(2, "0")}.000Z`, summary: "read",
    }));
    const answer = `${Array.from({ length: 12 }, (_, index) => `line ${index}`).join("\n")}\n`;
    const dir = await writeRun("stage-implement", {
      "state.json": JSON.stringify({ ...JSON.parse(STATE_RUNNING), activity }),
      lock: LOCK,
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
