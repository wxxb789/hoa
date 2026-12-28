import type { Stats } from "node:fs";
import { open, realpath, stat, type FileHandle } from "node:fs/promises";
import { isAbsolute, join, relative, resolve, sep } from "node:path";
import type { FollowRunOutput, RunPath } from "../shared/runs";
import { runLineageSchema } from "../shared/runs";
import { activityOf, asRecord, type RunAnswer, type RunFiles, type RunFinalized, type RunLock, type RunStateFile } from "./state";

/**
 * Files the launcher writes into a run directory, named once: every reader and the detail view's
 * path listing come from here, so renaming one is a single edit. `session.id` is read for the
 * session id but is not part of the listing.
 */
const RUN_FILES = {
  state: "state.json",
  answer: "answer.md",
  lock: "lock",
  finalized: "finalized",
  prompt: "prompt.md",
  runnerOut: "runner.out",
  stderr: "stderr.log",
} as const;
const SESSION_FILE = "session.id";
/**
 * The GDD dispatcher's optional lineage sidecar is read with state but not listed in run paths.
 */
const LINEAGE_FILE = "lineage.json";

const ANSWER_TAIL_BYTES = 64 * 1024;
const JSON_READ_BYTES = 1024 * 1024;
const SESSION_READ_BYTES = 4096;
/**
 * The sidecar is one small document; a file past this bound is refused rather than parsed, so a
 * window that cut off its head cannot pass as lineage.
 */
const LINEAGE_READ_BYTES = 4096;
/** A body past this size is re-read each pass rather than held; the run files that matter are small. */
const BODY_CACHE_BYTES = 16 * 1024;
const BODY_CACHE_BUDGET = 16 * 1024 * 1024;
const ANSWER_CACHE_BUDGET = 2 * 1024 * 1024;
const NO_BYTES = Buffer.alloc(0);

/**
 * A file body held by revision: a scan of an untouched run is answered from bytes already read
 * instead of the disk. A hit means the path still names the same file, at the same size, with the
 * same modification and change times — the signals the filesystem offers for "unchanged", whose
 * resolution is the limit rather than a guarantee that the content is equal.
 */
type BodyEntry = {
  dir: string;
  revision: string;
  want: number;
  text: string;
  weight: number;
};

/** The answer file's bounded tail, held the same way: raw bytes that appends extend. */
type AnswerTailState = {
  weight: number;
  identity: string;
  revision: string;
  size: number;
  bytes: Buffer;
  lines: string[] | null;
};

/**
 * A file body: `text` holds the file's last `min(size, want)` bytes decoded, and `size` is the size
 * the file had when it was read — how a caller tells an oversized file from a truncated window.
 */
type FileText =
  | { kind: "missing" }
  | { kind: "unreadable" }
  | { kind: "text"; text: string; size: number };

