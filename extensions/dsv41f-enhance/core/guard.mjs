import { parseShellQuotes } from "./lexer.mjs";
import { loadRules } from "./spec.mjs";

const PIPELINE_SPLIT_OPS = new Set([";", "&&", "||", "&", "\n"]);
const STDOUT_REDIRECT_OPS = new Set([">", ">>", "1>", "1>>", "&>", "&>>"]);
const ALL_REDIRECT_OPS = new Set([">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", "<"]);
const ENV_ASSIGN_RE = /^[A-Za-z_][A-Za-z0-9_]*=/;
const GIT_FLAGS_WITH_VALUE = new Set(["-C", "-c", "--git-dir", "--work-tree", "--namespace"]);
const DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE";
const DEFAULT_TRUTHY_VALUES = new Set(["1", "true", "yes", "on"]);
const POWERSHELL_TOOLS = new Set(["pwsh", "powershell"]);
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
const DEFAULT_TEMP_TEXT_FLAGS = {
  git: ["-m", "--message", "--grep", "-S", "-G"],
  gh: ["-t", "--title", "-b", "--body", "-n", "--notes"],
};

/**
 * Strip namespace prefixes (e.g. `default_api:run_command`, `tools/bash`) and lowercase.
 *
 * @param {string} toolName
 * @returns {string}
 */
