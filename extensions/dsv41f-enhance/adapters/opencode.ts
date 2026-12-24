import {
  createAdapterModelGate,
  emitDebugLog,
  injectUserTurnSuffix,
  inspectToolCall,
  steeringEnabled,
} from "../core/index.mjs";

interface OpenCodeModelRef {
  id?: string;
  modelID?: string;
  modelId?: string;
  providerID?: string;
  providerId?: string;
  provider?: string;
}

interface OpenCodeEventPayload {
  id?: string;
  sessionID?: string;
  status?: {
    type?: string;
  } | string;
  info?: {
    id?: string;
    sessionID?: string;
    model?: OpenCodeModelRef | string | null;
    modelID?: string;
    modelId?: string;
    providerID?: string;
    providerId?: string;
    provider?: string;
  };
  model?: OpenCodeModelRef | string | null;
  providerID?: string;
}

interface OpenCodeLifecycleEvent {
  type?: string;
  properties?: OpenCodeEventPayload;
  data?: OpenCodeEventPayload;
}

interface OpenCodeV2Disposable {
  dispose: () => void | Promise<void>;
}

interface OpenCodeV2ContextHookInput {
  sessionID?: string;
  agent?: string;
  model?: OpenCodeModelRef | string | null;
  messages?: unknown[];
  tools?: Record<string, unknown>;
  options?: Record<string, unknown>;
}

interface OpenCodeV2ToolBeforeInput {
  tool: string;
  info?: unknown;
  sessionID?: string;
  agent?: string;
  messageID?: string;
  id?: string;
  codemode?: boolean;
  input?: unknown;
}

interface OpenCodeV2SessionRecord {
  id?: string;
  model?: OpenCodeModelRef | string | null;
}

interface OpenCodeV2PluginContext {
  options?: Record<string, unknown>;
  session?: {
    hook?: (
      name: string,
      handler: (input: OpenCodeV2ContextHookInput) => void | Promise<void>,
    ) => OpenCodeV2Disposable | Promise<OpenCodeV2Disposable>;
    get?: (input: {
      sessionID: string;
    }) => Promise<OpenCodeV2SessionRecord | { data?: OpenCodeV2SessionRecord } | undefined>;
  };
  tool?: {
    hook?: (
      name: string,
      handler: (input: OpenCodeV2ToolBeforeInput) => void | Promise<void>,
    ) => OpenCodeV2Disposable | Promise<OpenCodeV2Disposable>;
  };
  event?: {
    subscribe?: (options?: {
      types?: string[];
      signal?: AbortSignal;
    }) => AsyncIterable<OpenCodeLifecycleEvent>;
  };
}

interface OpenCodeV2PluginDefinition {
  id: string;
  setup: (ctx: OpenCodeV2PluginContext) => Promise<() => Promise<void>>;
}

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const MAX_IDLE_SESSIONS = 256;
// Lifecycle event sets handled by the OpenCode V2 session model tracker.
const SESSION_CLEANUP_EVENTS: Record<string, true> = {
  "session.deleted": true,
};
const SESSION_IDLE_EVENTS: Record<string, true> = {
  "session.idle": true,
  "session.execution.succeeded": true,
  "session.execution.failed": true,
  "session.execution.interrupted": true,
};
const SESSION_STEP_END_EVENTS: Record<string, true> = {
  "session.step.ended": true,
  "session.step.failed": true,
};
const SESSION_STEP_START_EVENTS: Record<string, true> = {
  "session.step.started": true,
};
const SESSION_STATUS_EVENTS: Record<string, true> = {
  "session.status": true,
};
const SESSION_ACTIVITY_EVENTS: Record<string, true> = {
  "session.execution.started": true,
  "session.tool.called": true,
};
const SESSION_SELECTED_MODEL_EVENTS: Record<string, true> = {
  "session.model.selected": true,
  "session.created": true,
};

// Real OpenCode V2 (>= 2.x, verified against opencode v2.6.7) event types only.
// Do NOT include non-existent event names here or OpenCode V2
// logs "ignoring unknown event types" warnings at plugin load time.
const V2_SUBSCRIBED_EVENTS: string[] = [
  "session.created",
  "session.deleted",
  "session.model.selected",
  "session.execution.started",
  "session.execution.succeeded",
  "session.execution.failed",
  "session.execution.interrupted",
  "session.step.started",
  "session.step.ended",
  "session.step.failed",
  "session.tool.called",
  "session.status",
  "session.idle",
];