export function createRunFileReader(log: ((message: string) => void) | undefined, getGeneration: () => number) {
  const bodies = new Map<string, BodyEntry>();
  let bodyWeight = 0;
  const answerTails = new Map<string, AnswerTailState>();
  const answerTailPasses = new Map<string, Promise<AnswerTailState | null>>();

  function clear(): void {
    bodies.clear();
    bodyWeight = 0;
    answerTails.clear();
    answerTailPasses.clear();
  }

  /**
   * Drop cache entries for run directories a scan did not find, so a deleted run takes its caches
   * with it. An entry with a pass in flight is left alone; the next scan retires it.
   */
  function prune(deleted: (dir: string) => boolean): void {
    for (const [path, body] of bodies) {
      if (deleted(body.dir)) dropBody(path);
    }
    for (const [dir] of answerTails) {
      if (deleted(dir) && !answerTailPasses.has(dir)) answerTails.delete(dir);
    }
  }

  /**
   * Read the last `want` bytes of a file, answering an unchanged file from the body cache instead
   * of the disk. An unreadable file is reported rather than thrown so one bad file cannot hide a
   * run. A file past the cache ceiling is read each pass rather than held.
   */
  async function readBody(dir: string, name: string, want: number): Promise<FileText> {
    const started = getGeneration();
    const logicalPath = join(dir, name);
    const target = await resolveContainedFile(dir, name);
    if (!target) {
      if (started === getGeneration()) dropBody(logicalPath);
      return { kind: "missing" };
    }
    const cached = bodies.get(logicalPath);
    let info: Stats;
    try {
      info = await stat(target);
    } catch {
      if (started === getGeneration()) dropBody(logicalPath);
      return { kind: "missing" };
    }
    const revision = revisionOf(info);
    if (cached && cached.revision === revision && cached.want === want) {
      if (bodies.get(logicalPath) === cached) touch(bodies, logicalPath, cached);
      return { kind: "text", text: cached.text, size: info.size };
    }
    const start = Math.max(0, info.size - want);
    const bytes = info.size === 0 ? NO_BYTES : await readRange(target, start, info.size);
    if (bytes === null) {
      if (started === getGeneration()) dropBody(logicalPath);
      return { kind: "unreadable" };
    }
    const text = bytes.toString("utf8");
    if (started === getGeneration()) {
      dropBody(logicalPath);
      if (bytes.length <= BODY_CACHE_BYTES) {
        // Charge both UTF-16 text and keys, with a floor for map/entry overhead.
        const weight = 256 + 2 * (text.length + logicalPath.length + revision.length);
        bodies.set(logicalPath, { dir, revision, want, text, weight });
        bodyWeight += weight;
        while (bodyWeight > BODY_CACHE_BUDGET) dropBody(bodies.keys().next().value!);
      }
    }
    return { kind: "text", text, size: info.size };
  }

  function dropBody(path: string): void {
    const body = bodies.get(path);
    if (body && bodies.delete(path)) bodyWeight -= body.weight;
  }

  /**
   * Read exactly `[from, to)` through one handle. A short read means the file changed while it was
   * being read, so it is not content this caller can describe: it is reported like a failed read
   * and tried again on the next pass.
   */
  async function readRange(path: string, from: number, to: number): Promise<Buffer | null> {
    if (to <= from) return NO_BYTES;
    let handle: FileHandle;
    try {
      handle = await open(path, "r");
    } catch (error) {
      log?.(`${path} unreadable: ${messageOf(error)}`);
      return null;
    }
    try {
      const buffer = Buffer.allocUnsafe(to - from);
      let filled = 0;
      while (filled < buffer.length) {
        const { bytesRead } = await handle.read(buffer, filled, buffer.length - filled, from + filled);
        if (bytesRead <= 0) break;
        filled += bytesRead;
      }
      if (filled < buffer.length) return null;
      return buffer;
    } catch (error) {
      log?.(`${path} unreadable: ${messageOf(error)}`);
      return null;
    } finally {
      await handle.close();
    }
  }

  async function readJson(dir: string, name: string): Promise<{ present: boolean; readable: boolean; value: unknown }> {
    const read = await readBody(dir, name, JSON_READ_BYTES);
    if (read.kind === "missing") return { present: false, readable: false, value: null };
    if (read.kind === "unreadable") return { present: true, readable: false, value: null };
    try {
      return { present: true, readable: true, value: JSON.parse(read.text) };
    } catch {
      return { present: true, readable: false, value: null };
    }
  }

  /**
   * Validate one run's optional lineage sidecar. Every way the sidecar can
   * disappoint — absent, unreadable, larger than the cap, malformed JSON or a value the schema
   * rejects — answers the same way: no lineage. The file annotates the run, so it may never change
   * the run's own state, processes or tails; and a file past the cap is refused rather than parsed,
   * so a document whose head was cut off cannot pass as the run's lineage.
   */
  async function readLineage(dir: string): Promise<FollowRunOutput["lineage"]> {
    const read = await readBody(dir, LINEAGE_FILE, LINEAGE_READ_BYTES);
    if (read.kind !== "text" || read.size > LINEAGE_READ_BYTES) return undefined;
    let value: unknown;
    try {
      value = JSON.parse(read.text);
    } catch {
      return undefined;
    }
    const parsed = runLineageSchema.safeParse(value);
    return parsed.success ? parsed.data : undefined;
  }

  async function fileBytes(dir: string, name: string): Promise<{ exists: boolean; bytes: number | null }> {
    const target = await resolveContainedFile(dir, name);
    if (!target) return { exists: false, bytes: null };
    try {
      return { exists: true, bytes: (await stat(target)).size };
    } catch {
      return { exists: false, bytes: null };
    }
  }

  async function readFiles(dir: string, date: string, slug: string, dirStat: Stats): Promise<RunFiles> {
    const [state, lockJson, finalizedText, answerFile, sessionIdRead, lineage] =
      await Promise.all([
        readJson(dir, RUN_FILES.state),
        readJson(dir, RUN_FILES.lock),
        readJson(dir, RUN_FILES.finalized),
        fileBytes(dir, RUN_FILES.answer),
        readBody(dir, SESSION_FILE, SESSION_READ_BYTES),
        readLineage(dir),
      ]);
    const values = asRecord(state.value) ?? {};
    const stateFile: RunStateFile = { present: state.present, readable: state.readable, values };

    const lockValue = asRecord(lockJson.value);
    const lock: RunLock | null = lockValue
      ? { pid: numberOrNull(lockValue.pid), agentPid: numberOrNull(lockValue.agent_pid) }
      : null;

    const finalized: RunFinalized = finalizedText.present
      ? { present: true, exitCode: parseExitCode(finalizedText.value) }
      : { present: false, exitCode: null };

    const answer: RunAnswer = { exists: answerFile.exists, bytes: answerFile.bytes };
    const sessionId = sessionIdRead.kind === "text" ? sessionIdRead.text.trim() : "";

    return {
      dir,
      date,
      slug,
      state: stateFile,
      lock,
      finalized,
      answer,
      lineage,
      sessionIdFromFile: sessionId ? sessionId.split(/\r?\n/)[0] : null,
      dirModifiedAt: dirStat.mtime.toISOString(),
    };
  }

  function readPaths(dir: string): Promise<RunPath[]> {
    return Promise.all(
      Object.values(RUN_FILES).map(async (name) => {
        const path = join(dir, name);
        const { exists, bytes } = await fileBytes(dir, name);
        return { label: name, path, exists, bytes };
      }),
    );
  }

  /**
   * Bring the answer file's bounded tail up to the file's revision, extending it when the file only
   * grew — the launcher appends to it between observations — while a
   * shrink, a same-size rewrite or a replacement reads its window again. A growing rewrite that is
   * not an append is outside that assumption, which leaves the held prefix describing bytes the
   * file no longer has until a revision that does not merely grow arrives.
   */
  async function materializeAnswerTail(dir: string): Promise<AnswerTailState | null> {
    const path = await resolveContainedFile(dir, RUN_FILES.answer);
    if (!path) {
      answerTails.delete(dir);
      return null;
    }
    let info: Stats;
    try {
      info = await stat(path);
    } catch {
      answerTails.delete(dir);
      return null;
    }
    const revision = revisionOf(info);
    const previous = answerTails.get(dir);
    if (previous && previous.revision === revision) {
      touch(answerTails, dir, previous);
      return previous;
    }
    const identity = identityOf(info);
    if (previous && previous.identity === identity && previous.size < info.size && info.size - previous.size < ANSWER_TAIL_BYTES) {
      const added = await readRange(path, previous.size, info.size);
      if (added === null) return null;
      let bytes = Buffer.concat([previous.bytes, added]);
      if (bytes.length > ANSWER_TAIL_BYTES) {
        const cut = bytes.length - ANSWER_TAIL_BYTES;
        bytes = bytes.subarray(cut);
      }
      return cacheAnswerTail(dir, identity, revision, info.size, bytes);
    }
    const start = Math.max(0, info.size - ANSWER_TAIL_BYTES);
    const bytes = info.size === 0 ? NO_BYTES : await readRange(path, start, info.size);
    if (bytes === null) {
      answerTails.delete(dir);
      return null;
    }
    return cacheAnswerTail(dir, identity, revision, info.size, bytes);
  }

  function cacheAnswerTail(
    dir: string,
    identity: string,
    revision: string,
    size: number,
    bytes: Buffer,
  ): AnswerTailState {
    const state: AnswerTailState = {
      // Include a conservative allowance for the line split and decoded UTF-16 text.
      weight: 256 + 4 * bytes.length,
      identity,
      revision,
      size,
      bytes: Buffer.from(bytes),
      lines: null,
    };
    touch(answerTails, dir, state);
    return state;
  }

  /** The same bounded suffix the window read produced: the last `lines` lines of the answer tail. */
  function answerTextOf(state: AnswerTailState, lines: number): string {
    let parts = state.lines;
    if (parts === null) {
      const split = state.bytes.toString("utf8").split(/\r?\n/);
      if (split.length > 0 && split[split.length - 1] === "") split.pop();
      parts = split;
      state.lines = split;
    }
    return parts.slice(Math.max(0, parts.length - lines)).join("\n");
  }

  /**
   * The live view a follow shows: the last `limit` activity entries `state.json` holds, and the
   * answer tail. The answer tail comes from a revision-checked cache, so a warmed poll of an
   * unchanged run reads no answer bytes and an append costs only the bytes it added.
   */
  async function readTails(
    dir: string,
    state: RunStateFile,
    limit: number,
  ): Promise<Pick<FollowRunOutput, "events" | "answerTail">> {
    const answerTail = await singleFlight(answerTailPasses, dir, () =>
      materializeAnswerTail(dir),
    );
    trimTailCache(answerTails, answerTailPasses, ANSWER_CACHE_BUDGET);
    return {
      events: activityOf(state.values, limit),
      answerTail: answerTail === null ? null : answerTextOf(answerTail, limit),
    };
  }

  return { clear, prune, readFiles, readPaths, readTails };
}

