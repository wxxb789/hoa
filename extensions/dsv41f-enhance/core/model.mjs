import { loadRules, loadRulesForRegistration } from "./spec.mjs";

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
 * Return whether an ASCII character is a digit (`0-9`).
 *
 * @param {number} code
 * @returns {boolean}
 */
function isAsciiDigit(code) {
  return code >= 0x30 && code <= 0x39;
}

/**
 * Return whether an ASCII character is safe inside an `@upstream` identifier (`a-z`, `0-9`, `.`, `_`, `-`).
 *
 * @param {number} code
 * @returns {boolean}
 */
function isUpstreamIdChar(code) {
  return (
    isLowerAsciiAlnum(code) ||
    code === 0x2e || // .
    code === 0x5f || // _
    code === 0x2d // -
  );
}

/**
 * Check whether a string is a valid non-empty `@upstream` identifier (`[a-z0-9._-]+`).
 *
 * @param {string} upstream
 * @returns {boolean}
 */
function isValidUpstreamToken(upstream) {
  if (!upstream || upstream.length === 0) return false;
  for (let i = 0; i < upstream.length; i += 1) {
    if (!isUpstreamIdChar(upstream.charCodeAt(i))) {
      return false;
    }
  }
  return true;
}

/**
 * Split an optional trailing `@upstream` aggregator tag from `candidate`.
 * Rejects multiple `@` characters or invalid upstream tokens (`valid: false`).
 *
 * @param {string} candidate
 * @returns {{ valid: boolean, base: string, upstream: string }}
 */
function splitUpstreamTag(candidate) {
  const firstAt = candidate.indexOf("@");
  if (firstAt === -1) {
    return { valid: true, base: candidate, upstream: "" };
  }
  if (firstAt === 0 || candidate.indexOf("@", firstAt + 1) !== -1) {
    return { valid: false, base: "", upstream: "" };
  }
  const base = candidate.slice(0, firstAt);
  const upstream = candidate.slice(firstAt + 1);
  if (!isValidUpstreamToken(upstream)) {
    return { valid: false, base: "", upstream: "" };
  }
  return { valid: true, base, upstream };
}

/**
 * Return whether a token is a valid numeric date/snapshot suffix (e.g. `1214`, `202604`, `20260401`).
 * Accepts 4, 6, or 8 ASCII digits only.
 *
 * @param {string} token
 * @returns {boolean}
 */
