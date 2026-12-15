import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DEFAULT_SPEC_DIR = fileURLToPath(new URL("../spec", import.meta.url));

/** @type {Map<string, any>} */
const specCache = new Map();
/** @type {Map<string, string>} */
const textCache = new Map();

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
  specCache.set(dir, parsed);
  return parsed;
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
