import { statSync } from "node:fs";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { loadRules } from "./spec.mjs";
import { trimAscii } from "./model.mjs";

const DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE";
const DEFAULT_DEBUG_VAR = "HOA_DSV41F_DEBUG";
const DEFAULT_TRUTHY_VALUES = new Set(["1", "true", "yes", "on"]);

const DEFAULT_FILE_TOOLS = new Set(["edit", "apply_patch", "write", "write_file", "edit_file"]);
const DEFAULT_EDIT_TOOLS = new Set(["edit", "apply_patch", "edit_file"]);
const DEFAULT_READ_TOOLS = new Set(["read", "read_file", "view_file", "cat"]);
const DEFAULT_PATH_ARG_KEYS = [
  "path",
  "file_path",
  "filePath",
  "target_path",
  "targetPath",
  "filename",
];
const DEFAULT_PATCH_ARG_KEYS = ["input", "patch", "diff"];
const PATCH_FILE_PREFIXES = [
  "*** Update File:",
  "*** Add File:",
  "*** Delete File:",
  "*** Move to:",
];
const MAX_LOOP_TRACKED_SESSIONS = 256;

/**
 * Normalize a tool name to lowercase basename without leading namespace segments.
 *
 * @param {unknown} raw
 * @returns {string}
 */
function normalizeTool(raw) {
  if (typeof raw !== "string") return "";
  const trimmed = trimAscii(raw).toLowerCase();
  if (!trimmed) return "";
  const colonIdx = trimmed.lastIndexOf(":");
  const slashIdx = trimmed.lastIndexOf("/");
  const dotIdx = trimmed.lastIndexOf(".");
  const cut = Math.max(colonIdx, slashIdx, dotIdx);
  return cut >= 0 ? trimmed.slice(cut + 1) : trimmed;
}

/**
 * Return whether `HOA_DSV41F_DEBUG` is truthy (`1` / `true` / `yes` / `on`).
 * Zero overhead when unset.
 *
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {boolean}
 */
export function isDebugEnabled(opts = {}) {
  const env = opts.env ?? process.env;
  const raw = env?.[DEFAULT_DEBUG_VAR];
  if (typeof raw === "string" && DEFAULT_TRUTHY_VALUES.has(trimAscii(raw).toLowerCase())) {
    return true;
  }
  return false;
}

/**
 * Emit a structured one-line diagnostic record to stderr when `HOA_DSV41F_DEBUG=1`.
 * Complete no-op (zero allocations) when debug is off.
 *
 * @param {string} adapter
 * @param {string} event
 * @param {Record<string, unknown>} [fields]
 * @param {{ env?: Record<string, string | undefined>, sink?: (line: string) => void }} [opts]
 */
export function emitDebugLog(adapter, event, fields = {}, opts = {}) {
  if (!isDebugEnabled(opts)) {
    return;
  }
  const payload = {
    source: "dsv41f-enhance",
    adapter,
    event,
    ...fields,
  };
  const line = `[dsv41f-enhance:debug] ${JSON.stringify(payload)}`;
  if (typeof opts.sink === "function") {
    opts.sink(line);
    return;
  }
  if (typeof process !== "undefined" && process.stderr && typeof process.stderr.write === "function") {
    process.stderr.write(`${line}\n`);
  }
}

/**
 * Check whether `cwd` resides inside a linked git worktree (a `.git` *file* rather than a `.git`
 * directory when walking up ancestors). Zero regex; pure filesystem stat check.
 *
 * @param {string | null | undefined} cwd
 * @returns {boolean}
 */
export function isLinkedGitWorktree(cwd) {
  if (typeof cwd !== "string" || trimAscii(cwd).length === 0) {
    return false;
  }
  let current = resolve(trimAscii(cwd));
  for (let depth = 0; depth < 64; depth += 1) {
    const dotGit = join(current, ".git");
    try {
      const st = statSync(dotGit);
      if (st.isFile()) return true;
      if (st.isDirectory()) return false;
    } catch {
      // Not present at this level; walk up.
    }
    const parent = dirname(current);
    if (parent === current) {
      return false;
    }
    current = parent;
  }
  return false;
}

/**
 * Extract structured file path targets from an `edit` / `apply_patch` / `write` tool call's args.
 * Uses explicit key lookup and exact line-prefix matching on `apply_patch` headers — zero regex.
 *
 * @param {unknown} args
 * @param {{ pathArgKeys?: string[], patchArgKeys?: string[] }} [spec]
 * @returns {string[]}
 */
