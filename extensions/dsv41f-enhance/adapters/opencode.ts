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
import type { EditLoopBreaker } from "../core/index.d.ts";

export const PLUGIN_ID = "hoa-dsv41f-enhance";

export interface OpenCodeModelRef {
  id?: string;
  modelID?: string;
  modelId?: string;
  providerID?: string;
  providerId?: string;
  provider?: string;
}

export interface OpenCodeLocation {
  directory?: string;
  worktree?: string;
  workspaceID?: string;
  project?: {
    id?: string;
    directory?: string;
    worktree?: string;
  };
}

export interface OpenCodeSystemPart {
  type: "text";
  text: string;
  [key: string]: unknown;
}

export interface OpenCodeEventPayload {
  id?: string;
  sessionID?: string;
  directory?: string;
  worktree?: string;
  location?: OpenCodeLocation | string;
  status?: {
    type?: string;
  } | string;
  info?: {
    id?: string;
    sessionID?: string;
    directory?: string;
    worktree?: string;
    location?: OpenCodeLocation | string;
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

export interface OpenCodeLifecycleEvent {
  type?: string;
  properties?: OpenCodeEventPayload;
  data?: OpenCodeEventPayload;
}

export interface OpenCodeV2Disposable {
  dispose: () => void | Promise<void>;
}

export interface OpenCodeV2ContextHookInput {
  sessionID?: string;
  agent?: string;
  directory?: string;
  worktree?: string;
  location?: OpenCodeLocation | string;
  model?: OpenCodeModelRef | string | null;
  providerID?: string;
  system?: Array<string | OpenCodeSystemPart>;
  messages?: unknown[];
  tools?: Record<string, unknown>;
  options?: Record<string, unknown>;
}

export interface OpenCodeV2ToolBeforeInput {
  tool: string;
  sessionID?: string;
  agent?: string;
  messageID?: string;
  id?: string;
  callID?: string;
  codemode?: boolean;
  directory?: string;
  worktree?: string;
  cwd?: string;
  model?: OpenCodeModelRef | string | null;
  input?: unknown;
  args?: unknown;
}

export interface OpenCodeV2ToolAfterInput {
  tool: string;
  sessionID?: string;
  agent?: string;
  messageID?: string;
  id?: string;
  callID?: string;
  directory?: string;
  worktree?: string;
  cwd?: string;
  model?: OpenCodeModelRef | string | null;
  input?: unknown;
  args?: unknown;
  output?: unknown;
  result?: unknown;
  metadata?: unknown;
  error?: unknown;
  isError?: boolean;
  status?: string;
}

export interface OpenCodeV2SessionRecord {
  id?: string;
  model?: OpenCodeModelRef | string | null;
  directory?: string;
  worktree?: string;
  location?: OpenCodeLocation | string;
}

export interface OpenCodeV2PluginContext {
  location?: OpenCodeLocation | string;
  directory?: string;
  worktree?: string;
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
      handler: (input: OpenCodeV2ToolBeforeInput & OpenCodeV2ToolAfterInput) => void | Promise<void>,
    ) => OpenCodeV2Disposable | Promise<OpenCodeV2Disposable>;
  };
  event?: {
    subscribe?: (options?: {
      types?: string[];
      signal?: AbortSignal;
    }) => AsyncIterable<OpenCodeLifecycleEvent>;
  };
}

export interface OpenCodeV2PluginDefinition {
  id: string;
  setup: (ctx: OpenCodeV2PluginContext) => Promise<() => Promise<void>>;
}

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const MAX_IDLE_SESSIONS = 256;
const MAX_IN_FLIGHT_CALLS = 512;
const MAX_TRACKED_SESSION_CWDS = 256;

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

function extractLocationCwd(location: OpenCodeLocation | string | undefined): string | undefined {
  if (typeof location === "string" && location.trim().length > 0) {
    return location.trim();
  }
  if (location && typeof location === "object") {
    return (
      location.directory ??
      location.worktree ??
      location.project?.directory ??
      location.project?.worktree
    );
  }
  return undefined;
}