function isNumericDateToken(token) {
  if (token.length !== 4 && token.length !== 6 && token.length !== 8) {
    return false;
  }
  for (let i = 0; i < token.length; i += 1) {
    if (!isAsciiDigit(token.charCodeAt(i))) {
      return false;
    }
  }
  return true;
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
 * Split a lowercased model string into slash provider prefix and normalized candidate.
 *
 * Provider prefixes are delimited strictly by `/` (e.g. `opendesign/deepseek-v4.1-flash:high`).
 * On `:` and `#`, ONLY known trailing route tag suffixes (`:free`, `:latest`, `:nitro`, ...)
 * and known trailing effort suffixes (`:low`, `:medium`, `:high`, `:xhigh`, `:max`, `:off`,
 * `:none`, `#high`, ...) are stripped from the RIGHT-hand side. The left-hand model name before
 * `:` is NEVER discarded, so Ollama-style `model:tag` identifiers like `llama3:deepseek-v4.1-flash`
 * or `ollama/llama3:deepseek-v4.1-flash` stay intact and are strictly rejected.
 *
 * @param {string} rawModelId
 * @param {Set<string>} tagSuffixes
 * @param {Set<string>} [effortSuffixes]
 * @param {string[]} [effortDelimiters]
 * @returns {{ slashPrefix: string, candidate: string }}
 */
function parseModelReference(
  rawModelId,
  tagSuffixes,
  effortSuffixes = DEFAULT_EFFORT_SUFFIXES,
  effortDelimiters = DEFAULT_EFFORT_DELIMITERS,
) {
  const trimmed = trimAscii(rawModelId).toLowerCase();
  if (!trimmed) {
    return { slashPrefix: "", candidate: "" };
  }

  const slashParts = trimmed.split("/").filter((part) => part.length > 0);
  const slashPrefix = slashParts.length > 1 ? slashParts.slice(0, -1).join("/") : "";
  const rawTail = slashParts.length > 0 ? slashParts[slashParts.length - 1] : trimmed;
  const tail = stripHashEffortSuffixes(rawTail, effortSuffixes, effortDelimiters);

  if (!tail.includes(":")) {
    return { slashPrefix, candidate: tail };
  }

  // Preserve exact segments (do not filter empty segments, so malformed `:deepseek-v4.1-flash`
  // or `deepseek-v4.1-flash:` is rejected rather than silently stripped).
  const colonParts = tail.split(":");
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
    colonParts.join(":"),
    effortSuffixes,
    effortDelimiters,
  );
  return { slashPrefix, candidate };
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
 * - `exactOnly` forbids any trailing tokens.
 * - For prefix matching, every trailing token MUST either be in `allowedVariantTokens`
 *   (e.g. `fast`, `eco`, `lite`, `preview`) or (when `allowNumericDateVariants` is true)
 *   be a 4/6/8-digit date snapshot token (`1214`, `202604`, `20260401`). Arbitrary suffixes
 *   such as `deepseek-v4.1-flash-opus` or `deepseek-v4.1-flash-pro` are rejected.
 *
 * @param {string[]} candidateTokens
 * @param {string} rawCandidate
 * @param {string[]} targetList
 * @param {boolean} exactOnly
 * @param {Set<string>} [allowedVariantTokens]
 * @param {boolean} [allowNumericDateVariants]
 * @returns {boolean}
 */
function matchesTokenTargets(
  candidateTokens,
  rawCandidate,
  targetList,
  exactOnly,
  allowedVariantTokens = new Set(),
  allowNumericDateVariants = false,
) {
  if (!Array.isArray(targetList) || targetList.length === 0 || candidateTokens.length === 0) {
    return false;
  }

  // Reject non-ASCII or disallowed punctuation anywhere in the base candidate.
  for (let i = 0; i < rawCandidate.length; i += 1) {
    const code = rawCandidate.charCodeAt(i);
    if (!isLowerAsciiAlnum(code) && !SEPARATOR_CHARS.has(rawCandidate[i])) {
      return false;
    }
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
      return true;
    }

    // Strict trailing variant token check: only explicitly allowlisted variant tokens
    // or 4/6/8-digit date snapshot tokens are accepted.
    let trailingValid = true;
    for (let i = targetTokens.length; i < candidateTokens.length; i += 1) {
      const tok = candidateTokens[i];
      const ok =
        allowedVariantTokens.has(tok) || (allowNumericDateVariants && isNumericDateToken(tok));
      if (!ok) {
        trailingValid = false;
        break;
      }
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
  if (isTruthy(env?.[DEFAULT_DISABLE_VAR], DEFAULT_TRUTHY_VALUES)) {
    return true;
  }
  if (!rules) return false;
  const disableVar = rules.env?.disableVar ?? DEFAULT_DISABLE_VAR;
  const truthy = new Set(rules.env?.truthyValues ?? DEFAULT_TRUTHY_VALUES);
  return isTruthy(env?.[disableVar], truthy);
}

function isTruthy(raw, truthyValues) {
  return typeof raw === "string" && truthyValues.has(trimAscii(raw).toLowerCase());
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

  const extraVar = rules.env.extraModelsVar ?? "HOA_DSV41F_ENHANCE_EXTRA_MODELS";
  return matchModelProfile(modelId, providerId, rules.model, env[extraVar]);
}

function matchModelProfile(modelId, providerId, modelSpec, extraRaw) {
  if (typeof modelId !== "string" || trimAscii(modelId).length === 0) {
    return null;
  }

  const { allowlist, profiles } = modelSpec;

  const rawLower = trimAscii(modelId).toLowerCase();
  const providerLower = typeof providerId === "string" ? trimAscii(providerId).toLowerCase() : "";
  const tagSuffixes = new Set(modelSpec.tagSuffixes ?? []);
  const effortSuffixes = new Set(modelSpec.effortSuffixes ?? DEFAULT_EFFORT_SUFFIXES);
  const effortDelimiters = Array.isArray(modelSpec.effortDelimiters)
    ? modelSpec.effortDelimiters
    : DEFAULT_EFFORT_DELIMITERS;

  const { slashPrefix, candidate } = parseModelReference(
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

  if (typeof extraRaw === "string" && trimAscii(extraRaw).length > 0) {
    const splitCandidate = splitUpstreamTag(candidate);
    const baseCandidate = splitCandidate.valid ? splitCandidate.base : candidate;
    const effectiveProvider = providerLower || slashPrefix;
    const combinedBase = effectiveProvider ? `${effectiveProvider}/${baseCandidate}` : baseCandidate;
    const combinedRaw = providerLower ? `${providerLower}/${rawLower}` : rawLower;
    const extras = extraRaw
      .split(",")
      .map((entry) => trimAscii(entry).toLowerCase())
      .filter((entry) => entry.length > 0);
    for (const pattern of extras) {
      const parsedPattern = parseModelReference(
        pattern,
        tagSuffixes,
        effortSuffixes,
        effortDelimiters,
      );
      const patternSplit = splitUpstreamTag(parsedPattern.candidate);
      const patternBase = patternSplit.valid ? patternSplit.base : parsedPattern.candidate;
      const patternProvider = parsedPattern.slashPrefix;
      if (
        pattern === rawLower ||
        pattern === combinedRaw ||
        pattern === candidate ||
        pattern === baseCandidate ||
        pattern === combinedBase ||
        (patternProvider
          ? effectiveProvider === patternProvider && baseCandidate === patternBase
          : baseCandidate === patternBase)
      ) {
        return (
          defaultProfile ?? {
            id: "extra-allowlist",
            steerDefault: true,
            systemPromptDefault: false,
            shellGuard: true,
          }
        );
      }
    }
  }

  if (!candidate) return null;

  // Strictly validate and split optional `@upstream` aggregator tag,
  // e.g. `deepseek-v4.1-flash@upstream:high` -> base `deepseek-v4.1-flash`, upstream `upstream`.
  const { valid: upstreamValid, base: baseCandidate } = splitUpstreamTag(candidate);
  if (!upstreamValid || !baseCandidate) return null;

  const baseTokens = tokenizeModelId(baseCandidate);

  for (const profileId of allowlist) {
    const profile = profiles[profileId];
    if (!profile || typeof profile !== "object") continue;

    const allowedVariantTokens = new Set(
      Array.isArray(profile.allowedVariantTokens)
        ? profile.allowedVariantTokens.map((t) => String(t).toLowerCase())
        : [],
    );
    const allowNumericDateVariants = profile.allowNumericDateVariants === true;

    if (
      matchesTokenTargets(
        baseTokens,
        baseCandidate,
        profile.canonicalPrefixes,
        false,
        allowedVariantTokens,
        allowNumericDateVariants,
      ) ||
      matchesTokenTargets(baseTokens, baseCandidate, profile.exactAliases, true)
    ) {
      return profile;
    }

    const providerToken =
      typeof profile.providerToken === "string" ? profile.providerToken.toLowerCase() : "";
    const hasScopedProvider =
      providerToken.length > 0 &&
      (containsBoundaryToken(providerLower, providerToken) ||
        containsBoundaryToken(slashPrefix, providerToken));

    if (
      hasScopedProvider &&
      (matchesTokenTargets(
        baseTokens,
        baseCandidate,
        profile.providerScopedPrefixes,
        false,
        allowedVariantTokens,
        allowNumericDateVariants,
      ) ||
        matchesTokenTargets(baseTokens, baseCandidate, profile.providerScopedExactAliases, true))
    ) {
      return profile;
    }
  }

  return null;
}

/** Pin a validated spec for one adapter registration and memoize model decisions. */
export function createAdapterModelGate() {
  const loaded = loadRulesForRegistration();
  if (!loaded) return undefined;
  const { specDir, rules: { env: config, model } } = loaded;
  const { disableVar, extraModelsVar = "HOA_DSV41F_ENHANCE_EXTRA_MODELS" } = config;
  const truthyValues = new Set(config.truthyValues);
  const profilesByProvider = new Map();
  let entryCount = 0;
  let previousExtra;

  function lookup(modelId, providerId) {
    if (typeof modelId !== "string" || !modelId) return null;
    const env = process.env;
    if (isTruthy(env[DEFAULT_DISABLE_VAR], DEFAULT_TRUTHY_VALUES) ||
        isTruthy(env[disableVar], truthyValues)) return null;

    const extra = env[extraModelsVar];
    if (extra !== previousExtra) {
      profilesByProvider.clear();
      entryCount = 0;
      previousExtra = extra;
    }
    let profiles = profilesByProvider.get(providerId);
    const cached = profiles?.get(modelId);
    if (cached !== undefined) return cached;

    if (entryCount === 256) {
      profilesByProvider.clear();
      entryCount = 0;
      profiles = undefined;
    }
    if (!profiles) {
      profiles = new Map();
      profilesByProvider.set(providerId, profiles);
    }
    const profile = matchModelProfile(modelId, providerId, model, extra);
    profiles.set(modelId, profile);
    entryCount++;
    return profile;
  }
  return { specDir, lookup };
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
