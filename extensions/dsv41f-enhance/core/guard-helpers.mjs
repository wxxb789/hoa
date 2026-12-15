/**
 * Shell pipeline/stage analysis and script/argument inspection helpers for core/guard.mjs.
 */

const PIPELINE_SPLIT_OPS = new Set([";", "&&", "||", "&", "\n"]);
const STDOUT_REDIRECT_OPS = new Set([">", ">>", "1>", "1>>", "&>", "&>>"]);
const ALL_REDIRECT_OPS = new Set([">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", "<"]);
const ENV_ASSIGN_RE = /^[A-Za-z_][A-Za-z0-9_]*=/;
const GIT_FLAGS_WITH_VALUE = new Set(["-C", "-c", "--git-dir", "--work-tree", "--namespace"]);
const GO_FLAGS_WITH_VALUE = new Set(["-C"]);
const ASCII_TRIM_RE = /^[ \t\r\n]+|[ \t\r\n]+$/g;
const SEARCH_VALUE_FLAGS = new Set([
  "-A",
  "-B",
  "-C",
  "-m",
  "--max-count",
  "-t",
  "--type",
  "-T",
  "--type-not",
  "-g",
  "--glob",
  "--iglob",
  "-j",
  "--threads",
  "--color",
  "--colors",
  "--encoding",
  "-r",
  "--replace",
  "-M",
  "--max-columns",
  "--max-depth",
  "--max-filesize",
  "--context",
  "--sort",
  "--sortr",
  "--ignore-file",
  "--config",
  "--pre",
  "--path-separator",
]);
export const DEFAULT_TEMP_TEXT_FLAGS = {
  git: ["-m", "--message", "--grep", "-S", "-G"],
  gh: ["-t", "--title", "-b", "--body", "-n", "--notes"],
};

/**
 * Trim leading and trailing ASCII whitespace (` `, `\t`, `\r`, `\n`) only,
 * keeping JS and Python parity on Unicode characters like U+FEFF and U+0085.
 *
 * @param {string} value
 * @returns {string}
 */
export function trimAscii(value) {
  return value.replace(ASCII_TRIM_RE, "");
}

/**
 * Strip namespace prefixes (e.g. `default_api:run_command`, `tools/bash`) and lowercase.
 *
 * @param {string} toolName
 * @returns {string}
 */
export function normalizeToolName(toolName) {
  const trimmed = trimAscii(toolName).toLowerCase();
  const lastSep = Math.max(trimmed.lastIndexOf(":"), trimmed.lastIndexOf("/"));
  return lastSep >= 0 ? trimmed.slice(lastSep + 1) : trimmed;
}

/**
 * Normalize a command executable token to its lowercase basename without `.exe`.
 *
 * @param {string} raw
 * @returns {string}
 */
function commandBasename(raw) {
  const normalized = raw.replace(/\\/g, "/");
  const base = normalized.slice(normalized.lastIndexOf("/") + 1).toLowerCase();
  return base.endsWith(".exe") ? base.slice(0, -4) : base;
}

/**
 * Extract the command string from various harness tool argument shapes.
 *
 * @param {unknown} args
 * @param {string[]} commandArgKeys
 * @returns {string}
 */
export function extractCommandString(args, commandArgKeys) {
  if (typeof args === "string") {
    const trimmed = trimAscii(args);
    if (trimmed.startsWith("{")) {
      try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          return extractCommandString(parsed, commandArgKeys);
        }
      } catch {
        // Fall through to raw string.
      }
    }
    return args;
  }

  if (args && typeof args === "object" && !Array.isArray(args)) {
    const record = /** @type {Record<string, unknown>} */ (args);
    for (const key of commandArgKeys) {
      const val = record[key];
      if (typeof val === "string" && trimAscii(val).length > 0) {
        return val;
      }
    }
  }

  return "";
}

/**
 * Split flat tokens into pipelines (separated by `;`, `&&`, `||`, `&`, `\n`),
 * each composed of pipe-separated (`|`) command stages.
 * Respects multiline pipe continuations (`|` followed by one or more `\n`).
 *
 * @param {Array<any>} tokens
 */
