export type Read = { path: string; position: number; bytes: number };

/**
 * A read the suite parks: `held` reports that a pass is inside it, `release` lets that pass finish
 * it, and `snapshot` runs the real read before parking, so the caller's bytes predate the hold.
 */
export type HeldRead = {
  path: string;
  position: number;
  snapshot: boolean;
  held: Promise<void>;
  /** The mock's side of the hold, which only `holdRead` and the read wrapper touch. */
  gate: Promise<void>;
  /** The wrapper takes the oldest unclaimed entry that fits, and leaves it registered. */
  claimed: boolean;
  arrive(): void;
  release(): void;
};

export type IoTracker = {
  opens: Map<string, number>;
  reads: Read[];
  failOpen: Set<string>;
  failReaddir: Set<string>;
  directories: string[];
  stats: string[];
  holds: HeldRead[];
};

export function createIoTracker(): IoTracker {
  return {
    opens: new Map<string, number>(),
    reads: [] as Read[],
    failOpen: new Set<string>(),
    failReaddir: new Set<string>(),
    directories: [] as string[],
    stats: [] as string[],
    holds: [] as HeldRead[],
  };
}

export function resetIoTracker(io: IoTracker): void {
  io.opens.clear();
  io.reads.length = 0;
  io.failOpen.clear();
  io.failReaddir.clear();
  io.directories.length = 0;
  io.stats.length = 0;
}

export function releaseAllHolds(io: IoTracker): void {
  for (const hold of io.holds.splice(0)) hold.release();
}

export function wrapFsPromises(
  actual: Record<string, unknown>,
  io: IoTracker,
): Record<string, unknown> {
  const realOpen = actual.open as (...args: unknown[]) => Promise<Record<string, unknown>>;
  const countedOpen = async (...args: unknown[]): Promise<unknown> => {
    const path = String(args[0]);
    if (io.failOpen.has(path)) {
      const error: NodeJS.ErrnoException = new Error(`EACCES: injected read failure for ${path}`);
      error.code = "EACCES";
      throw error;
    }
    const handle = await realOpen(...args);
    io.opens.set(path, (io.opens.get(path) ?? 0) + 1);
    return new Proxy(handle, {
      get(target, property) {
        if (property === "read") {
          // The method needs the handle as its receiver: extracted bare, it loses `this`.
          const read = (
            target.read as unknown as (...inner: unknown[]) => Promise<{ bytesRead: number }>
          ).bind(target);
          return async (...readArgs: unknown[]) => {
            const position = typeof readArgs[3] === "number" ? readArgs[3] : -1;
            const hold = io.holds.find(
              (candidate) =>
                !candidate.claimed && candidate.path === path && candidate.position === position,
            );
            if (hold) {
              // A claimed hold stays registered, so cleanup can still open its gate.
              hold.claimed = true;
              if (!hold.snapshot) {
                hold.arrive();
                await hold.gate;
              } else {
                const captured = await read(...readArgs);
                io.reads.push({ path, position, bytes: captured.bytesRead });
                hold.arrive();
                await hold.gate;
                return captured;
              }
            }
            const result = await read(...readArgs);
            io.reads.push({ path, position, bytes: result.bytesRead });
            return result;
          };
        }
        const value = Reflect.get(target, property, target);
        return typeof value === "function"
          ? (value as (...inner: unknown[]) => unknown).bind(target)
          : value;
      },
    });
  };
  const realReaddir = actual.readdir as (...args: unknown[]) => Promise<unknown>;
  const realStat = actual.stat as (...args: unknown[]) => Promise<unknown>;
  return {
    ...actual,
    open: countedOpen,
    async readdir(...args: unknown[]) {
      const path = String(args[0]);
      io.directories.push(path);
      if (io.failReaddir.has(path)) {
        const error: NodeJS.ErrnoException = new Error(
          `EIO: injected directory failure for ${path}`,
        );
        error.code = "EIO";
        throw error;
      }
      return realReaddir(...args);
    },
    async stat(...args: unknown[]) {
      io.stats.push(String(args[0]));
      return realStat(...args);
    },
  };
}

/**
 * Park the next read of `path` that begins at `position` until the test releases it, reporting the
 * arrival on `held`: a pass can be kept inside a read while another pass runs to a chosen point,
 * with no sleep and no assumption about how the platform schedules the two. A `snapshot` hold runs
 * the real read first, which is how a pass is given the bytes of the revision it started on.
 */
export function holdRead(
  io: IoTracker,
  path: string,
  position: number,
  snapshot = false,
): HeldRead {
  let arrive: () => void = () => {};
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const hold: HeldRead = {
    path,
    position,
    snapshot,
    held,
    gate,
    claimed: false,
    arrive: () => arrive(),
    release: () => release(),
  };
  io.holds.push(hold);
  return hold;
}

export const DATE = "2026-11-14";
export const STARTED = "2026-11-14T00:00:00+00:00";
export const ENDED = "2026-11-14T00:05:00+00:00";
export const NOW = Date.parse("2026-11-14T00:10:00.000Z");
/** Two distinct modification times, so a same-size rewrite is distinguishable without a clock race. */
export const TIME_ONE = new Date("2026-11-14T00:20:00.000Z");
export const TIME_TWO = new Date("2026-11-14T01:20:00.000Z");

export const STATE_RUNNING = JSON.stringify({
  name: "stage-implement",
  state: "running",
  started: STARTED,
  model: "provider/model",
  pid: 111,
  agent_pid: 222,
  turns: 1,
});
export const LOCK = JSON.stringify({ pid: 111, agent_pid: 222 });

export function event(payload: Record<string, unknown>): string {
  return `${JSON.stringify(payload)}\n`;
}

/** A JSON line of exactly `width` characters including its newline, so a rewrite can hold the size. */
export function fixedLine(
  type: string,
  width: number,
  extra: Record<string, unknown> = {},
): string {
  const base = JSON.stringify({ ...extra, type, pad: "" });
  const filler = "x".repeat(Math.max(0, width - 1 - base.length));
  return `${JSON.stringify({ ...extra, type, pad: filler })}\n`;
}

export async function writeRun(
  mkdirFn: (p: string, opts: { recursive: boolean }) => Promise<unknown>,
  writeFileFn: (p: string, data: string | Uint8Array) => Promise<unknown>,
  joinFn: (...parts: string[]) => string,
  root: string,
  slug: string,
  files: Record<string, string | Uint8Array>,
  where = root,
  date = DATE,
): Promise<string> {
  const dir = joinFn(where, date, slug);
  await mkdirFn(dir, { recursive: true });
  for (const [name, content] of Object.entries(files)) {
    await writeFileFn(joinFn(dir, name), content);
  }
  return dir;
}

export function readsOf(io: IoTracker, path: string): Read[] {
  return io.reads.filter((read) => read.path === path);
}

export function bytesReadOf(io: IoTracker, path: string): number {
  return readsOf(io, path).reduce((total, read) => total + read.bytes, 0);
}

export function typesOf(events: { type: string }[]): string[] {
  return events.map((entry) => entry.type);
}