export function extractFileToolPaths(args, spec = {}) {
  const pathKeys = Array.isArray(spec.pathArgKeys) ? spec.pathArgKeys : DEFAULT_PATH_ARG_KEYS;
  const patchKeys = Array.isArray(spec.patchArgKeys) ? spec.patchArgKeys : DEFAULT_PATCH_ARG_KEYS;
  /** @type {string[]} */
  const paths = [];

  /** @param {string} raw */
  function pushPath(raw) {
    const cleaned = trimAscii(raw);
    if (cleaned.length > 0 && !paths.includes(cleaned)) {
      paths.push(cleaned);
    }
  }

  /** @param {string} patchText */
  function scanPatchHeaders(patchText) {
    const lines = patchText.split("\n");
    for (const rawLine of lines) {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      for (const prefix of PATCH_FILE_PREFIXES) {
        if (line.startsWith(prefix)) {
          pushPath(line.slice(prefix.length));
          break;
        }
      }
    }
  }

  if (typeof args === "string") {
    scanPatchHeaders(args);
    return paths;
  }

  if (!args || typeof args !== "object") {
    return paths;
  }

  const rec = /** @type {Record<string, unknown>} */ (args);
  for (const key of pathKeys) {
    const val = rec[key];
    if (typeof val === "string") {
      pushPath(val);
    }
  }
  for (const key of patchKeys) {
    const val = rec[key];
    if (typeof val === "string") {
      scanPatchHeaders(val);
    }
  }
  return paths;
}

/**
 * Determine whether a file path is absolute (POSIX `/...`, Windows `C:\...` / `C:/...`, or UNC `\\...`).
 * Uses `path.isAbsolute` plus cross-platform drive-letter prefix check (zero regex).
 *
 * @param {string} filePath
 * @returns {boolean}
 */
function isCrossPlatformAbsolute(filePath) {
  if (isAbsolute(filePath)) return true;
  if (filePath.startsWith("/") || filePath.startsWith("\\\\")) return true;
  if (filePath.length >= 3 && filePath[1] === ":" && (filePath[2] === "\\" || filePath[2] === "/")) {
    const code = filePath.charCodeAt(0);
    if ((code >= 0x41 && code <= 0x5a) || (code >= 0x61 && code <= 0x7a)) {
      return true;
    }
  }
  return false;
}

/**
 * Inspect `edit` / `apply_patch` / `write` calls for relative file paths inside a linked git worktree.
 * Blocks with a single actionable sentence naming the resolved absolute path.
 *
 * @param {string} toolName
 * @param {unknown} args
 * @param {string | null | undefined} cwd
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {{ action: "allow" } | { action: "block", ruleId: string, reason: string }}
 */
export function inspectWorktreeRelativePath(toolName, args, cwd, opts = {}) {
  const env = opts.env ?? process.env;
  const disableRaw = env?.[DEFAULT_DISABLE_VAR];
  if (
    typeof disableRaw === "string" &&
    DEFAULT_TRUTHY_VALUES.has(trimAscii(disableRaw).toLowerCase())
  ) {
    return { action: "allow" };
  }

  const normalized = normalizeTool(toolName);
  if (!normalized || typeof cwd !== "string" || trimAscii(cwd).length === 0) {
    return { action: "allow" };
  }

  const rules = loadRules(opts.specDir, env);
  const wtSpec = rules.guard?.rules?.worktreePath ?? {};
  const fileTools = new Set(
    Array.isArray(wtSpec.fileTools) ? wtSpec.fileTools.map((t) => String(t).toLowerCase()) : DEFAULT_FILE_TOOLS,
  );
  if (!fileTools.has(normalized)) {
    return { action: "allow" };
  }

  const targets = extractFileToolPaths(args, wtSpec);
  if (targets.length === 0) {
    return { action: "allow" };
  }

  const relativeTarget = targets.find((p) => !isCrossPlatformAbsolute(p));
  if (!relativeTarget) {
    return { action: "allow" };
  }

  if (!isLinkedGitWorktree(cwd)) {
    return { action: "allow" };
  }

  const ruleId = typeof wtSpec.ruleId === "string" && wtSpec.ruleId ? wtSpec.ruleId : "WT1";
  const resolvedAbs = resolve(trimAscii(cwd), relativeTarget);
  return {
    action: "block",
    ruleId,
    reason: `Linked git worktree detected: pass the absolute path "${resolvedAbs}" instead of relative "${relativeTarget}" to ${normalized}.`,
  };
}