export function splitPipelines(tokens) {
  const pipelines = [];
  let currentPipeline = [];
  let currentStage = [];
  let expectPipeStage = false;

  for (const tok of tokens) {
    if (tok.kind === "operator" && tok.text === "\n") {
      if (expectPipeStage) {
        continue;
      }
      if (currentStage.length > 0) {
        currentPipeline.push(currentStage);
        currentStage = [];
      }
      if (currentPipeline.length > 0) {
        pipelines.push(currentPipeline);
        currentPipeline = [];
      }
      continue;
    }

    if (tok.kind === "operator" && PIPELINE_SPLIT_OPS.has(tok.text)) {
      expectPipeStage = false;
      if (currentStage.length > 0) {
        currentPipeline.push(currentStage);
        currentStage = [];
      }
      if (currentPipeline.length > 0) {
        pipelines.push(currentPipeline);
        currentPipeline = [];
      }
      continue;
    }

    if (tok.kind === "operator" && tok.text === "|") {
      if (currentStage.length > 0) {
        currentPipeline.push(currentStage);
        currentStage = [];
      }
      expectPipeStage = true;
      continue;
    }

    expectPipeStage = false;
    currentStage.push(tok);
  }

  if (currentStage.length > 0) {
    currentPipeline.push(currentStage);
  }
  if (currentPipeline.length > 0) {
    pipelines.push(currentPipeline);
  }
  return pipelines;
}

/**
 * Analyze a single pipe stage into command metadata, arguments, redirections, and heredocs.
 *
 * @param {Array<any>} stageTokens
 * @param {Set<string>} wrapperCommands
 */
export function analyzeStage(stageTokens, wrapperCommands) {
  const words = [];
  const stdoutRedirectTargets = [];
  const allRedirectTargets = [];
  const heredocBodies = [];
  let hasStderrToStdout = false;
  let hasHeredoc = false;

  for (let idx = 0; idx < stageTokens.length; idx += 1) {
    const tok = stageTokens[idx];
    if (tok.kind === "heredoc") {
      heredocBodies.push(tok.value);
      continue;
    }
    if (tok.kind === "operator") {
      if (tok.text === "2>&1" || tok.text === "&>" || tok.text === "&>>") {
        hasStderrToStdout = true;
      }
      if (tok.text === "<<" || tok.text === "<<-") {
        hasHeredoc = true;
        if (idx + 1 < stageTokens.length && stageTokens[idx + 1].kind === "word") {
          idx += 1;
        }
        continue;
      }
      if (ALL_REDIRECT_OPS.has(tok.text)) {
        if (idx + 1 < stageTokens.length && stageTokens[idx + 1].kind === "word") {
          const targetToken = stageTokens[idx + 1];
          allRedirectTargets.push(targetToken.value);
          if (STDOUT_REDIRECT_OPS.has(tok.text)) {
            stdoutRedirectTargets.push(targetToken);
          }
          idx += 1;
        }
      }
      continue;
    }
    words.push(tok);
  }

  let cmdIndex = 0;
  while (cmdIndex < words.length) {
    const w = words[cmdIndex].value;
    if (ENV_ASSIGN_RE.test(w)) {
      cmdIndex += 1;
      continue;
    }
    const base = commandBasename(w);
    if (wrapperCommands.has(base)) {
      cmdIndex += 1;
      while (cmdIndex < words.length && words[cmdIndex].value.startsWith("-")) {
        cmdIndex += 1;
      }
      continue;
    }
    break;
  }

  const rawCmd = cmdIndex < words.length ? commandBasename(words[cmdIndex].value) : "";
  let effectiveCmd = rawCmd;
  let argStart = cmdIndex + 1;

  if (rawCmd === "uv" && argStart < words.length && words[argStart].value === "run") {
    let probe = argStart + 1;
    while (probe < words.length && words[probe].value.startsWith("-")) {
      const flag = words[probe].value;
      probe += 1;
      if (
        (flag === "--project" || flag === "--with" || flag === "--python" || flag === "--directory") &&
        probe < words.length
      ) {
        probe += 1;
      }
    }
    if (probe < words.length) {
      effectiveCmd = commandBasename(words[probe].value);
      argStart = probe + 1;
    }
  }

  let subcommand = "";
  let subcommandIndex = -1;
  let subIdx = argStart;
  while (subIdx < words.length) {
    const val = words[subIdx].value;
    if (val.startsWith("-")) {
      if (effectiveCmd === "git" && GIT_FLAGS_WITH_VALUE.has(val) && subIdx + 1 < words.length) {
        subIdx += 2;
        continue;
      }
      if (effectiveCmd === "go" && GO_FLAGS_WITH_VALUE.has(val) && subIdx + 1 < words.length) {
        subIdx += 2;
        continue;
      }
      subIdx += 1;
      continue;
    }
    subcommand = val.toLowerCase();
    subcommandIndex = subIdx;
    break;
  }

  return {
    words,
    rawCmd,
    cmdName: effectiveCmd,
    argStart,
    subcommand,
    subcommandIndex,
    stdoutRedirectTargets,
    allRedirectTargets,
    heredocBodies,
    hasStderrToStdout,
    hasHeredoc,
  };
}

