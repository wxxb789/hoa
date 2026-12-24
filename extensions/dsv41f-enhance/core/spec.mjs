import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DEFAULT_SPEC_DIR = fileURLToPath(new URL("../spec", import.meta.url));

/** @type {Map<string, any>} */
const specCache = new Map();
/** @type {Map<string, string>} */
const textCache = new Map();

class RulesShapeError extends Error {}

function validateRules(rules) {
  const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const strings = (value) => Array.isArray(value) && value.every((item) => typeof item === "string");
  const require = (valid, field) => {
    if (!valid) throw new RulesShapeError(`invalid ${field}`);
  };
  require(object(rules), "rules object");
  const { env, model, prompt, guard } = rules;
  require(typeof env?.disableVar === "string" && env.disableVar.length > 0, "env.disableVar");
  require(strings(env.truthyValues), "env.truthyValues");
  require(env.falsyValues === undefined || strings(env.falsyValues), "env.falsyValues");
  for (const key of ["extraModelsVar", "steerVar", "systemPromptVar"]) {
    require(env[key] === undefined || typeof env[key] === "string", `env.${key}`);
  }
  require(strings(model?.allowlist), "model.allowlist");
  require(object(model.profiles), "model.profiles");
  for (const key of ["tagSuffixes", "effortSuffixes", "effortDelimiters"]) {
    require(model[key] === undefined || strings(model[key]), `model.${key}`);
  }
  for (const id of model.allowlist) {
    const profile = Object.hasOwn(model.profiles, id) ? model.profiles[id] : undefined;
    require(object(profile), "model.profiles entry for allowlisted model");
    for (const key of [
      "canonicalPrefixes", "exactAliases", "providerScopedPrefixes",
      "providerScopedExactAliases", "allowedVariantTokens",
    ]) {
      require(profile[key] === undefined || strings(profile[key]), `model.profiles.${key}`);
    }
  }
  require(object(prompt), "prompt");
  require(object(guard?.rules), "guard.rules");
  for (const key of ["L27", "L28", "L34"]) {
    require(object(guard.rules[key]), `guard.rules.${key}`);
  }
}

/**
 * Resolve the canonical spec directory.
 * Precedence: explicit option -> HOA_DSV41F_ENHANCE_SPEC_DIR -> bundled ../spec.
 *
 * @param {string} [specDir]
 * @param {Record<string, string | undefined>} [env]
 * @returns {string}
 */
export function resolveSpecDir(specDir, env = process.env) {
  if (typeof specDir === "string" && specDir.trim().length > 0) {
    return resolve(specDir.trim());
  }
  const fromEnv = env?.HOA_DSV41F_ENHANCE_SPEC_DIR;
  if (typeof fromEnv === "string" && fromEnv.trim().length > 0) {
    return resolve(fromEnv.trim());
  }
  return DEFAULT_SPEC_DIR;
}

/**
 * Load and cache the canonical spec/rules.json.
 *
 * @param {string} [specDir]
 * @param {Record<string, string | undefined>} [env]
 */
export function loadRules(specDir, env = process.env) {
  const dir = resolveSpecDir(specDir, env);
  const cached = specCache.get(dir);
  if (cached) return cached;
  const rulesPath = resolve(dir, "rules.json");
  const parsed = JSON.parse(readFileSync(rulesPath, "utf8"));
  validateRules(parsed);
  specCache.set(dir, parsed);
  return parsed;
}

/** Load the spec at adapter registration, before installing any hooks. */
export function loadRulesForRegistration() {
  const specDir = resolveSpecDir();
  try {
    return { specDir, rules: loadRules(specDir) };
  } catch (error) {
    // JSON.parse has no structured source location on Node or Bun. Its message
    // can contain input text; Bun's line/column refer to the JavaScript call site.
    const detail = error instanceof SyntaxError
      ? "invalid JSON (parser did not expose a source position)"
      : error instanceof RulesShapeError
        ? error.message
        : `cannot read rules (${error?.code ?? "unknown error"})`;
    console.warn(`[dsv41f-enhance] ${resolve(specDir, "rules.json")}: ${detail}; plugin disabled`);
    return undefined;
  }
}

/**
 * Read and cache a UTF-8 prompt fragment relative to the spec directory.
 *
 * @param {string} relPath
 * @param {string} [specDir]
 * @param {Record<string, string | undefined>} [env]
 * @returns {string}
 */
export function loadSpecText(relPath, specDir, env = process.env) {
  const dir = resolveSpecDir(specDir, env);
  const fullPath = resolve(dir, relPath);
  const cached = textCache.get(fullPath);
  if (cached !== undefined) return cached;
  const text = readFileSync(fullPath, "utf8").trim();
  textCache.set(fullPath, text);
  return text;
}
