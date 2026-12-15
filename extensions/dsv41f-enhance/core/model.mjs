import { loadRules } from "./spec.mjs";

const DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE";
const DEFAULT_TRUTHY_VALUES = new Set(["1", "true", "yes", "on"]);
const ASCII_TRIM_RE = /^[ \t\r\n]+|[ \t\r\n]+$/g;

function trimAscii(value) {
  return value.replace(ASCII_TRIM_RE, "");
}

/**
 * Split a lowercased model string into slash prefix, colon prefix, and normalized candidate.
 *
 * @param {string} rawModelId
 * @param {Set<string>} tagSuffixes
 * @returns {{ slashPrefix: string, colonPrefix: string, candidate: string }}
 */
function parseModelReference(rawModelId, tagSuffixes) {
  const trimmed = trimAscii(rawModelId).toLowerCase();
  if (!trimmed) {
    return { slashPrefix: "", colonPrefix: "", candidate: "" };
  }

  const slashParts = trimmed.split("/").filter((part) => part.length > 0);
  const slashPrefix = slashParts.length > 1 ? slashParts.slice(0, -1).join("/") : "";
  const tail = slashParts.length > 0 ? slashParts[slashParts.length - 1] : trimmed;

  if (!tail.includes(":")) {
    return { slashPrefix, colonPrefix: "", candidate: tail };
  }

  const colonParts = tail.split(":").filter((part) => part.length > 0);
  if (colonParts.length === 0) {
    return { slashPrefix, colonPrefix: "", candidate: "" };
  }

  while (colonParts.length > 1 && tagSuffixes.has(colonParts[colonParts.length - 1])) {
    colonParts.pop();
  }
  const candidate = colonParts[colonParts.length - 1];
  const colonPrefix = colonParts.length > 1 ? colonParts.slice(0, -1).join(":") : "";
  return { slashPrefix, colonPrefix, candidate };
}

/**
 * Normalize a model ID by lowercasing, stripping provider path prefixes,
 * and handling optional colon provider prefixes or route tag suffixes.
 *
 * @param {string} rawModelId
 * @param {Set<string>} tagSuffixes
 * @returns {string}
 */
export function normalizeModelCandidate(rawModelId, tagSuffixes) {
  return parseModelReference(rawModelId, tagSuffixes).candidate;
}

/**
 * Check whether the active model is DeepSeek V4.1 Flash (any platform variant).
 *
 * @param {string | null | undefined} modelId
 * @param {string | null | undefined} [providerId]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {boolean}
 */
export function isDsv41fModel(modelId, providerId, opts = {}) {
  const env = opts.env ?? process.env;

  // Check default kill-switch BEFORE loading/validating spec/rules.json so a
  // broken or missing spec never blocks the emergency disable switch.
  const defaultDisableRaw = env?.[DEFAULT_DISABLE_VAR];
  if (
    typeof defaultDisableRaw === "string" &&
    DEFAULT_TRUTHY_VALUES.has(trimAscii(defaultDisableRaw).toLowerCase())
  ) {
    return false;
  }

  const rules = loadRules(opts.specDir, env);

  const disableRaw = env?.[rules.env.disableVar];
  if (
    typeof disableRaw === "string" &&
    rules.env.truthyValues.includes(trimAscii(disableRaw).toLowerCase())
  ) {
    return false;
  }

  if (typeof modelId !== "string" || trimAscii(modelId).length === 0) {
    return false;
  }

  const rawLower = trimAscii(modelId).toLowerCase();
  const providerLower = typeof providerId === "string" ? trimAscii(providerId).toLowerCase() : "";
  const tagSuffixes = new Set(rules.model.tagSuffixes);
  const { slashPrefix, colonPrefix, candidate } = parseModelReference(rawLower, tagSuffixes);

  const extraRaw = env?.[rules.env.extraModelsVar];
  if (typeof extraRaw === "string" && trimAscii(extraRaw).length > 0) {
    const combined = providerLower ? `${providerLower}/${rawLower}` : rawLower;
    const extras = extraRaw
      .split(",")
      .map((entry) => trimAscii(entry).toLowerCase())
      .filter((entry) => entry.length > 0);
    for (const pattern of extras) {
      if (
        rawLower.includes(pattern) ||
        candidate.includes(pattern) ||
        combined.includes(pattern)
      ) {
        return true;
      }
    }
  }

  if (!candidate) return false;

  const primaryRe = new RegExp(rules.model.primaryPattern);
  if (primaryRe.test(candidate)) {
    return true;
  }

  const providerRe = new RegExp(rules.model.providerPattern);
  const hasDeepseekProvider =
    (providerLower.length > 0 && providerRe.test(providerLower)) ||
    (slashPrefix.length > 0 && providerRe.test(slashPrefix)) ||
    (colonPrefix.length > 0 && providerRe.test(colonPrefix));

  if (hasDeepseekProvider) {
    const scopedRe = new RegExp(rules.model.providerScopedPattern);
    if (scopedRe.test(candidate)) {
      return true;
    }
  }

  return false;
}