function resolveToolCwd(
  input: { cwd?: string; directory?: string; worktree?: string } | undefined,
  fallbackCwd: string | undefined,
): string | undefined {
  const direct = input?.cwd ?? input?.directory ?? input?.worktree ?? fallbackCwd;
  if (typeof direct === "string" && direct.trim().length > 0) {
    return direct.trim();
  }
  return undefined;
}

/**
 * Detect structured tool execution errors in OpenCode V2 `tool.hook("execute.after")` payloads.
 *
 * Uses ONLY structured fields (`isError`, `error`, `status`, `metadata.error`, `metadata.isError`)
 * — never scrapes free-form output text (which false-positives when a successful edit echoes diff
 * or LSP output containing `"error:"`).
 */
function isOpenCodeToolOutcomeError(
  input:
    | {
        isError?: boolean;
        error?: unknown;
        status?: string;
        output?: unknown;
        result?: unknown;
        metadata?: unknown;
      }
    | undefined,
): boolean {
  if (input?.isError === true || Boolean(input?.error)) {
    return true;
  }
  if (typeof input?.status === "string") {
    const st = input.status.trim().toLowerCase();
    if (st === "error" || st === "failed" || st === "failure") {
      return true;
    }
  }
  const outRec =
    input?.output && typeof input.output === "object"
      ? (input.output as Record<string, unknown>)
      : input?.result && typeof input.result === "object"
        ? (input.result as Record<string, unknown>)
        : undefined;
  if (outRec) {
    if (outRec.isError === true || Boolean(outRec.error)) {
      return true;
    }
    if (typeof outRec.status === "string") {
      const st = outRec.status.trim().toLowerCase();
      if (st === "error" || st === "failed" || st === "failure") {
        return true;
      }
    }
    const meta =
      outRec.metadata && typeof outRec.metadata === "object"
        ? (outRec.metadata as Record<string, unknown>)
        : undefined;
    if (meta && (meta.isError === true || Boolean(meta.error))) {
      return true;
    }
  }
  const directMeta =
    input?.metadata && typeof input.metadata === "object"
      ? (input.metadata as Record<string, unknown>)
      : undefined;
  if (directMeta && (directMeta.isError === true || Boolean(directMeta.error))) {
    return true;
  }
  return false;
}

interface TrackedInFlightCall {
  sessionKey: string;
  tool: string;
  args: unknown;
  cwd?: string;
}

function normalizeSessionKey(sessionID: unknown): string {
  return typeof sessionID === "string" && sessionID.trim().length > 0
    ? sessionID.trim()
    : "__default__";
}

function makeCompositeCallKey(
  sessionID: unknown,
  callID: unknown,
): string | undefined {
  if (typeof callID !== "string" || callID.length === 0) {
    return undefined;
  }
  return `${normalizeSessionKey(sessionID)}::${callID}`;
}

/**
 * Bounded LRU tracker for in-flight OpenCode V2 tool calls with per-session eviction so
 * aborted or unhandled tool calls that never reach `execute.after` never leak memory indefinitely.
 *
 * Always keyed by composite `${sessionId}::${callId}` so concurrent sessions reusing provider
 * call IDs (e.g. `call_1`) can never cross-contaminate LP1 strike counts.
 */
function createInFlightCallStore() {
  const calls = new Map<string, TrackedInFlightCall>();

  function record(sessionID: unknown, callID: unknown, entry: TrackedInFlightCall): void {
    const callKey = makeCompositeCallKey(sessionID, callID);
    if (!callKey) {
      return;
    }
    if (calls.has(callKey)) {
      calls.delete(callKey);
    } else if (calls.size >= MAX_IN_FLIGHT_CALLS) {
      const oldest = calls.keys().next().value;
      if (oldest !== undefined) {
        calls.delete(oldest);
      }
    }
    calls.set(callKey, entry);
  }

  function consume(sessionID: unknown, callID: unknown): TrackedInFlightCall | undefined {
    const callKey = makeCompositeCallKey(sessionID, callID);
    if (!callKey) {
      return undefined;
    }
    const existing = calls.get(callKey);
    if (existing !== undefined) {
      calls.delete(callKey);
    }
    return existing;
  }

  function clearSession(sessionKey: string): void {
    for (const [key, entry] of calls.entries()) {
      if (entry.sessionKey === sessionKey) {
        calls.delete(key);
      }
    }
  }

  function clear(): void {
    calls.clear();
  }

  return { record, consume, clearSession, clear };
}

