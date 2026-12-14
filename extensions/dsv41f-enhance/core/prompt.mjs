import { readdirSync } from "node:fs";
import { loadRules, loadSpecText } from "./spec.mjs";

/**
 * Detect matching stack overlay IDs from marker files in cwd.
 *
 * @param {string | null | undefined} cwd
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {string[]}
 */
export function detectWorkspaceStacks(cwd, opts = {}) {
  const env = opts.env ?? process.env;
  const rules = loadRules(opts.specDir, env);
  if (typeof cwd !== "string" || cwd.trim().length === 0) {
    return [];
  }

  let entries;
  try {
    entries = readdirSync(cwd);
  } catch {
    return [];
  }

  const entrySet = new Set(entries);
  const lowerEntries = entries.map((name) => name.toLowerCase());
  const matched = [];

  for (const stack of rules.prompt.stacks) {
    const hasMarker = (stack.markers ?? []).some((marker) => entrySet.has(marker));
    const hasGlobSuffix =
      !hasMarker &&
      (stack.globSuffixes ?? []).some((suffix) => {
        const lowerSuffix = suffix.toLowerCase();
        return lowerEntries.some((entry) => entry.endsWith(lowerSuffix));
      });
    if (hasMarker || hasGlobSuffix) {
      matched.push(stack.id);
    }
  }

  return matched;
}

/**
 * Build the concise dynamic system prompt addon for DeepSeek V4.1 Flash sessions.
 *
 * @param {string | null | undefined} [cwd]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {string}
 */
export function buildPromptAddon(cwd, opts = {}) {
  const env = opts.env ?? process.env;
  const rules = loadRules(opts.specDir, env);
  const sections = [loadSpecText(rules.prompt.coreFile, opts.specDir, env)];

  const stackIds = new Set(detectWorkspaceStacks(cwd, opts));
  for (const stack of rules.prompt.stacks) {
    if (stackIds.has(stack.id)) {
      const overlay = loadSpecText(stack.file, opts.specDir, env);
      if (overlay) {
        sections.push(overlay);
      }
    }
  }

  return sections.join("\n\n");
}
