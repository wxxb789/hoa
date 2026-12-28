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
  it("re-reads state and answer files when their content changes", async () => {
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "answer.md": "one\n",
    });
    const { store } = makeStore([222]);

    const cold = await store.listRuns();
    expect(cold.runs[0].state).toBe("running");
    expect(cold.runs[0].liveness).toBe("running");
    expect(cold.runs[0].model.requested).toBe("provider/model");
    expect(cold.runs[0].countersFrom).toBe("state");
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

  it("clears run caches on a root change and on dispose", async () => {
    const dir = await writeRun("stage-implement", {
      "state.json": STATE_RUNNING,
      lock: LOCK,
      "answer.md": "root answer\n",
    });
    await writeFile(join(dir, "state.json"), JSON.stringify({ ...JSON.parse(STATE_RUNNING), turns: 3 }), "utf8");
    await writeRun(
      "stage-implement",
      {
        "state.json": STATE_RUNNING,
        lock: LOCK,
      },
      alternate,
    );
    const { store, settings, logs } = makeStore([222]);
    const id = `${DATE}/stage-implement`;
    const events = join(dir, "state.json");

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
    });
    await writeRun("running-run", {
      "state.json": JSON.stringify({ ...JSON.parse(STATE_RUNNING), tool_calls: 1 }),
      lock: LOCK,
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