function extractPayloadCwd(payload: OpenCodeEventPayload | undefined): string | undefined {
  const direct =
    payload?.directory ??
    payload?.worktree ??
    extractLocationCwd(payload?.location) ??
    payload?.info?.directory ??
    payload?.info?.worktree ??
    extractLocationCwd(payload?.info?.location);
  return typeof direct === "string" && direct.trim().length > 0 ? direct.trim() : undefined;
}

/**
 * Replace only the modified element(s) in-place inside `targetMessages` so OpenCode V2's
 * `session.hook("context")` (which reads the mutated `input.messages` array reference)
 * observe the cloned message while the original message/part objects stay unmutated.
 */
function applyClonedMessagesInPlace(
  targetMessages: unknown[],
  nextMessages: readonly unknown[],
): void {
  if (targetMessages.length !== nextMessages.length) {
    targetMessages.splice(0, targetMessages.length, ...nextMessages);
    return;
  }
  for (let i = 0; i < nextMessages.length; i += 1) {
    if (targetMessages[i] !== nextMessages[i]) {
      targetMessages[i] = nextMessages[i];
    }
  }
}

function extractSystemEntryText(entry: unknown): string | undefined {
  if (typeof entry === "string") {
    return entry;
  }
  if (entry !== null && typeof entry === "object" && "text" in entry && typeof entry.text === "string") {
    return entry.text;
  }
  return undefined;
}

function appendPromptAddonToSystem(
  system: Array<string | OpenCodeSystemPart>,
  addon: string,
): void {
  const alreadyPresent = system.some((entry) => {
    const text = extractSystemEntryText(entry);
    return text !== undefined && text.includes(addon);
  });
  if (!alreadyPresent) {
    system.push({ type: "text", text: addon });
  }
}

