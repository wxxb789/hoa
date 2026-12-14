import { parseShellQuotes } from "./lexer.mjs";
import { loadRules } from "./spec.mjs";

const PIPELINE_SPLIT_OPS = new Set([";", "&&", "||", "&", "\n"]);
const STDOUT_REDIRECT_OPS = new Set([">", ">>", "1>", "1>>", "&>", "&>>"]);
const ALL_REDIRECT_OPS = new Set([">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", "<"]);
const ENV_ASSIGN_RE = /^[A-Za-z_][A-Za-z0-9_]*=/;
const GIT_FLAGS_WITH_VALUE = new Set(["-C", "-c", "--git-dir", "--work-tree", "--namespace"]);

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
 *
 * @param {ReturnType<typeof parseShellQuotes>} tokens
 */
function splitPipelines(tokens) {
  const pipelines = [];
  let currentPipeline = [];
  let currentStage = [];

  for (const tok of tokens) {
    if (tok.kind === "operator" && PIPELINE_SPLIT_OPS.has(tok.text)) {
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
      continue;
    }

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
    break;
  }

  return {
    words,
    rawCmd,
    cmdName: effectiveCmd,
    argStart,
    subcommand,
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
  const rules = loadRules(opts.specDir, env);
  const guardCfg = rules.guard;

  const shellTools = new Set(guardCfg.shellTools);
  if (!shellTools.has(normalizeToolName(toolName))) {
    return { action: "allow" };
  }

  const command = extractCommandString(args, guardCfg.commandArgKeys);
  if (!command || command.trim().length === 0) {
    return { action: "allow" };
  }

  const tokens = parseShellQuotes(command);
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

      const exemptSubs = tempExemptSub[stage.cmdName];
      const isTempExempt =
        tempExemptCmds.has(stage.cmdName) ||
        (Array.isArray(exemptSubs) && exemptSubs.includes(stage.subcommand));

      if (!isTempExempt) {
        for (const word of stage.words) {
          if (containsHardcodedTempPath(word.value, tempPrefix)) {
            return { action: "block", ruleId: "L28", reason: l28.tempPathMessage };
          }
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
