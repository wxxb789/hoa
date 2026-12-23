import {
  buildPromptAddon,
  createEditLoopBreaker,
  emitDebugLog,
  inspectToolCall,
  inspectWorktreeRelativePath,
  isSystemPromptEnabled,
  resolveModelProfile,
} from "../core/index.mjs";

export const name = "hoa-dsv41f-enhance";

const SECTION_NAME = "hoa:dsv41f-enhance";
const SECTION_ORDER = 550;
const MAX_TRACKED_SCOPES = 256;

/**
 * Compute a valid finite numeric `order` for the appended DSv4.1F prompt section.
 * Places the section after existing numeric-ordered sections (or at `SECTION_ORDER`
 * when no existing section declares a finite numeric order).
 *
 * @param {readonly any[]} sections
 * @returns {number}
 */
function resolveSectionOrder(sections) {
  let maxOrder = Number.NEGATIVE_INFINITY;
  for (const section of sections) {
    const order = section?.order;
    if (typeof order === "number" && Number.isFinite(order) && order > maxOrder) {
      maxOrder = order;
    }
  }
  if (!Number.isFinite(maxOrder)) {
    return SECTION_ORDER;
  }
  const candidate = maxOrder + 10;
  return Number.isFinite(candidate) ? candidate : SECTION_ORDER;
}

/**
 * Extract `{ modelId, providerId }` from a DSH model reference or assembly payload.
 *
 * @param {any} value
 * @returns {{ modelId: string | undefined, providerId: string | undefined }}
 */
function extractModelRef(value) {
  if (typeof value === "string") {
    return { modelId: value, providerId: undefined };
  }
  if (value && typeof value === "object") {
    return {
      modelId: value.model ?? value.id ?? value.modelId,
      providerId: value.provider ?? value.providerId,
    };
  }
  return { modelId: undefined, providerId: undefined };
}

/**
 * Extract active model from `system-prompt/assemble` waterfall result & context.
 *
 * @param {any} assembled
 * @param {any} context
 * @param {any} config
 */
function extractAssemblyModel(assembled, context, config) {
  const vars = assembled?.variables;
  if (typeof vars?.model === "string" && vars.model.trim().length > 0) {
    return {
      modelId: vars.model,
      providerId: typeof vars.provider === "string" ? vars.provider : undefined,
    };
  }
  const fromCtx = extractModelRef(context?.model ?? context);
  if (fromCtx.modelId) {
    return fromCtx;
  }
  return extractModelRef(config?.model);
}

/**
 * Extract cwd from DSH assembly variables, context, or config.
 *
 * @param {any} assembled
 * @param {any} context
 * @param {any} config
 * @returns {string | undefined}
 */
function extractCwd(assembled, context, config) {
  return (
    context?.cwd ??
    context?.agent?.session?.header?.cwd ??
    assembled?.variables?.cwd ??
    assembled?.variables?.workspace ??
    config?.cwd ??
    undefined
  );
}

/**
 * Native Cordis plugin for DeepSeek Harness (`dsh`).
 *
 * Hooks:
 * - `system-prompt/assemble` (waterfall): tracks effective step model per scope/agent; appends
 *   opt-in `hoa:dsv41f-enhance` system-prompt section only when `HOA_DSV41F_SYSTEM_PROMPT=on`.
 * - `agent/request` (waterfall): tracks mid-session model switches (including `installModelSelection`
 *   overrides) per scope/agent so effective route always supersedes creation-time `agent.options`.
 * - `tools/pre-execute` (waterfall) & `tools/result` (emit): enforces deterministic shell guard
 *   (L27/L28/L34), linked-worktree relative path guard (WT1), and edit retry loop-breaker (LP1).
 *
 * Ephemeral user-turn suffix steering note:
 * DSH's `agent/pre-step` appends returned messages durably into the session log (`user/message`),
 * and DSH's `agent-loop/invariant` enforces that `llm/stream` options.messages equals
 * `session.deriveMessages()`. Because DSH currently exposes no ephemeral request-projection
 * message hook, this adapter intentionally does NOT mutate durable messages in `agent/pre-step`
 * (preventing suffix leakage into persisted transcripts or after switching to SOTA models).
 *
 * @param {any} ctx
 * @param {Record<string, any>} [config]
 */
