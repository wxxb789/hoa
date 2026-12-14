import { loadRules } from "./spec.mjs";

/**
 * Normalize a model ID by lowercasing, stripping provider path prefixes,
 * and handling optional colon provider prefixes or route tag suffixes.
 *
 * @param {string} rawModelId
 * @param {Set<string>} tagSuffixes
 * @returns {string}
 */
export function normalizeModelCandidate(rawModelId, tagSuffixes) {
  const trimmed = rawModelId.trim().toLowerCase();
  if (!trimmed) return "";

  const slashParts = trimmed.split("/").filter((part) => part.length > 0);
  const tail = slashParts.length > 0 ? slashParts[slashParts.length - 1] : trimmed;

  if (!tail.includes(":")) {
    return tail;
  }

  const colonParts = tail.split(":").filter((part) => part.length > 0);
  if (colonParts.length === 0) return "";

  while (colonParts.length > 1 && tagSuffixes.has(colonParts[colonParts.length - 1])) {
    colonParts.pop();
  }
  return colonParts[colonParts.length - 1];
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
  const rules = loadRules(opts.specDir, env);

  const disableRaw = env?.[rules.env.disableVar];
  if (
    typeof disableRaw === "string" &&
    rules.env.truthyValues.includes(disableRaw.trim().toLowerCase())
  ) {
    return false;
  }

  if (typeof modelId !== "string" || modelId.trim().length === 0) {
    return false;
  }

  const rawLower = modelId.trim().toLowerCase();
  const providerLower = typeof providerId === "string" ? providerId.trim().toLowerCase() : "";
  const tagSuffixes = new Set(rules.model.tagSuffixes);
  const candidate = normalizeModelCandidate(rawLower, tagSuffixes);

  const extraRaw = env?.[rules.env.extraModelsVar];
  if (typeof extraRaw === "string" && extraRaw.trim().length > 0) {
    const combined = providerLower ? `${providerLower}/${rawLower}` : rawLower;
    const extras = extraRaw
      .split(",")
      .map((entry) => entry.trim().toLowerCase())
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
    (rawLower.includes("/") && providerRe.test(rawLower.slice(0, rawLower.lastIndexOf("/"))));

  if (hasDeepseekProvider) {
    const scopedRe = new RegExp(rules.model.providerScopedPattern);
    if (scopedRe.test(candidate)) {
      return true;
    }
  }

  return false;
}