function extractOpenCodeModel(
  model: OpenCodeModelRef | string | null | undefined,
  fallbackProvider?: string,
): ResolvedModel {
  if (typeof model === "string") {
    return { modelId: model, providerId: fallbackProvider };
  }
  if (model && typeof model === "object") {
    return {
      modelId: model.id ?? model.modelID ?? model.modelId,
      providerId: model.providerID ?? model.providerId ?? model.provider ?? fallbackProvider,
    };
  }
  return { modelId: undefined, providerId: fallbackProvider };
}

function applyClonedMessagesInPlace(
  targetMessages: unknown[],
  nextMessages: readonly unknown[],
): void {
  for (let i = 0; i < nextMessages.length; i += 1) {
    if (targetMessages[i] !== nextMessages[i]) {
      targetMessages[i] = nextMessages[i];
    }
  }
}

interface SessionModelState {
  selectedModel?: ResolvedModel;
  activeRequestModel?: ResolvedModel;
}

interface SessionModelTracker {
  rememberActiveRequestModel: (sessionID: string | undefined, model: ResolvedModel) => void;
  rememberSelectedModel: (sessionID: string | undefined, model: ResolvedModel) => void;
  lookupAndTouch: (sessionID: string | undefined) => ResolvedModel | undefined;
  handleLifecycleEvent: (evt: OpenCodeLifecycleEvent | undefined) => void;
  clear: () => void;
}