function runOpenCodeToolGuards(
  loopBreaker: EditLoopBreaker,
  sessionKey: string,
  toolName: string,
  toolArgs: unknown,
  cwd: string | undefined,
): void {
  const loopVerdict = loopBreaker.beforeToolCall(sessionKey, toolName, toolArgs, cwd);
  if (loopVerdict.action === "block") {
    emitDebugLog("opencode-v2", "tool_blocked", { ruleId: loopVerdict.ruleId, tool: toolName });
    throw new Error(`[dsv41f-enhance:${loopVerdict.ruleId}] ${loopVerdict.reason}`);
  }
  const wtVerdict = inspectWorktreeRelativePath(toolName, toolArgs, cwd);
  if (wtVerdict.action === "block") {
    loopBreaker.recordOutcome(sessionKey, toolName, toolArgs, true, cwd);
    emitDebugLog("opencode-v2", "tool_blocked", { ruleId: wtVerdict.ruleId, tool: toolName });
    throw new Error(`[dsv41f-enhance:${wtVerdict.ruleId}] ${wtVerdict.reason}`);
  }
  const verdict = inspectToolCall(toolName, toolArgs);
  if (verdict.action === "block") {
    emitDebugLog("opencode-v2", "tool_blocked", { ruleId: verdict.ruleId, tool: toolName });
    throw new Error(`[dsv41f-enhance:${verdict.ruleId}] ${verdict.reason}`);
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

function createSessionModelTracker(
  onSessionCleanup?: (sessionID: string) => void,
  onSessionIdle?: (sessionID: string) => void,
  onSessionCwd?: (sessionID: string, cwd: string) => void,
): SessionModelTracker {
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
    onSessionIdle?.(key);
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
    // Never evict active or in-flight sessions; only prune idle entries if needed.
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
      onSessionCleanup?.(sid);
      return;
    }
    const evtCwd = extractPayloadCwd(payload);
    if (evtCwd) {
      onSessionCwd?.(sid, evtCwd);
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

/**
 * OpenCode V2 (`>= 2.x`, verified against `opencode v2.6.7`) plugin setup function.
 * Registers `session.hook("context")`, `tool.hook("execute.before")`, `tool.hook("execute.after")`,
 * and a background `event.subscribe(...)` lifecycle listener, returning a disposer that tears down
 * all handles.
 */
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

  const baseCwd = ctx.directory ?? ctx.worktree ?? extractLocationCwd(ctx.location);
  const loopBreaker = createEditLoopBreaker();
  const sessionCwds = new Map<string, string>();
  const inFlightCalls = createInFlightCallStore();

  function rememberSessionCwd(sessionID: string | undefined, cwd: string | undefined): void {
    if (
      typeof sessionID !== "string" ||
      sessionID.trim().length === 0 ||
      typeof cwd !== "string" ||
      cwd.trim().length === 0
    ) {
      return;
    }
    const key = sessionID.trim();
    if (sessionCwds.has(key)) {
      sessionCwds.delete(key);
    } else if (sessionCwds.size >= MAX_TRACKED_SESSION_CWDS) {
      const oldest = sessionCwds.keys().next().value;
      if (oldest !== undefined) {
        sessionCwds.delete(oldest);
      }
    }
    sessionCwds.set(key, cwd.trim());
  }

  const tracker = createSessionModelTracker(
    (sid) => {
      loopBreaker.clearSession(sid);
      inFlightCalls.clearSession(sid);
      sessionCwds.delete(sid);
    },
    (sid) => {
      inFlightCalls.clearSession(sid);
    },
    (sid, cwd) => {
      rememberSessionCwd(sid, cwd);
    },
  );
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

  function extractRecordCwd(record: OpenCodeV2SessionRecord | undefined): string | undefined {
    const direct = record?.directory ?? record?.worktree ?? extractLocationCwd(record?.location);
    return typeof direct === "string" && direct.trim().length > 0 ? direct.trim() : undefined;
  }

  async function resolveV2ToolModel(
    input: OpenCodeV2ToolBeforeInput | OpenCodeV2ToolAfterInput,
  ): Promise<ResolvedModel | undefined> {
    const explicit = extractOpenCodeModel(input?.model);
    if (explicit.modelId) {
      return explicit;
    }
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
      const locCwd = extractRecordCwd(record);
      if (locCwd) {
        rememberSessionCwd(sid, locCwd);
      }
      const fetched = extractOpenCodeModel(record?.model);
      if (fetched.modelId) {
        tracker.rememberSelectedModel(sid, fetched);
        return fetched;
      }
    }
    return undefined;
  }

  async function resolveV2ToolCwd(
    input: OpenCodeV2ToolBeforeInput | OpenCodeV2ToolAfterInput,
    sessionKey: string,
    recordedCwd?: string,
  ): Promise<string | undefined> {
    const direct = resolveToolCwd(input, undefined);
    if (direct) {
      if (sessionKey !== "__default__") {
        rememberSessionCwd(sessionKey, direct);
      }
      return direct;
    }
    if (recordedCwd) {
      return recordedCwd;
    }
    const cached = sessionCwds.get(sessionKey);
    if (cached) {
      return cached;
    }
    if (sessionKey !== "__default__") {
      const record = await fetchV2SessionRecord(sessionKey);
      const locCwd = extractRecordCwd(record);
      if (locCwd) {
        rememberSessionCwd(sessionKey, locCwd);
        return locCwd;
      }
    }
    return baseCwd;
  }

  try {
    const contextHook = await ctx.session.hook("context", async (input) => {
      const model = extractOpenCodeModel(input?.model, input?.providerID);
      tracker.rememberActiveRequestModel(input?.sessionID, model);
      const ctxCwd =
        input?.directory ?? input?.worktree ?? extractLocationCwd(input?.location);
      if (ctxCwd) {
        rememberSessionCwd(input?.sessionID, ctxCwd);
      }

      const profile = resolveModelProfile(model.modelId, model.providerId);
      if (!profile) {
        return;
      }

      if (isUserTurnSteerEnabled(profile) && Array.isArray(input?.messages)) {
        const suffix = getUserTurnSuffix(profile);
        if (suffix) {
          const result = injectUserTurnSuffix(input.messages, suffix, {
            sentinel: getUserTurnSuffixSentinel(profile),
          });
          if (result.changed) {
            emitDebugLog("opencode-v2", "user_suffix_injected", {
              hook: "session:context",
              profile: profile.id,
              model: model.modelId,
            });
            applyClonedMessagesInPlace(input.messages, result.messages);
          }
        }
      }

      if (isSystemPromptEnabled(profile) && Array.isArray(input?.system)) {
        const sid =
          typeof input?.sessionID === "string" && input.sessionID.trim().length > 0
            ? input.sessionID.trim()
            : undefined;
        const effectiveCwd =
          ctxCwd ?? (sid ? sessionCwds.get(sid) : undefined) ?? baseCwd;
        const addon = buildPromptAddon(effectiveCwd, { profile, cache: true });
        if (addon) {
          appendPromptAddonToSystem(input.system, addon);
        }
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
      const profile = resolveModelProfile(model.modelId, model.providerId);
      if (!profile || profile.shellGuard === false) {
        return;
      }

      const sessionKey = normalizeSessionKey(input?.sessionID);
      const toolName = input?.tool ?? "";
      const toolArgs = input?.input ?? input?.args;
      const toolCwd = await resolveV2ToolCwd(input, sessionKey);
      runOpenCodeToolGuards(loopBreaker, sessionKey, toolName, toolArgs, toolCwd);

      const callKey = input?.callID ?? input?.id;
      if (typeof callKey === "string" && callKey.length > 0) {
        inFlightCalls.record(sessionKey, callKey, {
          sessionKey,
          tool: toolName,
          args: toolArgs,
          cwd: toolCwd,
        });
      }
    });
    if (toolHook && typeof toolHook.dispose === "function") {
      disposables.push(toolHook);
    }

    try {
      const toolAfterHook = await ctx.tool.hook("execute.after", async (input) => {
        const explicitSession =
          typeof input?.sessionID === "string" && input.sessionID.trim().length > 0
            ? input.sessionID.trim()
            : undefined;
        const callKey = input?.callID ?? input?.id;
        const recorded =
          typeof callKey === "string"
            ? inFlightCalls.consume(explicitSession, callKey)
            : undefined;
        const model = await resolveV2ToolModel(input);
        if (!model) {
          return;
        }
        const profile = resolveModelProfile(model.modelId, model.providerId);
        if (!profile || profile.shellGuard === false) {
          return;
        }
        const sessionKey = recorded?.sessionKey ?? explicitSession;
        if (!sessionKey) {
          return;
        }
        const failed = isOpenCodeToolOutcomeError(input);
        const toolCwd = await resolveV2ToolCwd(input, sessionKey, recorded?.cwd);
        loopBreaker.recordOutcome(
          sessionKey,
          recorded?.tool ?? input?.tool ?? "",
          recorded?.args ?? input?.input ?? input?.args,
          failed,
          toolCwd,
        );
      });
      if (toolAfterHook && typeof toolAfterHook.dispose === "function") {
        disposables.push(toolAfterHook);
      }
    } catch {
      // Older V2 hosts without `execute.after` must not fail plugin setup.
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
    inFlightCalls.clear();
    sessionCwds.clear();
  };
}

/**
 * Default export matching OpenCode V2 (`>= 2.x`) native plugin module contract
 * (`{ id, setup }`).
 */
export const OpenCodeV2Plugin: OpenCodeV2PluginDefinition = {
  id: PLUGIN_ID,
  setup: setupOpenCodeV2Plugin,
};

export default OpenCodeV2Plugin;