function isWithinRealDir(realDir: string, realPath: string): boolean {
  const rel = relative(realDir, realPath);
  return rel.length > 0 && rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel);
}

/**
 * Resolve a run-directory file against the originally bound canonical `boundDir`.
 * Rejects the read when `boundDir` itself was replaced/retargeted to a different realpath
 * or when the target file resolves outside `boundDir`.
 */
async function resolveContainedFile(boundDir: string, name: string): Promise<string | null> {
  const expectedDir = resolve(boundDir);
  const candidate = join(expectedDir, name);
  const [currentRealDir, realFile] = await Promise.all([
    realpath(expectedDir).catch(() => null),
    realpath(candidate).catch(() => null),
  ]);
  if (!currentRealDir || currentRealDir !== expectedDir) return null;
  if (!realFile || !isWithinRealDir(expectedDir, realFile)) return null;
  return realFile;
}

/** Identity of a file: a replaced file is a different file, whatever its size or times say. */
function identityOf(info: Stats): string {
  return `${info.ino}:${info.birthtimeMs}`;
}

/**
 * Revision of a file's content: its identity, size, and modification and change times. Reuse is
 * allowed only when all of them match, so a log that was appended to, rewritten in place, replaced
 * or shrunk is read again. These are the signals a filesystem offers, not a proof of content
 * equality: where timestamps are coarse (some removable and network filesystems), a same-size
 * rewrite inside one timestamp tick can pass as unchanged, and that revision's cached bytes stand.
 */
