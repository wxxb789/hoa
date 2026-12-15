import { buildPromptAddon, inspectToolCall, isDsv41fModel } from "../core/index.mjs";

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
 * - `system-prompt/assemble` (waterfall): appends concise DSv4.1F prompt section when active model matches.
 * - `agent/request` (waterfall): tracks mid-session model switches per scope/agent.
 * - `tools/pre-execute` (waterfall): enforces deterministic shell guard, returning `{ kind: "deny", reason }` on block.
 *
 * @param {any} ctx
 * @param {Record<string, any>} [config]
 */
export function apply(ctx, config = {}) {
  const scopeModels = new Map();
  const objectModels = new WeakMap();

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
   * Resolve the active model strictly for this execution's agent/scope/session identity.
   * If no concrete identity matches, return undefined (fail-safe non-DSv4.1F no-op)
   * rather than borrowing another agent's model.
   *
   * @param {any} exec
   */
  function resolveExecModel(exec) {
    const direct = extractModelRef(exec?.model);
    if (direct.modelId) {
      return direct;
    }
    if (exec?.agent && typeof exec.agent === "object") {
      const fromAgentProp = extractModelRef(exec.agent.model ?? exec.agent.selection);
      if (fromAgentProp.modelId) {
        return fromAgentProp;
      }
      const fromAgentMap = objectModels.get(exec.agent);
      if (fromAgentMap) {
        return fromAgentMap;
      }
      if (typeof exec.agent.id === "string" && scopeModels.has(exec.agent.id.trim())) {
        return scopeModels.get(exec.agent.id.trim());
      }
    } else if (typeof exec?.agent === "string" && scopeModels.has(exec.agent.trim())) {
      return scopeModels.get(exec.agent.trim());
    }
    if (typeof exec?.agentId === "string" && scopeModels.has(exec.agentId.trim())) {
      return scopeModels.get(exec.agentId.trim());
    }
    if (typeof exec?.scope === "string" && scopeModels.has(exec.scope.trim())) {
      return scopeModels.get(exec.scope.trim());
    }
    if (exec?.scope && typeof exec.scope === "object") {
      if (objectModels.has(exec.scope)) {
        return objectModels.get(exec.scope);
      }
      if (typeof exec.scope.id === "string" && scopeModels.has(exec.scope.id.trim())) {
        return scopeModels.get(exec.scope.id.trim());
      }
    }
    if (typeof exec?.sessionId === "string" && scopeModels.has(exec.sessionId.trim())) {
      return scopeModels.get(exec.sessionId.trim());
    }
    return undefined;
  }

  ctx.on("system-prompt/assemble", async (assembly, context, next) => {
    const assembled = typeof next === "function" ? await next() : assembly;
    const model = extractAssemblyModel(assembled, context, config);
    rememberAllIdentities(context, model);

    if (!isDsv41fModel(model.modelId, model.providerId)) {
      return assembled;
    }

    const addon = buildPromptAddon(extractCwd(assembled, context, config));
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
    const model = resolveExecModel(exec);
    if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
      return typeof next === "function" ? next() : { kind: "allow" };
    }

    const verdict = inspectToolCall(exec?.name ?? "", exec?.arguments);
    if (verdict.action === "block") {
      return { kind: "deny", reason: verdict.reason };
    }

    return typeof next === "function" ? next() : { kind: "allow" };
  });
}

export default { name, apply };
