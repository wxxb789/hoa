import {
  createAdapterModelGate,
  emitDebugLog,
  inspectToolCall,
} from "../core/index.mjs";

export const name = "hoa-dsv41f-enhance";

const MAX_TRACKED_SCOPES = 256;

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

export function apply(ctx, config = {}) {
  const gate = createAdapterModelGate();
  if (!gate) return;
  const { guard, lookup } = gate;
  const scopeModels = new Map();
  const objectModels = new WeakMap();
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

  ctx.on("system-prompt/assemble", async (assembly, context, next) => {
    const assembled = typeof next === "function" ? await next() : assembly;
    const model = extractAssemblyModel(assembled, context, config);
    if (model.modelId) rememberAllIdentities(context, model);
    return assembled;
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

    if (!lookup(model.modelId)) return typeof next === "function" ? next() : { kind: "allow" };
    const toolName = exec?.name ?? "";
    const verdict = inspectToolCall(toolName, exec?.arguments, guard);
    if (verdict.action === "block") {
      emitDebugLog("dsh", "tool_blocked", {
        ruleId: verdict.ruleId,
        tool: toolName,
      });
      return { kind: "deny", reason: verdict.reason };
    }

    return typeof next === "function" ? next() : { kind: "allow" };
  });

}

export default { name, apply };
