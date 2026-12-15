import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const TESTS_DIR = fileURLToPath(new URL(".", import.meta.url));
export const PKG_ROOT = resolve(TESTS_DIR, "..");

export function withTempWorkspace(files: string[], fn: (dir: string) => void): void {
  const dir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-test-"));
  try {
    for (const rel of files) {
      writeFileSync(join(dir, rel), "", "utf8");
    }
    fn(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

export async function withTempWorkspaceAsync(
  files: string[],
  fn: (dir: string) => Promise<void>,
): Promise<void> {
  const dir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-test-"));
  try {
    for (const rel of files) {
      writeFileSync(join(dir, rel), "", "utf8");
    }
    await fn(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
