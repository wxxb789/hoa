import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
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

export function withEnv<T>(
  overrides: Record<string, string | undefined>,
  fn: () => T,
): T {
  const previous: Record<string, string | undefined> = {};
  for (const [key, val] of Object.entries(overrides)) {
    previous[key] = process.env[key];
    if (val === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = val;
    }
  }
  try {
    return fn();
  } finally {
    for (const [key, val] of Object.entries(previous)) {
      if (val === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = val;
      }
    }
  }
}

export async function withEnvAsync<T>(
  overrides: Record<string, string | undefined>,
  fn: () => Promise<T>,
): Promise<T> {
  const previous: Record<string, string | undefined> = {};
  for (const [key, val] of Object.entries(overrides)) {
    previous[key] = process.env[key];
    if (val === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = val;
    }
  }
  try {
    return await fn();
  } finally {
    for (const [key, val] of Object.entries(previous)) {
      if (val === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = val;
      }
    }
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

/**
 * Create a real temporary Git repository, linked worktree (`git worktree add`), and
 * simulated git submodule (`.git` file pointing to `.git/modules/sub` without `commondir`).
 */
export function withRealGitWorktreeFixture(
  fn: (paths: { mainDir: string; worktreeDir: string; submoduleDir: string }) => void,
): void {
  const root = mkdtempSync(join(tmpdir(), "hoa-dsv41f-gitwt-"));
  const mainDir = join(root, "main");
  const worktreeDir = join(root, "linked-wt");
  const submoduleDir = join(mainDir, "submod");
  try {
    mkdirSync(mainDir, { recursive: true });
    execFileSync("git", ["init", "-q", "-b", "main"], { cwd: mainDir });
    execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: mainDir });
    execFileSync("git", ["config", "user.name", "Test User"], { cwd: mainDir });
    writeFileSync(join(mainDir, "README.md"), "hello\n", "utf8");
    execFileSync("git", ["add", "README.md"], { cwd: mainDir });
    execFileSync("git", ["commit", "-q", "-m", "init"], { cwd: mainDir });
    execFileSync("git", ["worktree", "add", "-q", "-b", "feat-wt", worktreeDir], { cwd: mainDir });

    // Create a git submodule layout: `.git` file pointing to `../.git/modules/submod` (no commondir).
    const moduleGitDir = join(mainDir, ".git", "modules", "submod");
    mkdirSync(moduleGitDir, { recursive: true });
    writeFileSync(join(moduleGitDir, "HEAD"), "ref: refs/heads/main\n", "utf8");
    mkdirSync(submoduleDir, { recursive: true });
    writeFileSync(join(submoduleDir, ".git"), "gitdir: ../.git/modules/submod\n", "utf8");

    fn({ mainDir, worktreeDir, submoduleDir });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

export async function withRealGitWorktreeFixtureAsync(
  fn: (paths: { mainDir: string; worktreeDir: string; submoduleDir: string }) => Promise<void>,
): Promise<void> {
  const root = mkdtempSync(join(tmpdir(), "hoa-dsv41f-gitwt-"));
  const mainDir = join(root, "main");
  const worktreeDir = join(root, "linked-wt");
  const submoduleDir = join(mainDir, "submod");
  try {
    mkdirSync(mainDir, { recursive: true });
    execFileSync("git", ["init", "-q", "-b", "main"], { cwd: mainDir });
    execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: mainDir });
    execFileSync("git", ["config", "user.name", "Test User"], { cwd: mainDir });
    writeFileSync(join(mainDir, "README.md"), "hello\n", "utf8");
    execFileSync("git", ["add", "README.md"], { cwd: mainDir });
    execFileSync("git", ["commit", "-q", "-m", "init"], { cwd: mainDir });
    execFileSync("git", ["worktree", "add", "-q", "-b", "feat-wt", worktreeDir], { cwd: mainDir });

    const moduleGitDir = join(mainDir, ".git", "modules", "submod");
    mkdirSync(moduleGitDir, { recursive: true });
    writeFileSync(join(moduleGitDir, "HEAD"), "ref: refs/heads/main\n", "utf8");
    mkdirSync(submoduleDir, { recursive: true });
    writeFileSync(join(submoduleDir, ".git"), "gitdir: ../.git/modules/submod\n", "utf8");

    await fn({ mainDir, worktreeDir, submoduleDir });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}