function createSessionModelTracker(): SessionModelTracker {
  const sessionStates = new Map<string, SessionModelState>();
  const idleSessions = new Set<string>();

  function touchSession(key: string, state: SessionModelState): void {
    // Move to most-recently-used position and mark active (non-idle).
    sessionStates.delete(key);
    sessionStates.set(key, state);
    idleSessions.delete(key);
  }

  function markSessionActive(key: string): void {
    const existing = sessionStates.get(key);
    if (existing !== undefined) {
      touchSession(key, existing);
    }
  }

  function markSessionIdle(key: string): void {
    const existing = sessionStates.get(key);
    if (existing === undefined) {
      return;
    }
    existing.activeRequestModel = undefined;
    if (existing.selectedModel === undefined) {
      sessionStates.delete(key);
      idleSessions.delete(key);
      return;
    }
    idleSessions.add(key);
    pruneIdleSessions();
  }

  function extractEventStatusType(payload: OpenCodeEventPayload | undefined): string | undefined {
    const raw = payload?.status;
    if (typeof raw === "string") {
      return raw.trim().toLowerCase();
    }
    if (raw && typeof raw === "object" && typeof raw.type === "string") {
      return raw.type.trim().toLowerCase();
    }
    return undefined;
  }

  function pruneIdleSessions(): void {
    if (idleSessions.size <= MAX_IDLE_SESSIONS) {
      return;
    }
    for (const candidate of sessionStates.keys()) {
      if (idleSessions.size <= MAX_IDLE_SESSIONS) {
        break;
      }
      if (!idleSessions.has(candidate)) {
        continue;
      }
      sessionStates.delete(candidate);
      idleSessions.delete(candidate);
    }
  }

  function rememberActiveRequestModel(sessionID: string | undefined, model: ResolvedModel): void {
    if (typeof sessionID !== "string" || sessionID.trim().length === 0) {
      return;
    }
    const key = sessionID.trim();
    const state = sessionStates.get(key) ?? {};
    state.activeRequestModel = model;
    if (state.selectedModel === undefined && model.modelId) {
      state.selectedModel = model;
    }
    // Never evict active sessions; only prune idle entries if needed.
    touchSession(key, state);
    pruneIdleSessions();
  }

  function rememberSelectedModel(
    sessionID: string | undefined,
    model: ResolvedModel,
    preserveIdle = false,
  ): void {
    if (typeof sessionID !== "string" || sessionID.trim().length === 0) {
      return;
    }
    const key = sessionID.trim();
    const existed = sessionStates.has(key);
    const wasIdle = idleSessions.has(key);
    const state = sessionStates.get(key) ?? {};
    state.selectedModel = model;
    if (preserveIdle && (wasIdle || (!existed && state.activeRequestModel === undefined))) {
      sessionStates.delete(key);
      sessionStates.set(key, state);
      idleSessions.add(key);
    } else {
      touchSession(key, state);
    }
    pruneIdleSessions();
  }

  function lookupAndTouch(sessionID: string | undefined): ResolvedModel | undefined {
    const key =
      typeof sessionID === "string" && sessionID.trim().length > 0 ? sessionID.trim() : undefined;
    if (key === undefined) {
      return undefined;
    }
    const stored = sessionStates.get(key);
    if (stored !== undefined) {
      touchSession(key, stored);
      return stored.activeRequestModel ?? stored.selectedModel;
    }
    return undefined;
  }

  function extractEventSessionId(payload: OpenCodeEventPayload | undefined): string | undefined {
    const raw =
      payload?.sessionID ??
      payload?.info?.sessionID ??
      payload?.info?.id ??
      payload?.id;
    return typeof raw === "string" && raw.trim().length > 0 ? raw.trim() : undefined;
  }

  function extractPayloadModel(payload: OpenCodeEventPayload | undefined): ResolvedModel {
    const direct = extractOpenCodeModel(payload?.model, payload?.providerID);
    if (direct.modelId) {
      return direct;
    }
    if (payload?.info) {
      const infoModel = extractOpenCodeModel(
        payload.info.model ?? payload.info.modelID ?? payload.info.modelId,
        payload.info.providerID ?? payload.info.providerId ?? payload.info.provider ?? payload.providerID,
      );
      if (infoModel.modelId) {
        return infoModel;
      }
    }
    return { modelId: undefined, providerId: undefined };
  }

  function handleLifecycleEvent(evt: OpenCodeLifecycleEvent | undefined): void {
    if (!evt || typeof evt.type !== "string") {
      return;
    }
    const payload = evt.properties ?? evt.data;
    const sid = extractEventSessionId(payload);
    if (!sid) {
      return;
    }
    if (SESSION_CLEANUP_EVENTS[evt.type]) {
      sessionStates.delete(sid);
      idleSessions.delete(sid);
      return;
    }
    if (SESSION_SELECTED_MODEL_EVENTS[evt.type]) {
      const selected = extractPayloadModel(payload);
      if (selected.modelId) {
        // Updating preferred/selected model MUST NOT overwrite an in-flight activeRequestModel
        // (in OpenCode V2, session.model.selected can fire mid-turn via switchModel).
        rememberSelectedModel(sid, selected, true);
      }
      return;
    }
    if (SESSION_STEP_START_EVENTS[evt.type]) {
      const stepModel = extractPayloadModel(payload);
      if (stepModel.modelId) {
        rememberActiveRequestModel(sid, stepModel);
      } else if (sessionStates.has(sid)) {
        markSessionActive(sid);
      }
      return;
    }
    if (SESSION_STEP_END_EVENTS[evt.type]) {
      const existing = sessionStates.get(sid);
      if (existing !== undefined) {
        existing.activeRequestModel = undefined;
      }
      return;
    }
    if (SESSION_STATUS_EVENTS[evt.type] && sessionStates.has(sid)) {
      const statusType = extractEventStatusType(payload);
      if (statusType === "idle") {
        markSessionIdle(sid);
      } else if (statusType === "busy" || statusType === "retry") {
        markSessionActive(sid);
      }
      return;
    }
    if (SESSION_ACTIVITY_EVENTS[evt.type] && sessionStates.has(sid)) {
      markSessionActive(sid);
      return;
    }
    if (SESSION_IDLE_EVENTS[evt.type] && sessionStates.has(sid)) {
      markSessionIdle(sid);
    }
  }

  return {
    rememberActiveRequestModel,
    rememberSelectedModel,
    lookupAndTouch,
    handleLifecycleEvent,
    clear() {
      sessionStates.clear();
      idleSessions.clear();
    },
  };
}

