import { buildPromptAddon, inspectToolCall, isDsv41fModel } from "../core/index.mjs";

export interface PiModelRef {
  id?: string;
  modelId?: string;
  model?: string;
  provider?: string;
  providerId?: string;
  providerID?: string;
}

export interface PiHookContext {
  cwd?: string;
  sessionId?: string;
  model?: PiModelRef | string | null;
  modelId?: string;
  provider?: string;
}

export interface PiBeforeAgentStartEvent {
  systemPrompt?: string | string[];
  cwd?: string;
  model?: PiModelRef | string | null;
}

export interface PiToolCallEvent {
  toolName?: string;
  name?: string;
  tool?: string;
  input?: unknown;
  args?: unknown;
  arguments?: unknown;
  params?: unknown;
  model?: PiModelRef | string | null;
}

export interface PiExtensionAPI {
  on(
    event: "before_agent_start",
    handler: (
      event: PiBeforeAgentStartEvent,
      ctx?: PiHookContext,
    ) => { systemPrompt: string | string[] } | undefined,
  ): void;
  on(
    event: "tool_call",
    handler: (
      event: PiToolCallEvent,
      ctx?: PiHookContext,
    ) => { block: true; reason: string } | undefined,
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

/**
 * Pi-family extension adapter for `omp`, `pi`, and `omo` (native / Senpi edition).
 * Activates only when the active model matches DeepSeek V4.1 Flash.
 */
export default function dsv41fEnhanceExtension(pi: PiExtensionAPI): void {
  const sessionModels = new Map<string, ResolvedModel>();

  function rememberModel(sessionKey: string, model: ResolvedModel): void {
    if (sessionModels.size >= MAX_TRACKED_SESSIONS && !sessionModels.has(sessionKey)) {
      const oldest = sessionModels.keys().next().value;
      if (oldest !== undefined) {
        sessionModels.delete(oldest);
      }
    }
    sessionModels.set(sessionKey, model);
  }

  pi.on("before_agent_start", (event, ctx) => {
    const sessionKey = ctx?.sessionId ?? DEFAULT_SESSION_KEY;
    const model = extractPiModel(event, ctx);
    rememberModel(sessionKey, model);

    if (!isDsv41fModel(model.modelId, model.providerId)) {
      return undefined;
    }

    const cwd = ctx?.cwd ?? event?.cwd;
    const addon = buildPromptAddon(cwd);
    if (!addon) {
      return undefined;
    }

    const existing = event?.systemPrompt;
    if (Array.isArray(existing)) {
      if (existing.some((entry) => typeof entry === "string" && entry.includes(addon))) {
        return undefined;
      }
      return {
        systemPrompt: [...existing, addon],
      };
    }

    const existingText = typeof existing === "string" ? existing : "";
    if (existingText.includes(addon)) {
      return undefined;
    }

    return {
      systemPrompt: existingText ? `${existingText}\n\n${addon}` : addon,
    };
  });

  pi.on("tool_call", (event, ctx) => {
    const explicit = extractPiModel(event, ctx);
    const hasSessionId = typeof ctx?.sessionId === "string" && ctx.sessionId.length > 0;
    const model = explicit.modelId
      ? explicit
      : hasSessionId
        ? sessionModels.get(ctx.sessionId!)
        : sessionModels.get(DEFAULT_SESSION_KEY);

    if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
      return undefined;
    }

    const toolName = event?.toolName ?? event?.name ?? event?.tool ?? "";
    const toolArgs = event?.input ?? event?.args ?? event?.arguments ?? event?.params;
    const verdict = inspectToolCall(toolName, toolArgs);
    if (verdict.action === "block") {
      return { block: true, reason: verdict.reason };
    }
    return undefined;
  });
}