export function revisionOf(info: Stats): string {
  return `${identityOf(info)}:${info.size}:${info.mtimeMs}:${info.ctimeMs}`;
}

function touch<K, V>(cache: Map<K, V>, key: K, value: V): void {
  cache.delete(key);
  cache.set(key, value);
}

function trimTailCache<T extends { weight: number }>(
  cache: Map<string, T>, inflight: ReadonlyMap<string, unknown>, budget: number,
): void {
  let weight = 0;
  for (const value of cache.values()) weight += value.weight;
  for (const key of cache.keys()) {
    if (weight <= budget) break;
    if (inflight.has(key)) continue;
    weight -= cache.get(key)!.weight;
    cache.delete(key);
  }
}

/** Run one pass per key at a time: an overlapping caller awaits the pass already in flight. */
function singleFlight<T>(
  inflight: Map<string, Promise<T>>,
  key: string,
  start: () => Promise<T>,
): Promise<T> {
  const running = inflight.get(key);
  if (running) return running;
  const pass = start().finally(() => {
    if (inflight.get(key) === pass) inflight.delete(key);
  });
  inflight.set(key, pass);
  return pass;
}

function parseExitCode(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const parsed = Number.parseInt(value.trim(), 10);
    return Number.isNaN(parsed) ? null : parsed;
  }
  return null;
}

function numberOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) ? value : null;
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
