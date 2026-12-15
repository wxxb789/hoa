import {
  analyzeStage,
  containsHardcodedTempPath,
  DEFAULT_TEMP_TEXT_FLAGS,
  extractCommandString,
  extractInlineScripts,
  isNullTarget,
  normalizeToolName,
  splitPipelines,
  stageHasDisallowedTempPath,
  trimAscii,
} from "./guard-helpers.mjs";
import {
  DEFAULT_BUILD_TEST_SUBCOMMANDS,
  hasExecutableWriteCall,
  isBuildTestProducer,
  PYTHON_RUNNERS,
} from "./guard-scripts.mjs";
import { parseShellQuotes } from "./lexer.mjs";
import { loadRules } from "./spec.mjs";

const DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE";
const DEFAULT_TRUTHY_VALUES = new Set(["1", "true", "yes", "on"]);
const POWERSHELL_TOOLS = new Set(["pwsh", "powershell"]);
const CMD_TOOLS = new Set(["cmd"]);
const DEFAULT_CMD_NULL_TARGETS = ["nul"];
const DEFAULT_POWERSHELL_NULL_TARGETS = ["nul"];
const DEFAULT_POWERSHELL_UNQUOTED_NULL_TARGETS = ["$null"];

/**
 * Inspect a tool call deterministically for DSv4.1F shell guard violations (L27, L28, L34).
 *
 * @param {string} toolName
 * @param {unknown} args
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {{ action: "allow" } | { action: "block", ruleId: string, reason: string }}
 */
export function inspectToolCall(toolName, args, opts = {}) {
  if (typeof toolName !== "string" || trimAscii(toolName).length === 0) {
    return { action: "allow" };
  }

  const env = opts.env ?? process.env;
  const defaultDisableRaw = env?.[DEFAULT_DISABLE_VAR];
  if (
    typeof defaultDisableRaw === "string" &&
    DEFAULT_TRUTHY_VALUES.has(trimAscii(defaultDisableRaw).toLowerCase())
  ) {
    return { action: "allow" };
  }

  const rules = loadRules(opts.specDir, env);
  const disableRaw = env?.[rules.env.disableVar];
  if (
    typeof disableRaw === "string" &&
    rules.env.truthyValues.includes(trimAscii(disableRaw).toLowerCase())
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
  if (!command || trimAscii(command).length === 0) {
    return { action: "allow" };
  }

  const isPowerShellTool = POWERSHELL_TOOLS.has(normalizedTool);
  const isCmdTool = CMD_TOOLS.has(normalizedTool);
  const tokens = parseShellQuotes(command, { powershell: isPowerShellTool });
  const pipelines = splitPipelines(tokens);

  const nullTargets = new Set();
  const unquotedNullTargets = new Set();
  if (isPowerShellTool) {
    for (const target of guardCfg.powershellNullTargets ?? DEFAULT_POWERSHELL_NULL_TARGETS) {
      nullTargets.add(target);
    }
    for (const target of guardCfg.powershellUnquotedNullTargets ??
      DEFAULT_POWERSHELL_UNQUOTED_NULL_TARGETS) {
      unquotedNullTargets.add(target);
    }
  } else {
    for (const target of guardCfg.nullTargets) {
      nullTargets.add(target);
    }
    if (isCmdTool) {
      for (const target of guardCfg.cmdNullTargets ?? DEFAULT_CMD_NULL_TARGETS) {
        nullTargets.add(target);
      }
    }
  }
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
  const buildTestSubcmds = l28.buildTestSubcommands ?? DEFAULT_BUILD_TEST_SUBCOMMANDS;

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
          (target) => !isNullTarget(target, nullTargets, unquotedNullTargets),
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
                .filter((w) => !w.value.startsWith("-"));
              if (teeTargets.some((t) => !isNullTarget(t, nullTargets, unquotedNullTargets))) {
                return { action: "block", ruleId: "L27", reason: l27.message };
              }
            }
          }
        }
      }

      if (scriptRunners.has(stage.cmdName)) {
        const { hasInlineFlag, payloads } = extractInlineScripts(stage, scriptInlineFlags);
        if (stage.hasHeredoc || hasInlineFlag) {
          const isPython = PYTHON_RUNNERS.has(stage.cmdName);
          const writesViaCode = payloads.some((code) =>
            hasExecutableWriteCall(code, scriptWriteRes, isPython),
          );
          const writesViaRedirect = stage.stdoutRedirectTargets.some(
            (target) => !isNullTarget(target, nullTargets, unquotedNullTargets),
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
          if (isBuildTestProducer(producer, buildTestCmds, buildTestSubcmds)) {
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