/**
 * Return true when a word token represents an unquoted shell word with no
 * escape-removed characters (so PowerShell `$null` expands as a variable
 * rather than a literal filename like `'$null'`, `"$null"`, or `` `$null ``).
 *
 * @param {any} target
 * @returns {boolean}
 */
function isUnquotedNullTargetToken(target) {
  if (!target || typeof target !== "object" || !Array.isArray(target.spans) || target.spans.length === 0) {
    return false;
  }
  return target.spans.every((span) => span.quote === "none" && span.raw === span.value);
}

/**
 * @param {string | { value: string, spans?: Array<{ quote: string, raw: string, value: string }> }} target
 * @param {Set<string>} nullTargets
 * @param {Set<string>} [unquotedNullTargets]
 */
export function isNullTarget(target, nullTargets, unquotedNullTargets = undefined) {
  const value = typeof target === "string" ? target : target.value;
  const normalized = trimAscii(value).toLowerCase();
  if (nullTargets.has(normalized)) {
    return true;
  }
  if (unquotedNullTargets && unquotedNullTargets.has(normalized)) {
    return isUnquotedNullTargetToken(target);
  }
  return false;
}

/**
 * Check whether a string references a hardcoded `/tmp/` path.
 *
 * @param {string} value
 * @param {string} prefix
 */
export function containsHardcodedTempPath(value, prefix) {
  const clean = trimAscii(value);
  const bare = prefix.endsWith("/") ? prefix.slice(0, -1) : prefix;
  if (clean === bare || clean.startsWith(prefix)) {
    return true;
  }
  if (clean.includes(`=${prefix}`) || clean.endsWith(`=${bare}`)) {
    return true;
  }
  return false;
}

/**
 * Extract inline script payloads (`-c`, `-e`, `--eval`) from a script runner stage.
 *
 * @param {ReturnType<typeof analyzeStage>} stage
 * @param {Set<string>} inlineFlags
 */
export function extractInlineScripts(stage, inlineFlags) {
  const payloads = [...stage.heredocBodies];
  let hasInlineFlag = false;
  for (let idx = stage.argStart; idx < stage.words.length; idx += 1) {
    const val = stage.words[idx].value;
    if (inlineFlags.has(val)) {
      hasInlineFlag = true;
      if (idx + 1 < stage.words.length) {
        payloads.push(stage.words[idx + 1].value);
        idx += 1;
      }
      continue;
    }
    for (const flag of inlineFlags) {
      if (val.startsWith(`${flag}=`)) {
        hasInlineFlag = true;
        payloads.push(val.slice(flag.length + 1));
      }
    }
  }
  return { hasInlineFlag, payloads };
}

/**
 * Evaluate arguments of a grep/rg-style search command token-by-token:
 * only the search pattern token (first positional arg or `-e`/`--regexp` value)
 * is exempt from `/tmp/` blocking; real file paths and `-f`/`--file` targets are checked.
 *
 * @param {Array<{ value: string }>} words
 * @param {number} startIdx
 * @param {string} tempPrefix
 * @returns {boolean}
 */
