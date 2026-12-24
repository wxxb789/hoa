import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

function restore(key: string, value: string | undefined): void {
  if (value === undefined) delete process.env[key];
  else process.env[key] = value;
}

export async function withEnv(key: string, value: string, run: () => unknown): Promise<void> {
  const old = process.env[key];
  process.env[key] = value;
  try {
    await run();
  } finally {
    restore(key, old);
  }
}

export async function withTemp(run: (dir: string) => unknown): Promise<void> {
  const dir = mkdtempSync(join(tmpdir(), "hoa-flash-test-"));
  try {
    await run(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