function normalizeToolName(toolName) {
  const trimmed = toolName.trim().toLowerCase();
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
function extractCommandString(args, commandArgKeys) {
  if (typeof args === "string") {
    const trimmed = args.trim();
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
      if (typeof val === "string" && val.trim().length > 0) {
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
 * @param {ReturnType<typeof parseShellQuotes>} tokens
 */
function splitPipelines(tokens) {
  const pipelines = [];
  let currentPipeline = [];
  let currentStage = [];
  let expectPipeStage = false;

  for (const tok of tokens) {
    if (tok.kind === "operator" && tok.text === "\n") {
      if (expectPipeStage) {
        // Newline immediately after `|` continues the same pipeline onto the next line.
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
 * @param {ReturnType<typeof parseShellQuotes>} stageTokens
 * @param {Set<string>} wrapperCommands
 */
function analyzeStage(stageTokens, wrapperCommands) {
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
          idx += 1; // Skip heredoc delimiter word.
        }
        continue;
      }
      if (ALL_REDIRECT_OPS.has(tok.text)) {
        if (idx + 1 < stageTokens.length && stageTokens[idx + 1].kind === "word") {
          const target = stageTokens[idx + 1].value;
          allRedirectTargets.push(target);
          if (STDOUT_REDIRECT_OPS.has(tok.text)) {
            stdoutRedirectTargets.push(target);
          }
          idx += 1;
        }
      }
      continue;
    }
    words.push(tok);
  }

  // Resolve primary command word, skipping leading env assignments and wrapper prefixes.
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

  // Unwrap `uv run [flags...] <tool>` so `uv run python -c ...` and `uv run pytest` inspect accurately.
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

  // Resolve first non-flag subcommand (handling common git global flags with values).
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
 * @param {string} target
 * @param {Set<string>} nullTargets
 */
function isNullTarget(target, nullTargets) {
  return nullTargets.has(target.trim().toLowerCase());
}

/**
 * Check whether a string references a hardcoded `/tmp/` path.
 *
 * @param {string} value
 * @param {string} prefix
 */
function containsHardcodedTempPath(value, prefix) {
  const clean = value.trim();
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
function extractInlineScripts(stage, inlineFlags) {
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
function searchArgsHaveTempPath(words, startIdx, tempPrefix) {
  let sawExplicitPattern = false;
  let consumedPositionalPattern = false;
  let afterDoubleDash = false;

  for (let idx = startIdx; idx < words.length; idx += 1) {
    const val = words[idx].value;
    if (!afterDoubleDash) {
      if (val === "--") {
        afterDoubleDash = true;
        continue;
      }
      if (val === "-e" || val === "--regexp") {
        sawExplicitPattern = true;
        idx += 1; // Pattern value is exempt.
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
      continue; // First positional argument is the search pattern.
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
function stageHasDisallowedTempPath(
  stage,
  tempPrefix,
  tempExemptCmds,
  tempExemptSub,
  tempTextFlags,
) {
  // Leading env assignments / wrapper tokens before arguments are never exempt.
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
    // Global flags before the subcommand (e.g. `git -C /tmp/repo commit`) are never exempt.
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
        idx += 1; // Skip prose/message value for this text flag.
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

/**
 * Inspect a tool call deterministically for DSv4.1F shell guard violations (L27, L28, L34).
 *
 * @param {string} toolName
 * @param {unknown} args
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {{ action: "allow" } | { action: "block", ruleId: string, reason: string }}
 */
export function inspectToolCall(toolName, args, opts = {}) {
  if (typeof toolName !== "string" || toolName.trim().length === 0) {
    return { action: "allow" };
  }

  const env = opts.env ?? process.env;
  const defaultDisableRaw = env?.[DEFAULT_DISABLE_VAR];
  if (
    typeof defaultDisableRaw === "string" &&
    DEFAULT_TRUTHY_VALUES.has(defaultDisableRaw.trim().toLowerCase())
  ) {
    return { action: "allow" };
  }

  const rules = loadRules(opts.specDir, env);
  const disableRaw = env?.[rules.env.disableVar];
  if (
    typeof disableRaw === "string" &&
    rules.env.truthyValues.includes(disableRaw.trim().toLowerCase())
  ) {
    return { action: "allow" };
  }

  const guardCfg = rules.guard;
  const normalizedTool = normalizeToolName(toolName);
  const shellTools = new Set(guardCfg.shellTools);
  if (!shellTools.has(normalizedTool)) {
    return { action: "allow" };
  }

  const command = extractCommandString(args, guardCfg.commandArgKeys);
  if (!command || command.trim().length === 0) {
    return { action: "allow" };
  }

  const isPowerShellTool = POWERSHELL_TOOLS.has(normalizedTool);
  const tokens = parseShellQuotes(command, { powershell: isPowerShellTool });
  const pipelines = splitPipelines(tokens);

  const nullTargets = new Set(guardCfg.nullTargets);
  const wrapperCommands = new Set(guardCfg.wrapperCommands);

  const l27 = guardCfg.rules.L27;
  const fileWriteCommands = new Set(l27.fileWriteCommands);
  const teeCommands = new Set(l27.teeCommands);
  const scriptRunners = new Set(l27.scriptRunners);
  const scriptInlineFlags = new Set(l27.scriptInlineFlags);
  const scriptWriteRes = l27.scriptWritePatterns.map((p) => new RegExp(p, "i"));

  const l28 = guardCfg.rules.L28;
  const tempPrefix = l28.tempPathPrefix;
  const tempExemptCmds = new Set(l28.tempPathExemptCommands);
  const tempExemptSub = l28.tempPathExemptSubcommands;
  const tempTextFlags = l28.tempPathTextFlags ?? DEFAULT_TEMP_TEXT_FLAGS;
  const pipeConsumers = new Set(l28.pipeTruncationConsumers);
  const buildTestCmds = new Set(l28.buildTestCommands);

  const l34 = guardCfg.rules.L34;
  const cliCommands = new Set(l34.cliCommands);
  const cliSubcommands = l34.cliSubcommands;

  const analyzedPipelines = pipelines.map((pipeline) =>
    pipeline.map((stage) => analyzeStage(stage, wrapperCommands)),
  );

  // Rule L27: Heredoc / redirection file writes & inline script file writers.
  for (const stages of analyzedPipelines) {
    for (let sIdx = 0; sIdx < stages.length; sIdx += 1) {
      const stage = stages[sIdx];

      if (fileWriteCommands.has(stage.cmdName)) {
        const hasNonNullWrite = stage.stdoutRedirectTargets.some(
          (target) => !isNullTarget(target, nullTargets),
        );
        if (hasNonNullWrite) {
          return { action: "block", ruleId: "L27", reason: l27.message };
        }

        if (stage.cmdName === "cat" && stage.hasHeredoc) {
          for (let nextIdx = sIdx + 1; nextIdx < stages.length; nextIdx += 1) {
            const downstream = stages[nextIdx];
            if (teeCommands.has(downstream.cmdName)) {
              const teeTargets = downstream.words
                .slice(downstream.argStart)
                .map((w) => w.value)
                .filter((v) => !v.startsWith("-"));
              if (teeTargets.some((t) => !isNullTarget(t, nullTargets))) {
                return { action: "block", ruleId: "L27", reason: l27.message };
              }
            }
          }
        }
      }

      if (scriptRunners.has(stage.cmdName)) {
        const { hasInlineFlag, payloads } = extractInlineScripts(stage, scriptInlineFlags);
        if (stage.hasHeredoc || hasInlineFlag) {
          const writesViaCode = payloads.some((code) =>
            scriptWriteRes.some((re) => re.test(code)),
          );
          const writesViaRedirect = stage.stdoutRedirectTargets.some(
            (target) => !isNullTarget(target, nullTargets),
          );
          if (writesViaCode || writesViaRedirect) {
            return { action: "block", ruleId: "L27", reason: l27.message };
          }
        }
      }
    }
  }

  // Rule L28: Hardcoded /tmp/ paths & exit-code-hiding pipes.
  for (const stages of analyzedPipelines) {
    for (const stage of stages) {
      // Redirect targets to /tmp/ are never exempt.
      if (stage.allRedirectTargets.some((t) => containsHardcodedTempPath(t, tempPrefix))) {
        return { action: "block", ruleId: "L28", reason: l28.tempPathMessage };
      }

      if (
        stageHasDisallowedTempPath(stage, tempPrefix, tempExemptCmds, tempExemptSub, tempTextFlags)
      ) {
        return { action: "block", ruleId: "L28", reason: l28.tempPathMessage };
      }

      if (scriptRunners.has(stage.cmdName)) {
        const { payloads } = extractInlineScripts(stage, scriptInlineFlags);
        if (
          payloads.some(
            (code) => code.includes(`'${tempPrefix}`) || code.includes(`"${tempPrefix}`),
          )
        ) {
          return { action: "block", ruleId: "L28", reason: l28.tempPathMessage };
        }
      }
    }

    if (stages.length >= 2) {
      for (let j = 1; j < stages.length; j += 1) {
        if (!pipeConsumers.has(stages[j].cmdName)) {
          continue;
        }
        for (let i = 0; i < j; i += 1) {
          const producer = stages[i];
          if (
            producer.hasStderrToStdout ||
            buildTestCmds.has(producer.cmdName) ||
            buildTestCmds.has(producer.rawCmd)
          ) {
            return { action: "block", ruleId: "L28", reason: l28.pipeTruncationMessage };
          }
        }
      }
    }
  }

  // Rule L34: Double-quoted unescaped backticks or $(...) in CLI flag arguments.
  for (const stages of analyzedPipelines) {
    for (const stage of stages) {
      const allowedSubs = cliSubcommands[stage.cmdName];
      const matchesCli =
        cliCommands.has(stage.cmdName) ||
        (Array.isArray(allowedSubs) && allowedSubs.includes(stage.subcommand));
      if (!matchesCli) {
        continue;
      }
      for (const word of stage.words) {
        for (const span of word.spans) {
          if (
            span.quote === "double" &&
            (span.hasUnescapedBacktick || span.hasUnescapedCommandSub)
          ) {
            return { action: "block", ruleId: "L34", reason: l34.message };
          }
        }
      }
    }
  }

  return { action: "allow" };
}