export function searchArgsHaveTempPath(words, startIdx, tempPrefix) {
  let sawExplicitPattern = false;
  let consumedPositionalPattern = false;
  let afterDoubleDash = false;

  // Pre-scan flags before `--` so `rg <path> --files` or `rg <path> -e pat`
  // does not misclassify the leading path as an exempt positional pattern.
  for (let idx = startIdx; idx < words.length; idx += 1) {
    const val = words[idx].value;
    if (val === "--") {
      break;
    }
    if (val === "--files") {
      sawExplicitPattern = true;
      break;
    }
    if (val === "-e" || val === "--regexp" || val === "-f" || val === "--file") {
      sawExplicitPattern = true;
      idx += 1;
      continue;
    }
    if (
      val.startsWith("--regexp=") ||
      (val.startsWith("-e") && val.length > 2) ||
      val.startsWith("--file=") ||
      (val.startsWith("-f") && val.length > 2)
    ) {
      sawExplicitPattern = true;
      continue;
    }
    if (SEARCH_VALUE_FLAGS.has(val) && idx + 1 < words.length) {
      idx += 1;
    }
  }

  for (let idx = startIdx; idx < words.length; idx += 1) {
    const val = words[idx].value;
    if (!afterDoubleDash) {
      if (val === "--") {
        afterDoubleDash = true;
        continue;
      }
      if (val === "--files") {
        // `rg --files <path>` takes no search pattern; every positional arg is a path.
        sawExplicitPattern = true;
        continue;
      }
      if (val === "-e" || val === "--regexp") {
        sawExplicitPattern = true;
        idx += 1;
        continue;
      }
      if (val.startsWith("--regexp=") || (val.startsWith("-e") && val.length > 2)) {
        sawExplicitPattern = true;
        continue;
      }
      if (val === "-f" || val === "--file") {
        sawExplicitPattern = true;
        if (idx + 1 < words.length) {
          if (containsHardcodedTempPath(words[idx + 1].value, tempPrefix)) {
            return true;
          }
          idx += 1;
        }
        continue;
      }
      if (val.startsWith("--file=")) {
        sawExplicitPattern = true;
        if (containsHardcodedTempPath(val, tempPrefix)) {
          return true;
        }
        continue;
      }
      if (val.startsWith("-f") && val.length > 2) {
        sawExplicitPattern = true;
        if (containsHardcodedTempPath(val.slice(2), tempPrefix)) {
          return true;
        }
        continue;
      }
      if (val.startsWith("-")) {
        if (containsHardcodedTempPath(val, tempPrefix)) {
          return true;
        }
        if (SEARCH_VALUE_FLAGS.has(val) && idx + 1 < words.length) {
          if (containsHardcodedTempPath(words[idx + 1].value, tempPrefix)) {
            return true;
          }
          idx += 1;
        }
        continue;
      }
    }

    if (!sawExplicitPattern && !consumedPositionalPattern) {
      consumedPositionalPattern = true;
      continue;
    }
    if (containsHardcodedTempPath(val, tempPrefix)) {
      return true;
    }
  }

  return false;
}

/**
 * Evaluate a single stage's arguments individually for hardcoded `/tmp/` paths,
 * exempting only search patterns and prose/message flag values rather than the
 * entire command line.
 *
 * @param {ReturnType<typeof analyzeStage>} stage
 * @param {string} tempPrefix
 * @param {Set<string>} tempExemptCmds
 * @param {Record<string, string[]>} tempExemptSub
 * @param {Record<string, string[]>} tempTextFlags
 * @returns {boolean}
 */
export function stageHasDisallowedTempPath(
  stage,
  tempPrefix,
  tempExemptCmds,
  tempExemptSub,
  tempTextFlags,
) {
  for (let idx = 0; idx < Math.min(stage.argStart, stage.words.length); idx += 1) {
    if (containsHardcodedTempPath(stage.words[idx].value, tempPrefix)) {
      return true;
    }
  }

  if (tempExemptCmds.has(stage.cmdName)) {
    return searchArgsHaveTempPath(stage.words, stage.argStart, tempPrefix);
  }

  const exemptSubs = tempExemptSub[stage.cmdName];
  if (
    Array.isArray(exemptSubs) &&
    exemptSubs.includes(stage.subcommand) &&
    stage.subcommandIndex >= 0
  ) {
    for (let idx = stage.argStart; idx < stage.subcommandIndex; idx += 1) {
      if (containsHardcodedTempPath(stage.words[idx].value, tempPrefix)) {
        return true;
      }
    }
    if (stage.cmdName === "git" && stage.subcommand === "grep") {
      return searchArgsHaveTempPath(stage.words, stage.subcommandIndex + 1, tempPrefix);
    }

    const textFlagList =
      tempTextFlags[stage.cmdName] ??
      DEFAULT_TEMP_TEXT_FLAGS[/** @type {"git" | "gh"} */ (stage.cmdName)] ??
      [];
    const textFlagSet = new Set(textFlagList);
    const shortTextFlags = textFlagList.filter((f) => f.length === 2 && f.startsWith("-"));
    const longTextFlags = textFlagList.filter((f) => f.startsWith("--"));

    for (let idx = stage.subcommandIndex + 1; idx < stage.words.length; idx += 1) {
      const val = stage.words[idx].value;
      if (textFlagSet.has(val)) {
        idx += 1;
        continue;
      }
      if (longTextFlags.some((flag) => val.startsWith(`${flag}=`))) {
        continue;
      }
      if (shortTextFlags.some((flag) => val.startsWith(flag) && val.length > 2)) {
        continue;
      }
      if (containsHardcodedTempPath(val, tempPrefix)) {
        return true;
      }
    }
    return false;
  }

  for (let idx = stage.argStart; idx < stage.words.length; idx += 1) {
    if (containsHardcodedTempPath(stage.words[idx].value, tempPrefix)) {
      return true;
    }
  }
  return false;
}