export function apply(ctx, config = {}) {
  const scopeModels = new Map();
  const objectModels = new WeakMap();
  const scopeCwds = new Map();
  const loopBreaker = createEditLoopBreaker();
  /**
   * Per-execution dedup for `tools/pre-execute` deny -> `tools/result` callbacks.
   *
   * Every object execution context is tracked strictly by identity (`preBlockedExecs` for denied
   * calls, `allowedExecs` for calls that passed `tools/pre-execute`). That guarantees two
   * simultaneous calls on the SAME agent reusing a provider `callId` (one denied by WT1, one
   * allowed and failing at runtime) NEVER cross-consume each other's dedup marker.
   *
   * Fallback per-agent/per-scope `callId` buckets are used ONLY when a host passes a fresh/cloned
   * object or non-object payload into `tools/result` that was never observed as an allowed exec.
   */
  /** @type {WeakSet<object>} */
  const preBlockedExecs = new WeakSet();
  /** @type {WeakSet<object>} */
  const allowedExecs = new WeakSet();
  /** @type {Map<string, Set<string>>} */
  const preBlockedScopeCalls = new Map();

  emitDebugLog("dsh", "loaded");

  /**
   * Store the resolved model strictly under a concrete agent/scope/session identity.
   * Never writes to a shared global fallback slot so unrelated agents stay isolated.
   *
   * @param {unknown} scopeKey
   * @param {{ modelId: string | undefined, providerId: string | undefined }} model
   */
  function rememberModel(scopeKey, model) {
    if (scopeKey && typeof scopeKey === "object") {
      objectModels.set(scopeKey, model);
      const id = /** @type {{ id?: unknown }} */ (scopeKey).id;
      if (typeof id === "string" && id.trim().length > 0) {
        rememberScopeString(id.trim(), model);
      }
      return;
    }
    if (typeof scopeKey === "string" && scopeKey.trim().length > 0) {
      rememberScopeString(scopeKey.trim(), model);
    }
  }

  /**
   * @param {string} key
   * @param {{ modelId: string | undefined, providerId: string | undefined }} model
   */
  function rememberScopeString(key, model) {
    if (scopeModels.size >= MAX_TRACKED_SCOPES && !scopeModels.has(key)) {
      const oldest = scopeModels.keys().next().value;
      if (oldest !== undefined) scopeModels.delete(oldest);
    }
    scopeModels.set(key, model);
  }

  /**
   * Record the model against every concrete identity present on a hook payload.
   *
   * @param {any} holder
   * @param {{ modelId: string | undefined, providerId: string | undefined }} model
   */
  function rememberAllIdentities(holder, model) {
    if (!holder || typeof holder !== "object") return;
    rememberModel(holder.agent, model);
    rememberModel(holder.scope, model);
    rememberModel(holder.agentId, model);
    rememberModel(holder.sessionId, model);
  }

  /**
   * Resolve the active model strictly for this execution/step's agent/scope/session identity.
   * Prefers tracked effective route captured from `agent/request` / `system-prompt/assemble`
   * over creation-time `agent.options` so mid-session switches (e.g. `installModelSelection`
   * switching Flash -> SOTA or SOTA -> Flash) take effect immediately without stale leakage.
   * If no concrete identity matches, return undefined (fail-safe non-allowlisted no-op)
   * rather than borrowing another agent's model.
   *
   * @param {any} holder
   */
  function resolveScopedModel(holder) {
    const direct = extractModelRef(holder?.model);
    if (direct.modelId) {
      return direct;
    }
    if (holder?.agent && typeof holder.agent === "object") {
      const fromLiveAgent = extractModelRef(holder.agent.model ?? holder.agent.selection);
      if (fromLiveAgent.modelId) {
        return fromLiveAgent;
      }
      const fromAgentMap = objectModels.get(holder.agent);
      if (fromAgentMap) {
        return fromAgentMap;
      }
      if (typeof holder.agent.id === "string" && scopeModels.has(holder.agent.id.trim())) {
        return scopeModels.get(holder.agent.id.trim());
      }
      const fromCreationOptions = extractModelRef(holder.agent.options);
      if (fromCreationOptions.modelId) {
        return fromCreationOptions;
      }
    } else if (typeof holder?.agent === "string" && scopeModels.has(holder.agent.trim())) {
      return scopeModels.get(holder.agent.trim());
    }
    if (typeof holder?.agentId === "string" && scopeModels.has(holder.agentId.trim())) {
      return scopeModels.get(holder.agentId.trim());
    }
    if (typeof holder?.scope === "string" && scopeModels.has(holder.scope.trim())) {
      return scopeModels.get(holder.scope.trim());
    }
    if (holder?.scope && typeof holder.scope === "object") {
      if (objectModels.has(holder.scope)) {
        return objectModels.get(holder.scope);
      }
      if (typeof holder.scope.id === "string" && scopeModels.has(holder.scope.id.trim())) {
        return scopeModels.get(holder.scope.id.trim());
      }
    }
    if (typeof holder?.sessionId === "string" && scopeModels.has(holder.sessionId.trim())) {
      return scopeModels.get(holder.sessionId.trim());
    }
    return undefined;
  }

  /** @param {any} holder */
  function resolveScopeKey(holder) {
    if (!holder || typeof holder !== "object") return "__default__";
    if (typeof holder.sessionId === "string" && holder.sessionId.trim()) return holder.sessionId.trim();
    if (typeof holder.agentId === "string" && holder.agentId.trim()) return holder.agentId.trim();
    if (holder.agent && typeof holder.agent === "object" && typeof holder.agent.id === "string" && holder.agent.id.trim()) {
      return holder.agent.id.trim();
    }
    if (typeof holder.agent === "string" && holder.agent.trim()) return holder.agent.trim();
    if (holder.scope && typeof holder.scope === "object" && typeof holder.scope.id === "string" && holder.scope.id.trim()) {
      return holder.scope.id.trim();
    }
    if (typeof holder.scope === "string" && holder.scope.trim()) return holder.scope.trim();
    return "__default__";
  }

  /** @param {any} holder */
  function resolveExecCwd(holder) {
    const direct =
      holder?.cwd ??
      holder?.agent?.session?.header?.cwd ??
      holder?.agent?.options?.cwd ??
      config?.cwd;
    if (typeof direct === "string" && direct.trim().length > 0) {
      return direct;
    }
    const key = resolveScopeKey(holder);
    const remembered = scopeCwds.get(key);
    if (typeof remembered === "string" && remembered.trim().length > 0) {
      return remembered;
    }
    return typeof process !== "undefined" && typeof process.cwd === "function"
      ? process.cwd()
      : undefined;
  }

  /**
   * Extract a provider call identifier if present on a DSH tool execution payload.
   *
   * @param {any} exec
   * @returns {string | undefined}
   */
  function extractCallId(exec) {
    if (typeof exec?.callId === "string" && exec.callId.length > 0) return exec.callId;
    if (typeof exec?.id === "string" && exec.id.length > 0) return exec.id;
    if (typeof exec?.token === "string" && exec.token.length > 0) return exec.token;
    return undefined;
  }

  /**
   * Record that `exec` was denied in `tools/pre-execute`, scoped strictly to this execution
   * object (and fallback `(scope, callId)` ONLY when `exec` is absent/non-object) so concurrent
   * DSH calls — even on the SAME agent reusing a provider `callId` — never collide.
   *
   * @param {any} exec
   * @param {string} sessionKey
   */
  function markPreBlocked(exec, sessionKey) {
    if (exec && typeof exec === "object") {
      preBlockedExecs.add(exec);
      return;
    }
    const callId = extractCallId(exec);
    if (!callId) return;
    let set = preBlockedScopeCalls.get(sessionKey);
    if (!set) {
      if (preBlockedScopeCalls.size >= MAX_TRACKED_SCOPES) {
        const oldestScope = preBlockedScopeCalls.keys().next().value;
        if (oldestScope !== undefined) preBlockedScopeCalls.delete(oldestScope);
      }
      set = new Set();
      preBlockedScopeCalls.set(sessionKey, set);
    }
    if (set.size >= MAX_TRACKED_SCOPES) {
      const oldest = set.values().next().value;
      if (oldest !== undefined) set.delete(oldest);
    }
    set.add(callId);
  }

  /**
   * Consume the pre-blocked marker for `exec` if and only if this exact execution or this
   * scope's `callId` (only when `exec` is absent/non-object) was denied in `tools/pre-execute`.
   *
   * @param {any} exec
   * @param {string} sessionKey
   * @returns {boolean}
   */
  function consumePreBlocked(exec, sessionKey) {
    if (exec && typeof exec === "object") {
      if (preBlockedExecs.has(exec)) {
        preBlockedExecs.delete(exec);
        return true;
      }
      // An execution object explicitly observed and allowed in `tools/pre-execute` MUST NEVER
      // match any other execution's entry.
      if (allowedExecs.has(exec)) {
        allowedExecs.delete(exec);
        return false;
      }
      return false;
    }
    const callId = extractCallId(exec);
    if (callId) {
      const set = preBlockedScopeCalls.get(sessionKey);
      if (set && set.delete(callId)) {
        if (set.size === 0) preBlockedScopeCalls.delete(sessionKey);
        return true;
      }
    }
    return false;
  }

  ctx.on("system-prompt/assemble", async (assembly, context, next) => {
    const assembled = typeof next === "function" ? await next() : assembly;
    const model = extractAssemblyModel(assembled, context, config);
    rememberAllIdentities(context, model);
    const cwd = extractCwd(assembled, context, config);
    if (typeof cwd === "string" && cwd.trim().length > 0) {
      const key = resolveScopeKey(context);
      if (key !== "__default__") {
        if (scopeCwds.size >= MAX_TRACKED_SCOPES && !scopeCwds.has(key)) {
          const oldest = scopeCwds.keys().next().value;
          if (oldest !== undefined) scopeCwds.delete(oldest);
        }
        scopeCwds.set(key, cwd);
      }
    }

    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile || !isSystemPromptEnabled(profile)) {
      return assembled;
    }

    const addon = buildPromptAddon(cwd, {
      profile,
      cache: true,
    });
    if (!addon) {
      return assembled;
    }

    const sections = Array.isArray(assembled?.sections) ? assembled.sections : [];
    if (sections.some((section) => section?.name === SECTION_NAME)) {
      return assembled;
    }

    const order = resolveSectionOrder(sections);
    return {
      ...assembled,
      sections: [...sections, { name: SECTION_NAME, order, text: addon }],
    };
  });

  ctx.on("agent/request", async (payload, next) => {
    const resolved = typeof next === "function" ? await next() : payload;
    const model = extractModelRef(resolved);
    if (model.modelId) {
      rememberAllIdentities(payload, model);
    }
    return resolved;
  });

  ctx.on("tools/pre-execute", async (exec, next) => {
    const model = resolveScopedModel(exec);
    if (!model) {
      return typeof next === "function" ? next() : { kind: "allow" };
    }

    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile || profile.shellGuard === false) {
      return typeof next === "function" ? next() : { kind: "allow" };
    }

    const sessionKey = resolveScopeKey(exec);
    const cwd = resolveExecCwd(exec);
    const toolName = exec?.name ?? "";
    const toolArgs = exec?.arguments;

    const loopVerdict = loopBreaker.beforeToolCall(sessionKey, toolName, toolArgs, cwd);
    if (loopVerdict.action === "block") {
      markPreBlocked(exec, sessionKey);
      emitDebugLog("dsh", "tool_blocked", {
        ruleId: loopVerdict.ruleId,
        tool: toolName,
      });
      return { kind: "deny", reason: loopVerdict.reason };
    }

    const wtVerdict = inspectWorktreeRelativePath(toolName, toolArgs, cwd);
    if (wtVerdict.action === "block") {
      loopBreaker.recordOutcome(sessionKey, toolName, toolArgs, true, cwd);
      markPreBlocked(exec, sessionKey);
      emitDebugLog("dsh", "tool_blocked", {
        ruleId: wtVerdict.ruleId,
        tool: toolName,
      });
      return { kind: "deny", reason: wtVerdict.reason };
    }

    const verdict = inspectToolCall(toolName, toolArgs);
    if (verdict.action === "block") {
      markPreBlocked(exec, sessionKey);
      emitDebugLog("dsh", "tool_blocked", {
        ruleId: verdict.ruleId,
        tool: toolName,
      });
      return { kind: "deny", reason: verdict.reason };
    }

    if (exec && typeof exec === "object") {
      allowedExecs.add(exec);
    }
    return typeof next === "function" ? next() : { kind: "allow" };
  });

  ctx.on("tools/result", (exec, result) => {
    const sessionKey = resolveScopeKey(exec);
    if (consumePreBlocked(exec, sessionKey)) {
      return;
    }
    const model = resolveScopedModel(exec);
    if (!model) return;
    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile || profile.shellGuard === false) return;
    const cwd = resolveExecCwd(exec);
    const failed = result?.isError === true || Boolean(result?.error);
    loopBreaker.recordOutcome(sessionKey, exec?.name ?? "", exec?.arguments, failed, cwd);
  });
}

export default { name, apply };
