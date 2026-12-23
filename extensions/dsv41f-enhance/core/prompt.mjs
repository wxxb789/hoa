import { readdirSync } from "node:fs";
import { loadRules, loadSpecText, resolveSpecDir } from "./spec.mjs";

const MAX_STACK_CACHE_ENTRIES = 128;

/** @type {Map<string, string[]>} */
const stackDetectionCache = new Map();

/**
 * Detect matching stack overlay IDs from marker files in cwd.
 * Results are cached per `(specDir, cwd)` unless `opts.cache === false`.
 *
 * @param {string | null | undefined} cwd
 * @param {{ env?: Record<string, string | undefined>, specDir?: string, cache?: boolean }} [opts]
 * @returns {string[]}
 */
export function detectWorkspaceStacks(cwd, opts = {}) {
  const env = opts.env ?? process.env;
  const rules = loadRules(opts.specDir, env);
  if (typeof cwd !== "string" || cwd.trim().length === 0) {
    return [];
  }

  const useCache = opts.cache === true;
  const cacheKey = useCache ? `${resolveSpecDir(opts.specDir, env)}\0${cwd}` : "";
  if (useCache) {
    const cached = stackDetectionCache.get(cacheKey);
    if (cached !== undefined) {
      return [...cached];
    }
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

  if (useCache) {
    if (stackDetectionCache.size >= MAX_STACK_CACHE_ENTRIES) {
      const oldest = stackDetectionCache.keys().next().value;
      if (oldest !== undefined) {
        stackDetectionCache.delete(oldest);
      }
    }
    stackDetectionCache.set(cacheKey, [...matched]);
  }

  return matched;
}

/**
 * Build the concise dynamic system prompt addon for allowlisted sessions.
 * Used only when `HOA_DSV41F_SYSTEM_PROMPT=on` (or called directly).
 *
 * @param {string | null | undefined} [cwd]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string, profile?: Record<string, any> | null, cache?: boolean }} [opts]
 * @returns {string}
 */
export function buildPromptAddon(cwd, opts = {}) {
  const env = opts.env ?? process.env;
  const rules = loadRules(opts.specDir, env);
  const coreFile = opts.profile?.systemPromptCoreFile ?? rules.prompt.coreFile;
  const sections = [loadSpecText(coreFile, opts.specDir, env)];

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

/**
 * Load the canonical bilingual ephemeral user-turn steering suffix for a profile.
 *
 * @param {Record<string, any> | null | undefined} [profile]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {string}
 */
export function getUserTurnSuffix(profile = null, opts = {}) {
  const env = opts.env ?? process.env;
  const rules = loadRules(opts.specDir, env);
  const suffixFile = profile?.userTurnSuffixFile ?? rules.prompt.userTurnSuffixFile;
  if (typeof suffixFile !== "string" || suffixFile.trim().length === 0) {
    return "";
  }
  return loadSpecText(suffixFile, opts.specDir, env);
}

/**
 * Return the sentinel substring used for idempotency checks on user-turn suffix injection.
 *
 * @param {Record<string, any> | null | undefined} [profile]
 * @param {{ env?: Record<string, string | undefined>, specDir?: string }} [opts]
 * @returns {string}
 */
export function getUserTurnSuffixSentinel(profile = null, opts = {}) {
  const env = opts.env ?? process.env;
  const rules = loadRules(opts.specDir, env);
  const sentinel = profile?.userTurnSuffixSentinel ?? rules.prompt.userTurnSuffixSentinel;
  if (typeof sentinel === "string" && sentinel.trim().length > 0) {
    return sentinel.trim();
  }
  return getUserTurnSuffix(profile, opts);
}

/**
 * Check whether a text string already contains the steering suffix or sentinel.
 *
 * @param {string} text
 * @param {string} suffix
 * @param {string} sentinel
 * @returns {boolean}
 */
function textAlreadyHasSuffix(text, suffix, sentinel) {
  if (suffix && text.includes(suffix)) return true;
  if (sentinel && text.includes(sentinel)) return true;
  return false;
}

/**
 * Append `suffix` to a plain text value with a blank-line separator, idempotently.
 *
 * @param {string} text
 * @param {string} suffix
 * @param {string} sentinel
 * @returns {{ changed: boolean, text: string }}
 */
function appendSuffixToText(text, suffix, sentinel) {
  if (textAlreadyHasSuffix(text, suffix, sentinel)) {
    return { changed: false, text };
  }
  if (text.length === 0) {
    return { changed: true, text: suffix };
  }
  const sep = text.endsWith("\n\n") ? "" : text.endsWith("\n") ? "\n" : "\n\n";
  return { changed: true, text: `${text}${sep}${suffix}` };
}

/**
 * Identify whether a structured content part is a text part (not a tool result or image).
 *
 * @param {unknown} part
 * @returns {part is { type?: string, text: string, [key: string]: unknown }}
 */
function isTextContentPart(part) {
  if (!part || typeof part !== "object") return false;
  const p = /** @type {Record<string, unknown>} */ (part);
  if (typeof p.text !== "string") return false;
  if (p.type === undefined || p.type === "text" || p.type === "input_text") {
    return true;
  }
  return false;
}

/**
 * Identify whether a content part represents a tool result block.
 *
 * @param {unknown} part
 * @returns {boolean}
 */
function isToolResultPart(part) {
  if (!part || typeof part !== "object") return false;
  const type = /** @type {Record<string, unknown>} */ (part).type;
  return type === "tool_result" || type === "tool-result" || type === "toolResult";
}

/**
 * Check whether a message object represents a real user turn with user text
 * (skipping assistant/system/tool messages, tool-result-only user messages,
 * and DSH plugin/tool sourced user-role messages).
 *
 * Supports:
 * - Standard `{ role: "user", content: string | Part[] }` (Pi/OMP, OpenCode V2, DSH, Hermes/OpenAI/Anthropic)
 * - OpenCode V1 `{ info: { role: "user", ... }, parts: Part[] }`
 *
 * @param {unknown} message
 * @returns {{ kind: "standard" | "opencode-v1", role: string } | null}
 */
function classifyUserMessage(message) {
  if (!message || typeof message !== "object") return null;
  const msg = /** @type {Record<string, unknown>} */ (message);

  // OpenCode V1 MessageWithParts shape: `{ info: { role: "user" }, parts: [...] }`
  if (
    msg.info &&
    typeof msg.info === "object" &&
    Array.isArray(msg.parts)
  ) {
    const info = /** @type {Record<string, unknown>} */ (msg.info);
    if (info.role !== "user") return null;
    if (info.synthetic === true) return null;
    const hasUserText = msg.parts.some(
      (part) =>
        isTextContentPart(part) &&
        /** @type {Record<string, unknown>} */ (part).synthetic !== true &&
        /** @type {Record<string, unknown>} */ (part).ignored !== true &&
        part.text.trim().length > 0,
    );
    return hasUserText ? { kind: "opencode-v1", role: "user" } : null;
  }

  if (msg.role !== "user") return null;

  // DSH Message provenance check: skip tool-result and plugin-injected user-role messages.
  if (msg.source && typeof msg.source === "object") {
    const sourceKind = /** @type {Record<string, unknown>} */ (msg.source).kind;
    if (typeof sourceKind === "string" && sourceKind !== "user") {
      return null;
    }
  }

  const content = msg.content;
  if (typeof content === "string") {
    return content.trim().length > 0 ? { kind: "standard", role: "user" } : null;
  }
  if (Array.isArray(content)) {
    // Must contain at least one non-empty text part; tool-result-only user messages are skipped.
    const hasNonToolText = content.some(
      (part) => !isToolResultPart(part) && isTextContentPart(part) && part.text.trim().length > 0,
    );
    return hasNonToolText ? { kind: "standard", role: "user" } : null;
  }

  return null;
}

/**
 * Append suffix ephemerally to a parts array (cloning only the array and modified last text part).
 *
 * @param {readonly unknown[]} parts
 * @param {string} suffix
 * @param {string} sentinel
 * @param {boolean} skipSynthetic
 * @returns {{ changed: boolean, parts: unknown[] }}
 */
function appendSuffixToParts(parts, suffix, sentinel, skipSynthetic) {
  // Idempotency check across all text parts in this message.
  for (const part of parts) {
    if (isTextContentPart(part) && textAlreadyHasSuffix(part.text, suffix, sentinel)) {
      return { changed: false, parts: /** @type {unknown[]} */ ([...parts]) };
    }
  }

  let targetIdx = -1;
  for (let i = parts.length - 1; i >= 0; i -= 1) {
    const part = parts[i];
    if (!isTextContentPart(part) || isToolResultPart(part)) continue;
    const rec = /** @type {Record<string, unknown>} */ (part);
    if (skipSynthetic && (rec.synthetic === true || rec.ignored === true)) continue;
    if (part.text.trim().length > 0) {
      targetIdx = i;
      break;
    }
  }

  if (targetIdx === -1) {
    return { changed: false, parts: /** @type {unknown[]} */ ([...parts]) };
  }

  const originalPart = /** @type {{ text: string, [key: string]: unknown }} */ (parts[targetIdx]);
  const updated = appendSuffixToText(originalPart.text, suffix, sentinel);
  if (!updated.changed) {
    return { changed: false, parts: /** @type {unknown[]} */ ([...parts]) };
  }

  const clonedParts = [...parts];
  clonedParts[targetIdx] = { ...originalPart, text: updated.text };
  return { changed: true, parts: clonedParts };
}

/**
 * Ephemerally append the bilingual user-turn steering suffix onto the latest real `user` message
 * in an outbound LLM `messages[]` array without mutating the input array or any message/part objects.
 *
 * Returns `{ changed: false, messages }` (preserving original array reference) when:
 * - `messages` is not a non-empty array
 * - `suffix` is empty
 * - no real user text message exists (e.g. tool-result-only user messages)
 * - the target user message already contains the suffix or sentinel (idempotent)
 *
 * @template T
 * @param {readonly T[] | null | undefined} messages
 * @param {string} suffix
 * @param {{ sentinel?: string }} [opts]
 * @returns {{ changed: boolean, messages: T[] }}
 */
export function injectUserTurnSuffix(messages, suffix, opts = {}) {
  if (!Array.isArray(messages) || messages.length === 0) {
    return { changed: false, messages: /** @type {T[]} */ (messages ?? []) };
  }
  const cleanSuffix = typeof suffix === "string" ? suffix.trim() : "";
  if (!cleanSuffix) {
    return { changed: false, messages: /** @type {T[]} */ (messages) };
  }
  const sentinel =
    typeof opts.sentinel === "string" && opts.sentinel.trim().length > 0
      ? opts.sentinel.trim()
      : cleanSuffix;

  let targetIndex = -1;
  /** @type {"standard" | "opencode-v1" | null} */
  let targetKind = null;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const classified = classifyUserMessage(messages[i]);
    if (classified !== null) {
      targetIndex = i;
      targetKind = classified.kind;
      break;
    }
  }

  if (targetIndex === -1 || targetKind === null) {
    return { changed: false, messages: /** @type {T[]} */ (messages) };
  }

  const targetMsg = /** @type {Record<string, any>} */ (messages[targetIndex]);

  if (targetKind === "opencode-v1") {
    const res = appendSuffixToParts(targetMsg.parts, cleanSuffix, sentinel, true);
    if (!res.changed) {
      return { changed: false, messages: /** @type {T[]} */ (messages) };
    }
    const nextMessages = [...messages];
    nextMessages[targetIndex] = /** @type {T} */ ({
      ...targetMsg,
      parts: res.parts,
    });
    return { changed: true, messages: nextMessages };
  }

  if (typeof targetMsg.content === "string") {
    const res = appendSuffixToText(targetMsg.content, cleanSuffix, sentinel);
    if (!res.changed) {
      return { changed: false, messages: /** @type {T[]} */ (messages) };
    }
    const nextMessages = [...messages];
    nextMessages[targetIndex] = /** @type {T} */ ({
      ...targetMsg,
      content: res.text,
    });
    return { changed: true, messages: nextMessages };
  }

  if (Array.isArray(targetMsg.content)) {
    const res = appendSuffixToParts(targetMsg.content, cleanSuffix, sentinel, false);
    if (!res.changed) {
      return { changed: false, messages: /** @type {T[]} */ (messages) };
    }
    const nextMessages = [...messages];
    nextMessages[targetIndex] = /** @type {T} */ ({
      ...targetMsg,
      content: res.parts,
    });
    return { changed: true, messages: nextMessages };
  }

  return { changed: false, messages: /** @type {T[]} */ (messages) };
}
