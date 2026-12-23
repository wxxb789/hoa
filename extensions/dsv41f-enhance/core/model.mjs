import { loadRules } from "./spec.mjs";

const DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE";
const DEFAULT_STEER_VAR = "HOA_DSV41F_STEER";
const DEFAULT_SYSTEM_PROMPT_VAR = "HOA_DSV41F_SYSTEM_PROMPT";
const DEFAULT_TRUTHY_VALUES = new Set(["1", "true", "yes", "on"]);
const DEFAULT_FALSY_VALUES = new Set(["0", "false", "no", "off"]);
const DEFAULT_EFFORT_SUFFIXES = new Set([
  "off",
  "none",
  "minimal",
  "low",
  "medium",
  "med",
  "high",
  "xhigh",
  "max",
  "auto",
]);
const DEFAULT_EFFORT_DELIMITERS = [":", "#"];
const ASCII_WS_CODES = new Set([0x20, 0x09, 0x0d, 0x0a]);
const SEPARATOR_CHARS = new Set([" ", "\t", ".", "_", "-"]);

/**
 * Trim leading and trailing ASCII whitespace (` `, `\t`, `\r`, `\n`).
 *
 * @param {string} value
 * @returns {string}
 */
export function trimAscii(value) {
  let start = 0;
  let end = value.length;
  while (start < end && ASCII_WS_CODES.has(value.charCodeAt(start))) {
    start += 1;
  }
  while (end > start && ASCII_WS_CODES.has(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  return value.slice(start, end);
}

/**
 * Return whether an ASCII character is alphanumeric (`0-9`, `a-z`).
 *
 * @param {number} code
 * @returns {boolean}
 */
function isLowerAsciiAlnum(code) {
  return (code >= 0x30 && code <= 0x39) || (code >= 0x61 && code <= 0x7a);
}

/**
 * Return whether an ASCII character is valid inside a model variant suffix (`a-z`, `0-9`, `.`, `_`, `@`, `-`).
 *
 * @param {number} code
 * @returns {boolean}
 */
function isVariantSuffixChar(code) {
  return (
    isLowerAsciiAlnum(code) ||
    code === 0x2e || // .
    code === 0x5f || // _
    code === 0x40 || // @
    code === 0x2d // -
  );
}

/**
 * Check if `text` contains `token` delimited by non-alphanumeric boundaries (case already lowercased).
 *
 * @param {string} text
 * @param {string} token
 * @returns {boolean}
 */
function containsBoundaryToken(text, token) {
  if (!text || !token) return false;
  let from = 0;
  while (from <= text.length - token.length) {
    const idx = text.indexOf(token, from);
    if (idx === -1) return false;
    const leftOk = idx === 0 || !isLowerAsciiAlnum(text.charCodeAt(idx - 1));
    const rightIdx = idx + token.length;
    const rightOk =
      rightIdx === text.length || !isLowerAsciiAlnum(text.charCodeAt(rightIdx));
    if (leftOk && rightOk) return true;
    from = idx + 1;
  }
  return false;
}

/**
 * Strip trailing effort suffixes delimited by `#` (e.g. `#high`, `#max`) and/or `:`.
 *
 * @param {string} segment
 * @param {Set<string>} effortSuffixes
 * @param {string[]} effortDelimiters
 * @returns {string}
 */
function stripHashEffortSuffixes(segment, effortSuffixes, effortDelimiters) {
  if (!effortDelimiters.includes("#") || !segment.includes("#")) {
    return segment;
  }
  const parts = segment.split("#");
  while (parts.length > 1) {
    const last = parts[parts.length - 1];
    if (effortSuffixes.has(last)) {
      parts.pop();
      continue;
    }
    break;
  }
  return parts.join("#");
}

/**
 * Strip trailing `@upstream` aggregator tag if it sits after an effort/tag strip, or preserve
 * `@` inside variant names when it's part of a route tag. Wait: handle `model@upstream:high`
 * by stripping `:effort`/`#effort` first, and stripping `@upstream` only when `model@upstream`
 * is followed by a trailing effort/tag or standalone aggregator route.
 * Actually keep `@` stripping conservative: strip only known effort/tag suffixes after `:` and `#`.
 */

/**
 * Split a lowercased model string into slash prefix, colon prefix, and normalized candidate.
 * Strips trailing route tag suffixes (`:free`, `:nitro`, ...) and effort suffixes (`:high`, `#max`, ...).
 *
 * @param {string} rawModelId
 * @param {Set<string>} tagSuffixes
 * @param {Set<string>} [effortSuffixes]
 * @param {string[]} [effortDelimiters]
 * @returns {{ slashPrefix: string, colonPrefix: string, candidate: string }}
 */
function parseModelReference(
  rawModelId,
  tagSuffixes,
  effortSuffixes = DEFAULT_EFFORT_SUFFIXES,
  effortDelimiters = DEFAULT_EFFORT_DELIMITERS,
) {
  const trimmed = trimAscii(rawModelId).toLowerCase();
  if (!trimmed) {
    return { slashPrefix: "", colonPrefix: "", candidate: "" };
  }

  const slashParts = trimmed.split("/").filter((part) => part.length > 0);
  const slashPrefix = slashParts.length > 1 ? slashParts.slice(0, -1).join("/") : "";
  const rawTail = slashParts.length > 0 ? slashParts[slashParts.length - 1] : trimmed;
  const tail = stripHashEffortSuffixes(rawTail, effortSuffixes, effortDelimiters);

  if (!tail.includes(":")) {
    return { slashPrefix, colonPrefix: "", candidate: tail };
  }

  const colonParts = tail.split(":").filter((part) => part.length > 0);
  if (colonParts.length === 0) {
    return { slashPrefix, colonPrefix: "", candidate: "" };
  }

  const allowColonEffort = effortDelimiters.includes(":");
  while (colonParts.length > 1) {
    const lastRaw = colonParts[colonParts.length - 1];
    const last = stripHashEffortSuffixes(lastRaw, effortSuffixes, effortDelimiters);
    if (tagSuffixes.has(last) || (allowColonEffort && effortSuffixes.has(last))) {
      colonParts.pop();
      continue;
    }
    break;
  }

  const candidate = stripHashEffortSuffixes(
    colonParts[colonParts.length - 1],
    effortSuffixes,
    effortDelimiters,
  );
  const colonPrefix = colonParts.length > 1 ? colonParts.slice(0, -1).join(":") : "";
  return { slashPrefix, colonPrefix, candidate };
}

/**
 * Normalize a model ID by lowercasing, stripping provider path prefixes,
 * and handling optional colon provider prefixes, route tag suffixes, or effort suffixes.
 *
 * @param {string} rawModelId
 * @param {Set<string>} tagSuffixes
 * @param {Set<string>} [effortSuffixes]
 * @returns {string}
 */
export function normalizeModelCandidate(
  rawModelId,
  tagSuffixes,
  effortSuffixes = DEFAULT_EFFORT_SUFFIXES,
) {
  return parseModelReference(rawModelId, tagSuffixes, effortSuffixes).candidate;
}

/**
 * Canonicalize a model candidate for structured profile comparison:
 * - Split on runs of separator characters (` `, `\t`, `.`, `_`, `-`) into non-empty tokens.
 * - Return both the hyphen-joined form and the token list.
 *
 * Example: `"DeepSeek_V4_1_Flash-1214"` -> tokens `["deepseek", "v4", "1", "flash", "1214"]`.
 *
 * @param {string} value
 * @returns {string[]}
 */
function tokenizeModelId(value) {
  const tokens = [];
  let start = -1;
  for (let i = 0; i < value.length; i += 1) {
    const ch = value[i];
    if (SEPARATOR_CHARS.has(ch)) {
      if (start !== -1) {
        tokens.push(value.slice(start, i));
        start = -1;
      }
    } else if (start === -1) {
      start = i;
    }
  }
  if (start !== -1) {
    tokens.push(value.slice(start));
  }
  return tokens;
}

/**
 * Check if `candidate` matches a canonical prefix list structurally:
 * - Tokenized candidate starts with the tokenized prefix (ignoring separator style `.` / `_` / `-` / space,
 *   and treating `4.1` == `4_1` == `4-1` == `4 1` while keeping `4.10` distinct because `"10" !== "1"`).
 * - If trailing tokens exist after the prefix, the remaining characters in `candidate` must all be
 *   valid variant suffix chars (`a-z0-9._@-`), and `exactOnly` forbids trailing tokens.
 *
 * @param {string[]} candidateTokens
 * @param {string} rawCandidate
 * @param {string[]} targetList
 * @param {boolean} exactOnly
 * @returns {boolean}
 */
function matchesTokenTargets(candidateTokens, rawCandidate, targetList, exactOnly) {
  if (!Array.isArray(targetList) || targetList.length === 0 || candidateTokens.length === 0) {
    return false;
  }

  for (const target of targetList) {
    const targetTokens = tokenizeModelId(target.toLowerCase());
    if (targetTokens.length === 0) continue;
    if (exactOnly) {
      if (candidateTokens.length !== targetTokens.length) continue;
    } else if (candidateTokens.length < targetTokens.length) {
      continue;
    }

    let prefixMatches = true;
    for (let i = 0; i < targetTokens.length; i += 1) {
      if (candidateTokens[i] !== targetTokens[i]) {
        prefixMatches = false;
        break;
      }
    }
    if (!prefixMatches) continue;

    if (exactOnly || candidateTokens.length === targetTokens.length) {
      // Verify no illegal trailing characters in rawCandidate.
      let allValid = true;
      for (let i = 0; i < rawCandidate.length; i += 1) {
        const code = rawCandidate.charCodeAt(i);
        if (!isVariantSuffixChar(code) && !SEPARATOR_CHARS.has(rawCandidate[i])) {
          allValid = false;
          break;
        }
      }
      if (allValid) return true;
      continue;
    }

    // For prefix + variant suffix, ensure every trailing token contains only valid variant chars.
    let trailingValid = true;
    for (let i = targetTokens.length; i < candidateTokens.length; i += 1) {
      const tok = candidateTokens[i];
      for (let j = 0; j < tok.length; j += 1) {
        if (!isVariantSuffixChar(tok.charCodeAt(j))) {
          trailingValid = false;
          break;
        }
      }
      if (!trailingValid) break;
    }
    if (trailingValid) return true;
  }

  return false;
}

/**
 * Check whether an env var explicitly enables or disables a boolean toggle.
 *
 * @param {Record<string, string | undefined> | undefined} env
 * @param {string} varName
 * @param {boolean} defaultValue
 * @param {Set<string>} [truthyValues]
 * @param {Set<string>} [falsyValues]
 * @returns {boolean}
 */
function resolveBooleanEnv(
  env,
  varName,
  defaultValue,
  truthyValues = DEFAULT_TRUTHY_VALUES,
  falsyValues = DEFAULT_FALSY_VALUES,
) {
  const raw = env?.[varName];
  if (typeof raw !== "string") {
    return defaultValue;
  }
  const normalized = trimAscii(raw).toLowerCase();
  if (!normalized) {
    return defaultValue;
  }
  if (falsyValues.has(normalized)) {
    return false;
  }
  if (truthyValues.has(normalized)) {
    return true;
  }
  return defaultValue;
}

/**
 * Check whether the global kill-switch (`HOA_DSV41F_ENHANCE_DISABLE`) is active.
 *
 * @param {Record<string, string | undefined> | undefined} env
 * @param {any} [rules]
 * @returns {boolean}
 */
function isDisabledByEnv(env, rules) {
  const defaultDisableRaw = env?.[DEFAULT_DISABLE_VAR];
  if (
    typeof defaultDisableRaw === "string" &&
    DEFAULT_TRUTHY_VALUES.has(trimAscii(defaultDisableRaw).toLowerCase())
  ) {
    return true;
  }
  if (!rules) return false;
  const disableVar = rules.env?.disableVar ?? DEFAULT_DISABLE_VAR;
  const truthy = new Set(rules.env?.truthyValues ?? DEFAULT_TRUTHY_VALUES);
  const disableRaw = env?.[disableVar];
  return typeof disableRaw === "string" && truthy.has(trimAscii(disableRaw).toLowerCase());
}

/**
 * Resolve the matching allowlisted model profile for `(modelId, providerId)`.
 * Returns `null` for any non-allowlisted model (including all SOTA models) or when disabled.
 *
 * @param {string | null | undefined} modelId
 * @param {string | null | undefined} [providerId]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {Record<string, any> | null}
 */
export function resolveModelProfile(modelId, providerId, opts = {}) {
  const env = opts.env ?? process.env;

  // Check default kill-switch BEFORE loading/validating spec/rules.json so a
  // broken or missing spec never blocks the emergency disable switch.
  if (isDisabledByEnv(env)) {
    return null;
  }

  const rules = loadRules(opts.specDir, env);
  if (isDisabledByEnv(env, rules)) {
    return null;
  }

  if (typeof modelId !== "string" || trimAscii(modelId).length === 0) {
    return null;
  }

  const modelSpec = rules.model ?? {};
  const allowlist = Array.isArray(modelSpec.allowlist) ? modelSpec.allowlist : [];
  const profiles =
    modelSpec.profiles && typeof modelSpec.profiles === "object" ? modelSpec.profiles : {};

  const rawLower = trimAscii(modelId).toLowerCase();
  const providerLower = typeof providerId === "string" ? trimAscii(providerId).toLowerCase() : "";
  const tagSuffixes = new Set(modelSpec.tagSuffixes ?? []);
  const effortSuffixes = new Set(modelSpec.effortSuffixes ?? DEFAULT_EFFORT_SUFFIXES);
  const effortDelimiters = Array.isArray(modelSpec.effortDelimiters)
    ? modelSpec.effortDelimiters
    : DEFAULT_EFFORT_DELIMITERS;

  const { slashPrefix, colonPrefix, candidate } = parseModelReference(
    rawLower,
    tagSuffixes,
    effortSuffixes,
    effortDelimiters,
  );

  const defaultProfileId = allowlist[0];
  const defaultProfile =
    typeof defaultProfileId === "string" && profiles[defaultProfileId]
      ? profiles[defaultProfileId]
      : null;

  const extraVar = rules.env?.extraModelsVar ?? "HOA_DSV41F_ENHANCE_EXTRA_MODELS";
  const extraRaw = env?.[extraVar];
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
        return defaultProfile ?? { id: "extra-allowlist", steerDefault: true, systemPromptDefault: false, shellGuard: true };
      }
    }
  }

  if (!candidate) return null;

  // Strip optional `@upstream` aggregator tag only after checking raw candidate tokens,
  // e.g. `deepseek-v4.1-flash@upstream:high` -> `deepseek-v4.1-flash`.
  const atIdx = candidate.indexOf("@");
  const candidateWithoutUpstream = atIdx > 0 ? candidate.slice(0, atIdx) : candidate;
  const candidateTokens = tokenizeModelId(candidate);
  const candidateNoUpstreamTokens =
    atIdx > 0 ? tokenizeModelId(candidateWithoutUpstream) : candidateTokens;

  for (const profileId of allowlist) {
    const profile = profiles[profileId];
    if (!profile || typeof profile !== "object") continue;

    if (
      matchesTokenTargets(candidateTokens, candidate, profile.canonicalPrefixes, false) ||
      matchesTokenTargets(candidateTokens, candidate, profile.exactAliases, true) ||
      (atIdx > 0 &&
        (matchesTokenTargets(
          candidateNoUpstreamTokens,
          candidateWithoutUpstream,
          profile.canonicalPrefixes,
          false,
        ) ||
          matchesTokenTargets(
            candidateNoUpstreamTokens,
            candidateWithoutUpstream,
            profile.exactAliases,
            true,
          )))
    ) {
      return profile;
    }

    const providerToken =
      typeof profile.providerToken === "string" ? profile.providerToken.toLowerCase() : "";
    const hasScopedProvider =
      providerToken.length > 0 &&
      (containsBoundaryToken(providerLower, providerToken) ||
        containsBoundaryToken(slashPrefix, providerToken) ||
        containsBoundaryToken(colonPrefix, providerToken));

    if (
      hasScopedProvider &&
      (matchesTokenTargets(candidateTokens, candidate, profile.providerScopedPrefixes, false) ||
        matchesTokenTargets(
          candidateTokens,
          candidate,
          profile.providerScopedExactAliases,
          true,
        ) ||
        (atIdx > 0 &&
          (matchesTokenTargets(
            candidateNoUpstreamTokens,
            candidateWithoutUpstream,
            profile.providerScopedPrefixes,
            false,
          ) ||
            matchesTokenTargets(
              candidateNoUpstreamTokens,
              candidateWithoutUpstream,
              profile.providerScopedExactAliases,
              true,
            ))))
    ) {
      return profile;
    }
  }

  return null;
}

