import {
  createAdapterModelGate,
  emitDebugLog,
  injectUserTurnSuffix,
  inspectToolCall,
  steeringEnabled,
} from "../core/index.mjs";

interface PiModelRef {
  id?: string;
  modelId?: string;
  model?: string;
  provider?: string;
  providerId?: string;
  providerID?: string;
}

interface PiSessionManager {
  getSessionId?: () => string | undefined;
}

interface PiHookContext {
  sessionId?: string;
  sessionManager?: PiSessionManager | null;
  model?: PiModelRef | string | null;
  modelId?: string;
  provider?: string;
}

interface PiBeforeAgentStartEvent {
  model?: PiModelRef | string | null;
}

interface PiContextEvent {
  messages?: unknown[];
  model?: PiModelRef | string | null;
}

interface PiToolCallEvent {
  toolName?: string;
  name?: string;
  tool?: string;
  input?: unknown;
  args?: unknown;
  arguments?: unknown;
  params?: unknown;
  model?: PiModelRef | string | null;
}

interface PiExtensionAPI {
  on(
    event: "before_agent_start",
    handler: (
      event: PiBeforeAgentStartEvent,
      ctx?: PiHookContext,
    ) => void,
  ): void;
  on(
    event: "context",
    handler: (
      event: PiContextEvent,
      ctx?: PiHookContext,
    ) => { messages: unknown[] } | undefined,
  ): void;
  on(
    event: "tool_call",
    handler: (
      event: PiToolCallEvent,
      ctx?: PiHookContext,
    ) => { block: true; reason: string } | undefined,
  ): void;
  on(
    event: "session_shutdown",
    handler: (event?: Record<string, unknown>, ctx?: PiHookContext) => void,
  ): void;
}

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const DEFAULT_SESSION_KEY = "__default__";
const MAX_TRACKED_SESSIONS = 256;

function extractModelFromValue(value: PiModelRef | string | null | undefined): ResolvedModel {
  if (typeof value === "string") {
    return { modelId: value, providerId: undefined };
  }
  if (value && typeof value === "object") {
    return {
      modelId: value.id ?? value.modelId ?? value.model,
      providerId: value.provider ?? value.providerId ?? value.providerID,
    };
  }
  return { modelId: undefined, providerId: undefined };
}

function extractPiModel(
  event: { model?: PiModelRef | string | null } | undefined,
  ctx: PiHookContext | undefined,
): ResolvedModel {
  const fromCtx = extractModelFromValue(ctx?.model);
  if (fromCtx.modelId) {
    return {
      modelId: fromCtx.modelId,
      providerId: fromCtx.providerId ?? ctx?.provider,
    };
  }
  if (ctx?.modelId) {
    return { modelId: ctx.modelId, providerId: ctx.provider };
  }
  const fromEvent = extractModelFromValue(event?.model);
  if (fromEvent.modelId) {
    return {
      modelId: fromEvent.modelId,
      providerId: fromEvent.providerId ?? ctx?.provider,
    };
  }
  return { modelId: undefined, providerId: undefined };
}

function resolvePiSessionKey(ctx: PiHookContext | undefined): { key: string; hasExplicitId: boolean } {
  try {
    const fromManager = ctx?.sessionManager?.getSessionId?.();
    if (typeof fromManager === "string" && fromManager.trim().length > 0) {
      return { key: fromManager.trim(), hasExplicitId: true };
    }
  } catch {
    // Fall through to ctx.sessionId or default key if sessionManager throws.
  }
  if (typeof ctx?.sessionId === "string" && ctx.sessionId.trim().length > 0) {
    return { key: ctx.sessionId.trim(), hasExplicitId: true };
  }
  return { key: DEFAULT_SESSION_KEY, hasExplicitId: false };
}

export default function dsv41fEnhanceExtension(pi: PiExtensionAPI): void {
  const gate = createAdapterModelGate();
  if (!gate) return;
  const { guard, lookup, suffix } = gate;
  const sessionModels = new Map<string, ResolvedModel>();

  emitDebugLog("pi-family", "loaded");

  function rememberModel(sessionKey: string, model: ResolvedModel): void {
    if (sessionModels.size >= MAX_TRACKED_SESSIONS && !sessionModels.has(sessionKey)) {
      const oldest = sessionModels.keys().next().value;
      if (oldest !== undefined) {
        sessionModels.delete(oldest);
      }
    }
    sessionModels.set(sessionKey, model);
  }

  function resolveSessionModel(
    event: { model?: PiModelRef | string | null } | undefined,
    ctx: PiHookContext | undefined,
  ): ResolvedModel | undefined {
    const explicit = extractPiModel(event, ctx);
    if (explicit.modelId) {
      return explicit;
    }
    const { key, hasExplicitId } = resolvePiSessionKey(ctx);
    return hasExplicitId
      ? sessionModels.get(key)
      : sessionModels.get(DEFAULT_SESSION_KEY);
  }

  pi.on("before_agent_start", (event, ctx) => {
    const { key } = resolvePiSessionKey(ctx);
    rememberModel(key, extractPiModel(event, ctx));
  });

  pi.on("context", (event, ctx) => {
    const { key: sessionKey } = resolvePiSessionKey(ctx);
    const explicit = extractPiModel(event, ctx);
    if (explicit.modelId) {
      rememberModel(sessionKey, explicit);
    }
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return undefined;
    }

    if (!lookup(model.modelId) || !steeringEnabled()) return;
    const result = injectUserTurnSuffix(event?.messages, suffix);
    if (!result.changed) {
      return undefined;
    }

    emitDebugLog("pi-family", "user_suffix_injected", {
      hook: "context",
      model: model.modelId,
    });
    return { messages: result.messages };
  });

  pi.on("tool_call", (event, ctx) => {
    const { key: sessionKey } = resolvePiSessionKey(ctx);
    const explicit = extractPiModel(event, ctx);
    if (explicit.modelId) {
      rememberModel(sessionKey, explicit);
    }
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return undefined;
    }

    if (!lookup(model.modelId)) return;
    const toolName = event?.toolName ?? event?.name ?? event?.tool ?? "";
    const toolArgs = event?.input ?? event?.args ?? event?.arguments ?? event?.params;
    const verdict = inspectToolCall(toolName, toolArgs, guard);
    if (verdict.action === "block") {
      emitDebugLog("pi-family", "tool_blocked", {
        ruleId: verdict.ruleId,
        tool: toolName,
      });
      return { block: true, reason: verdict.reason };
    }
    return undefined;
  });

  try {
    pi.on("session_shutdown", (_event, ctx) => {
      const { key: sessionKey } = resolvePiSessionKey(ctx);
      sessionModels.delete(sessionKey);
    });
  } catch {
    // Hosts that reject unknown hook names must not fail extension registration.
  }
}