export async function setupOpenCodeV2Plugin(
  ctx: OpenCodeV2PluginContext = {},
): Promise<() => Promise<void>> {
  const noop = async (): Promise<void> => {};
  if (
    !ctx ||
    typeof ctx.session?.hook !== "function" ||
    typeof ctx.tool?.hook !== "function"
  ) {
    return noop;
  }

  const gate = createAdapterModelGate();
  if (!gate) return noop;
  const { guard, lookup, suffix } = gate;
  const tracker = createSessionModelTracker();
  const disposables: OpenCodeV2Disposable[] = [];

  emitDebugLog("opencode-v2", "loaded");

  async function fetchV2SessionRecord(
    sid: string,
  ): Promise<OpenCodeV2SessionRecord | undefined> {
    if (typeof ctx.session?.get !== "function") {
      return undefined;
    }
    try {
      const raw = await ctx.session.get({ sessionID: sid });
      if (!raw || typeof raw !== "object") {
        return undefined;
      }
      if ("data" in raw && raw.data !== undefined) {
        return raw.data;
      }
      return raw as OpenCodeV2SessionRecord;
    } catch {
      return undefined;
    }
  }

  async function resolveV2ToolModel(
    input: OpenCodeV2ToolBeforeInput,
  ): Promise<ResolvedModel | undefined> {
    const stored = tracker.lookupAndTouch(input?.sessionID);
    if (stored?.modelId) {
      return stored;
    }
    const sid =
      typeof input?.sessionID === "string" && input.sessionID.trim().length > 0
        ? input.sessionID.trim()
        : undefined;
    if (sid) {
      const record = await fetchV2SessionRecord(sid);
      const fetched = extractOpenCodeModel(record?.model);
      if (fetched.modelId) {
        tracker.rememberSelectedModel(sid, fetched);
        return fetched;
      }
    }
    return undefined;
  }

  try {
    const contextHook = await ctx.session.hook("context", async (input) => {
      const model = extractOpenCodeModel(input?.model);
      tracker.rememberActiveRequestModel(input?.sessionID, model);

      if (!lookup(model.modelId) || !steeringEnabled() || !Array.isArray(input.messages)) return;
      const result = injectUserTurnSuffix(input.messages, suffix);
      if (result.changed) {
        emitDebugLog("opencode-v2", "user_suffix_injected", { model: model.modelId });
        applyClonedMessagesInPlace(input.messages, result.messages);
      }
    });
    if (contextHook && typeof contextHook.dispose === "function") {
      disposables.push(contextHook);
    }

    const toolHook = await ctx.tool.hook("execute.before", async (input) => {
      const model = await resolveV2ToolModel(input);
      if (!model) {
        return;
      }
      if (!lookup(model.modelId)) return;
      const verdict = inspectToolCall(input.tool, input.input, guard);
      if (verdict.action === "block") {
        emitDebugLog("opencode-v2", "tool_blocked", { ruleId: verdict.ruleId, tool: input.tool });
        throw new Error(`[dsv41f-enhance:${verdict.ruleId}] ${verdict.reason}`);
      }
    });
    if (toolHook && typeof toolHook.dispose === "function") {
      disposables.push(toolHook);
    }
  } catch (err) {
    for (const handle of disposables.splice(0)) {
      try {
        await handle.dispose();
      } catch {
        // Best-effort cleanup on partial registration failure.
      }
    }
    tracker.clear();
    throw err;
  }

  let controller: AbortController | undefined;
  let eventLoop: Promise<void> | undefined;
  if (typeof ctx.event?.subscribe === "function") {
    controller = new AbortController();
    const signal = controller.signal;
    const subscribe = ctx.event.subscribe.bind(ctx.event);
    eventLoop = (async () => {
      try {
        const stream = subscribe({ types: V2_SUBSCRIBED_EVENTS, signal });
        for await (const evt of stream) {
          if (signal.aborted) {
            break;
          }
          tracker.handleLifecycleEvent(evt);
        }
      } catch {
        // Expected on abort/shutdown; must not trigger unhandled rejection.
      }
    })();
  }

  return async (): Promise<void> => {
    controller?.abort();
    for (const handle of disposables.splice(0)) {
      try {
        await handle.dispose();
      } catch {
        // Cleanup failures must not fail plugin unload.
      }
    }
    if (eventLoop) {
      try {
        await eventLoop;
      } catch {
        // Ignore stream shutdown errors.
      }
    }
    tracker.clear();
  };
}

/**
 * Default export matching OpenCode V2 (`>= 2.x`) native plugin module contract
 * (`{ id, setup }`).
 */
const OpenCodeV2Plugin: OpenCodeV2PluginDefinition = {
  id: "hoa-dsv41f-enhance",
  setup: setupOpenCodeV2Plugin,
};

export default OpenCodeV2Plugin;
