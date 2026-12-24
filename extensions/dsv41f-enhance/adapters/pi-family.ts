import {
  buildPromptAddon,
  createAdapterModelGate,
  createEditLoopBreaker,
  emitDebugLog,
  getUserTurnSuffix,
  getUserTurnSuffixSentinel,
  injectUserTurnSuffix,
  inspectToolCall,
  inspectWorktreeRelativePath,
  isSystemPromptEnabled,
  isUserTurnSteerEnabled,
} from "../core/index.mjs";

export interface PiModelRef {
  id?: string;
  modelId?: string;
  model?: string;
  provider?: string;
  providerId?: string;
  providerID?: string;
}

export interface PiSessionManager {
  getSessionId?: () => string | undefined;
}

export interface PiHookContext {
  cwd?: string;
  sessionId?: string;
  sessionManager?: PiSessionManager | null;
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
  const gate = createAdapterModelGate();
  if (!gate) return;
  const { specDir, lookup } = gate;
  const specOptions = { specDir };
  const sessionModels = new Map<string, ResolvedModel>();
  const sessionCwds = new Map<string, string>();
  const loopBreaker = createEditLoopBreaker(specOptions);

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

  function rememberCwd(sessionKey: string, cwd: string | undefined): void {
    if (typeof cwd !== "string" || cwd.trim().length === 0) return;
    if (sessionCwds.size >= MAX_TRACKED_SESSIONS && !sessionCwds.has(sessionKey)) {
      const oldest = sessionCwds.keys().next().value;
      if (oldest !== undefined) {
        sessionCwds.delete(oldest);
      }
    }
    sessionCwds.set(sessionKey, cwd.trim());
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
    const { key: sessionKey } = resolvePiSessionKey(ctx);
    const model = extractPiModel(event, ctx);
    rememberModel(sessionKey, model);
    const cwd = ctx?.cwd ?? event?.cwd;
    rememberCwd(sessionKey, cwd);

    const profile = lookup(model.modelId, model.providerId);
    if (!profile) {
      return undefined;
    }
    emitDebugLog("pi-family", "model_matched", {
      hook: "before_agent_start",
      profile: profile.id,
      model: model.modelId,
    });
    if (!isSystemPromptEnabled(profile, specOptions)) {
      return undefined;
    }

    const addon = buildPromptAddon(cwd, { specDir, profile, cache: true });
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
    const { key: sessionKey } = resolvePiSessionKey(ctx);
    const explicit = extractPiModel(event, ctx);
    if (explicit.modelId) {
      rememberModel(sessionKey, explicit);
    }
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return undefined;
    }

    const profile = lookup(model.modelId, model.providerId);
    if (!profile || !isUserTurnSteerEnabled(profile, specOptions)) {
      return undefined;
    }

    const suffix = getUserTurnSuffix(profile, specOptions);
    if (!suffix) {
      return undefined;
    }

    const result = injectUserTurnSuffix(event?.messages, suffix, {
      sentinel: getUserTurnSuffixSentinel(profile, specOptions),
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
    const { key: sessionKey } = resolvePiSessionKey(ctx);
    const explicit = extractPiModel(event, ctx);
    if (explicit.modelId) {
      rememberModel(sessionKey, explicit);
    }
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return undefined;
    }

    const profile = lookup(model.modelId, model.providerId);
    if (!profile || profile.shellGuard === false) {
      return undefined;
    }

    const cwd = ctx?.cwd ?? event?.cwd ?? sessionCwds.get(sessionKey);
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

    const wtVerdict = inspectWorktreeRelativePath(toolName, toolArgs, cwd, specOptions);
    if (wtVerdict.action === "block") {
      loopBreaker.recordOutcome(sessionKey, toolName, toolArgs, true, cwd);
      emitDebugLog("pi-family", "tool_blocked", {
        ruleId: wtVerdict.ruleId,
        tool: toolName,
      });
      return { block: true, reason: wtVerdict.reason };
    }

    const verdict = inspectToolCall(toolName, toolArgs, specOptions);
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
    const { key: sessionKey } = resolvePiSessionKey(ctx);
    const model = resolveSessionModel(event, ctx);
    if (!model) {
      return;
    }
    const profile = lookup(model.modelId, model.providerId);
    if (!profile || profile.shellGuard === false) {
      return;
    }
    const cwd = ctx?.cwd ?? event?.cwd ?? sessionCwds.get(sessionKey);
    const toolName = event?.toolName ?? event?.name ?? event?.tool ?? "";
    const toolArgs = event?.input ?? event?.args ?? event?.arguments ?? event?.params;
    const failed = event?.isError === true || Boolean(event?.error);
    loopBreaker.recordOutcome(sessionKey, toolName, toolArgs, failed, cwd);
  });

  try {
    pi.on("session_shutdown", (_event, ctx) => {
      const { key: sessionKey } = resolvePiSessionKey(ctx);
      sessionModels.delete(sessionKey);
      sessionCwds.delete(sessionKey);
      loopBreaker.clearSession(sessionKey);
    });
  } catch {
    // Hosts that reject unknown hook names must not fail extension registration.
  }
}
