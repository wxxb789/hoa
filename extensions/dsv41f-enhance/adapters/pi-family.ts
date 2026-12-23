import {
  buildPromptAddon,
  createEditLoopBreaker,
  emitDebugLog,
  getUserTurnSuffix,
  getUserTurnSuffixSentinel,
  injectUserTurnSuffix,
  inspectToolCall,
  inspectWorktreeRelativePath,
  isSystemPromptEnabled,
  isUserTurnSteerEnabled,
  resolveModelProfile,
} from "../core/index.mjs";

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

export interface PiContextEvent {
  messages?: unknown[];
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
  cwd?: string;
  model?: PiModelRef | string | null;
}

export interface PiToolResultEvent {
  toolName?: string;
  name?: string;
  tool?: string;
  input?: unknown;
  args?: unknown;
  arguments?: unknown;
  params?: unknown;
  isError?: boolean;
  error?: unknown;
  cwd?: string;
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
    event: "tool_result",
    handler: (event: PiToolResultEvent, ctx?: PiHookContext) => void,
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
 * Activates only for allowlisted models (default: DeepSeek V4.1 Flash):
 * - `context`: ephemerally appends bilingual user-turn steering suffix to the latest real user message
 *   (enabled by default; disable with `HOA_DSV41F_STEER=off`).
 * - `before_agent_start`: tracks session model; appends legacy `core.md` + `stacks/*.md` to
 *   `systemPrompt` only when `HOA_DSV41F_SYSTEM_PROMPT=on`.
 * - `tool_call` / `tool_result`: deterministic pre-tool shell guard (L27/L28/L34),
 *   linked-worktree relative path guard (WT1), and edit/patch retry loop-breaker (LP1).
 */
export default function dsv41fEnhanceExtension(pi: PiExtensionAPI): void {
  const sessionModels = new Map<string, ResolvedModel>();
  const loopBreaker = createEditLoopBreaker();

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
    const hasSessionId = typeof ctx?.sessionId === "string" && ctx.sessionId.length > 0;
    return hasSessionId
      ? sessionModels.get(ctx.sessionId!)
      : sessionModels.get(DEFAULT_SESSION_KEY);
  }

  pi.on("before_agent_start", (event, ctx) => {
    const sessionKey = ctx?.sessionId ?? DEFAULT_SESSION_KEY;
    const model = extractPiModel(event, ctx);
    rememberModel(sessionKey, model);

    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile) {
      return undefined;
    }
    emitDebugLog("pi-family", "model_matched", {
      hook: "before_agent_start",
      profile: profile.id,
      model: model.modelId,
    });
    if (!isSystemPromptEnabled(profile)) {
      return undefined;
    }

    const cwd = ctx?.cwd ?? event?.cwd;
    const addon = buildPromptAddon(cwd, { profile, cache: true });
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

  pi.on("context", (event, ctx) => {
    const explicit = extractPiModel(event, ctx);
    if (explicit.modelId) {
      rememberModel(ctx?.sessionId ?? DEFAULT_SESSION_KEY, explicit);
    }
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return undefined;
    }

    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile || !isUserTurnSteerEnabled(profile)) {
      return undefined;
    }

    const suffix = getUserTurnSuffix(profile);
    if (!suffix) {
      return undefined;
    }

    const result = injectUserTurnSuffix(event?.messages, suffix, {
      sentinel: getUserTurnSuffixSentinel(profile),
    });
    if (!result.changed) {
      return undefined;
    }

    emitDebugLog("pi-family", "user_suffix_injected", {
      hook: "context",
      profile: profile.id,
      model: model.modelId,
    });
    return { messages: result.messages };
  });

  pi.on("tool_call", (event, ctx) => {
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return undefined;
    }

    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile || profile.shellGuard === false) {
      return undefined;
    }

    const sessionKey = ctx?.sessionId ?? DEFAULT_SESSION_KEY;
    const cwd = ctx?.cwd ?? event?.cwd;
    const toolName = event?.toolName ?? event?.name ?? event?.tool ?? "";
    const toolArgs = event?.input ?? event?.args ?? event?.arguments ?? event?.params;

    const loopVerdict = loopBreaker.beforeToolCall(sessionKey, toolName, toolArgs, cwd);
    if (loopVerdict.action === "block") {
      emitDebugLog("pi-family", "tool_blocked", {
        ruleId: loopVerdict.ruleId,
        tool: toolName,
      });
      return { block: true, reason: loopVerdict.reason };
    }

    const wtVerdict = inspectWorktreeRelativePath(toolName, toolArgs, cwd);
    if (wtVerdict.action === "block") {
      loopBreaker.recordOutcome(sessionKey, toolName, toolArgs, true, cwd);
      emitDebugLog("pi-family", "tool_blocked", {
        ruleId: wtVerdict.ruleId,
        tool: toolName,
      });
      return { block: true, reason: wtVerdict.reason };
    }

    const verdict = inspectToolCall(toolName, toolArgs);
    if (verdict.action === "block") {
      emitDebugLog("pi-family", "tool_blocked", {
        ruleId: verdict.ruleId,
        tool: toolName,
      });
      return { block: true, reason: verdict.reason };
    }
    return undefined;
  });

  pi.on("tool_result", (event, ctx) => {
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return;
    }
    const profile = resolveModelProfile(model.modelId, model.providerId);
    if (!profile || profile.shellGuard === false) {
      return;
    }
    const sessionKey = ctx?.sessionId ?? DEFAULT_SESSION_KEY;
    const cwd = ctx?.cwd ?? event?.cwd;
    const toolName = event?.toolName ?? event?.name ?? event?.tool ?? "";
    const toolArgs = event?.input ?? event?.args ?? event?.arguments ?? event?.params;
    const failed = event?.isError === true || Boolean(event?.error);
    loopBreaker.recordOutcome(sessionKey, toolName, toolArgs, failed, cwd);
  });
}
