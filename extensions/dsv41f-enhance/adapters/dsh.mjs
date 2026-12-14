import { buildPromptAddon, inspectToolCall, isDsv41fModel } from "../core/index.mjs";

export const name = "hoa-dsv41f-enhance";

const SECTION_NAME = "hoa:dsv41f-enhance";
const DEFAULT_SCOPE_KEY = "__default__";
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
   * @param {unknown} scopeKey
   * @param {{ modelId: string | undefined, providerId: string | undefined }} model
   */
  function rememberModel(scopeKey, model) {
    if (scopeKey && typeof scopeKey === "object") {
      objectModels.set(scopeKey, model);
    } else if (typeof scopeKey === "string" && scopeKey.length > 0) {
      if (scopeModels.size >= MAX_TRACKED_SCOPES && !scopeModels.has(scopeKey)) {
        const oldest = scopeModels.keys().next().value;
        if (oldest !== undefined) scopeModels.delete(oldest);
      }
      scopeModels.set(scopeKey, model);
    }
    scopeModels.set(DEFAULT_SCOPE_KEY, model);
  }

  /**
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
      if (typeof exec.agent.id === "string" && scopeModels.has(exec.agent.id)) {
        return scopeModels.get(exec.agent.id);
      }
    }
    if (typeof exec?.scope === "string" && scopeModels.has(exec.scope)) {
      return scopeModels.get(exec.scope);
    }
    if (exec?.scope && typeof exec.scope === "object" && objectModels.has(exec.scope)) {
      return objectModels.get(exec.scope);
    }
    return scopeModels.get(DEFAULT_SCOPE_KEY) ?? extractModelRef(config?.model);
  }

  ctx.on("system-prompt/assemble", async (assembly, context, next) => {
    const assembled = typeof next === "function" ? await next() : assembly;
    const model = extractAssemblyModel(assembled, context, config);
    rememberModel(context?.scope ?? context?.agent, model);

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

    return {
      ...assembled,
      sections: [...sections, { name: SECTION_NAME, text: addon }],
    };
  });

  ctx.on("agent/request", async (payload, next) => {
    const resolved = typeof next === "function" ? await next() : payload;
    const model = extractModelRef(resolved);
    if (model.modelId) {
      rememberModel(payload?.agent ?? payload?.scope, model);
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