/**
 * Check whether the active model is in the explicit allowlist (default: DeepSeek V4.1 Flash).
 *
 * @param {string | null | undefined} modelId
 * @param {string | null | undefined} [providerId]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {boolean}
 */
export function isDsv41fModel(modelId, providerId, opts = {}) {
  return resolveModelProfile(modelId, providerId, opts) !== null;
}

/**
 * Return whether ephemeral user-turn steering suffix injection is enabled for a matched profile.
 * Controlled by `HOA_DSV41F_STEER` (default: profile.steerDefault ?? true; `off`/`0`/`false`/`no` disables).
 *
 * @param {Record<string, any> | null | undefined} [profile]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {boolean}
 */
export function isUserTurnSteerEnabled(profile = null, opts = {}) {
  const env = opts.env ?? process.env;
  if (isDisabledByEnv(env)) {
    return false;
  }
  const rules = loadRules(opts.specDir, env);
  if (isDisabledByEnv(env, rules)) {
    return false;
  }
  const steerVar = rules.env?.steerVar ?? DEFAULT_STEER_VAR;
  const truthy = new Set(rules.env?.truthyValues ?? DEFAULT_TRUTHY_VALUES);
  const falsy = new Set(rules.env?.falsyValues ?? DEFAULT_FALSY_VALUES);
  const defaultVal = typeof profile?.steerDefault === "boolean" ? profile.steerDefault : true;
  return resolveBooleanEnv(env, steerVar, defaultVal, truthy, falsy);
}

/**
 * Return whether legacy system-prompt appending (`core.md` + `stacks/*.md`) is enabled.
 * Controlled by `HOA_DSV41F_SYSTEM_PROMPT` (default: profile.systemPromptDefault ?? false; `on`/`1`/`true`/`yes` enables).
 *
 * @param {Record<string, any> | null | undefined} [profile]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {boolean}
 */
export function isSystemPromptEnabled(profile = null, opts = {}) {
  const env = opts.env ?? process.env;
  if (isDisabledByEnv(env)) {
    return false;
  }
  const rules = loadRules(opts.specDir, env);
  if (isDisabledByEnv(env, rules)) {
    return false;
  }
  const sysVar = rules.env?.systemPromptVar ?? DEFAULT_SYSTEM_PROMPT_VAR;
  const truthy = new Set(rules.env?.truthyValues ?? DEFAULT_TRUTHY_VALUES);
  const falsy = new Set(rules.env?.falsyValues ?? DEFAULT_FALSY_VALUES);
  const defaultVal =
    typeof profile?.systemPromptDefault === "boolean" ? profile.systemPromptDefault : false;
  return resolveBooleanEnv(env, sysVar, defaultVal, truthy, falsy);
}