/**
 * Create a per-session edit/patch retry loop-breaker tracker.
 *
 * Tracks consecutive failed/blocked `edit`/`apply_patch` attempts targeting the same file path
 * without an intervening `read` (or successful edit / different file). Once consecutive failures
 * reach `maxConsecutiveAttempts` (default 3), blocks further blind retries with a crisp
 * stop-and-re-read/report steering message.
 *
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 */
export function createEditLoopBreaker(opts = {}) {
  /** @type {Map<string, Map<string, number>>} */
  const sessionFailures = new Map();

  function loadLoopConfig() {
    const env = opts.env ?? process.env;
    const rules = loadRules(opts.specDir, env);
    const spec = rules.guard?.rules?.editLoop ?? {};
    const wtSpec = rules.guard?.rules?.worktreePath ?? {};
    return {
      ruleId: typeof spec.ruleId === "string" && spec.ruleId ? spec.ruleId : "LP1",
      editTools: new Set(
        Array.isArray(spec.editTools) ? spec.editTools.map((t) => String(t).toLowerCase()) : DEFAULT_EDIT_TOOLS,
      ),
      readTools: new Set(
        Array.isArray(spec.readTools) ? spec.readTools.map((t) => String(t).toLowerCase()) : DEFAULT_READ_TOOLS,
      ),
      maxConsecutiveAttempts:
        typeof spec.maxConsecutiveAttempts === "number" && spec.maxConsecutiveAttempts > 0
          ? spec.maxConsecutiveAttempts
          : 3,
      message:
        typeof spec.message === "string" && spec.message.trim().length > 0
          ? spec.message.trim()
          : "Stop retrying failed edits on the same file; re-read the exact current lines or report the concrete blocker with evidence.",
      pathArgKeys: wtSpec.pathArgKeys,
      patchArgKeys: wtSpec.patchArgKeys,
    };
  }

  /**
   * @param {string} rawPath
   * @param {string | null | undefined} cwd
   */
  function canonicalizePath(rawPath, cwd) {
    const resolved =
      typeof cwd === "string" && trimAscii(cwd).length > 0 && !isCrossPlatformAbsolute(rawPath)
        ? resolve(trimAscii(cwd), rawPath)
        : rawPath;
    return resolved.replaceAll("\\", "/").toLowerCase();
  }

  /** @param {string} sessionKey */
  function getSessionMap(sessionKey) {
    let map = sessionFailures.get(sessionKey);
    if (!map) {
      if (sessionFailures.size >= MAX_LOOP_TRACKED_SESSIONS) {
        const oldest = sessionFailures.keys().next().value;
        if (oldest !== undefined) sessionFailures.delete(oldest);
      }
      map = new Map();
      sessionFailures.set(sessionKey, map);
    }
    return map;
  }

  return {
    /**
     * Check before a tool executes. Also clears failure streaks for any path being read.
     *
     * @param {string} sessionKey
     * @param {string} toolName
     * @param {unknown} args
     * @param {string | null | undefined} [cwd]
     * @returns {{ action: "allow" } | { action: "block", ruleId: string, reason: string }}
     */
    beforeToolCall(sessionKey, toolName, args, cwd) {
      const cfg = loadLoopConfig();
      const normalized = normalizeTool(toolName);
      if (!normalized) return { action: "allow" };

      const targets = extractFileToolPaths(args, cfg);
      const map = sessionFailures.get(sessionKey);

      if (cfg.readTools.has(normalized)) {
        if (map && targets.length > 0) {
          for (const t of targets) {
            map.delete(canonicalizePath(t, cwd));
          }
        }
        return { action: "allow" };
      }

      if (!cfg.editTools.has(normalized) || targets.length === 0 || !map) {
        return { action: "allow" };
      }

      for (const t of targets) {
        const key = canonicalizePath(t, cwd);
        const count = map.get(key) ?? 0;
        if (count >= cfg.maxConsecutiveAttempts) {
          return {
            action: "block",
            ruleId: cfg.ruleId,
            reason: `[${count} consecutive failed/blocked ${normalized} attempts on "${t}"] ${cfg.message}`,
          };
        }
      }

      return { action: "allow" };
    },

    /**
     * Record the outcome of an `edit`/`apply_patch` call (`failed: true` increments per-file streak;
     * `failed: false` resets the streak on progress).
     *
     * @param {string} sessionKey
     * @param {string} toolName
     * @param {unknown} args
     * @param {boolean} failed
     * @param {string | null | undefined} [cwd]
     */
    recordOutcome(sessionKey, toolName, args, failed, cwd) {
      const cfg = loadLoopConfig();
      const normalized = normalizeTool(toolName);
      if (!cfg.editTools.has(normalized)) return;
      const targets = extractFileToolPaths(args, cfg);
      if (targets.length === 0) return;

      const map = getSessionMap(sessionKey);
      for (const t of targets) {
        const key = canonicalizePath(t, cwd);
        if (failed) {
          map.set(key, (map.get(key) ?? 0) + 1);
        } else {
          map.delete(key);
        }
      }
    },

    /** @param {string} sessionKey */
    clearSession(sessionKey) {
      sessionFailures.delete(sessionKey);
    },
  };
}
