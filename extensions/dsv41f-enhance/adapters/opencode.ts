import { buildPromptAddon, inspectToolCall, isDsv41fModel } from "../core/index.mjs";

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

export interface OpenCodePluginInput {
  directory?: string;
  worktree?: string;
}

export interface OpenCodeSystemPart {
  type: "text";
  text: string;
  [key: string]: unknown;
}

export interface OpenCodeSystemTransformInput {
  sessionID?: string;
  model?: OpenCodeModelRef | string | null;
  providerID?: string;
}

export interface OpenCodeSystemTransformOutput {
  system: Array<string | OpenCodeSystemPart> | string;
}

export interface OpenCodeToolBeforeInput {
  tool: string;
  sessionID?: string;
  callID?: string;
  id?: string;
  model?: OpenCodeModelRef | string | null;
  args?: unknown;
  input?: unknown;
}

export interface OpenCodeToolBeforeOutput {
  args?: unknown;
}

export interface OpenCodeEventPayload {
  id?: string;
  sessionID?: string;
  status?: {
    type?: string;
  } | string;
  info?: {
    id?: string;
    sessionID?: string;
  };
  model?: OpenCodeModelRef | string | null;
}

export interface OpenCodeLifecycleEvent {
  type?: string;
  properties?: OpenCodeEventPayload;
  data?: OpenCodeEventPayload;
}

export interface OpenCodeEventInput {
  event?: OpenCodeLifecycleEvent;
}

export interface OpenCodeToolAfterInput {
  tool: string;
  sessionID?: string;
  callID?: string;
}

export interface OpenCodeHooks {
  "experimental.chat.system.transform": (
    input: OpenCodeSystemTransformInput,
    output: OpenCodeSystemTransformOutput,
  ) => Promise<void>;
  "tool.execute.before": (
    input: OpenCodeToolBeforeInput,
    output: OpenCodeToolBeforeOutput,
  ) => Promise<void>;
  "tool.execute.after": (
    input: OpenCodeToolAfterInput,
    output?: unknown,
  ) => Promise<void>;
  event: (input: OpenCodeEventInput) => Promise<void>;
}

export interface OpenCodeV2Disposable {
  dispose: () => void | Promise<void>;
}

export interface OpenCodeV2ContextHookInput {
  sessionID?: string;
  agent?: string;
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
  model?: OpenCodeModelRef | string | null;
  input?: unknown;
  args?: unknown;
}

export interface OpenCodeV2SessionRecord {
  id?: string;
  model?: OpenCodeModelRef | string | null;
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

export interface OpenCodeV2PluginDefinition {
  id: string;
  setup: (ctx: OpenCodeV2PluginContext) => Promise<() => Promise<void>>;
  server: (pluginInput?: OpenCodePluginInput) => Promise<OpenCodeHooks>;
}

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const MAX_IDLE_SESSIONS = 256;
const SESSION_CLEANUP_EVENTS: Record<string, true> = {
  "session.deleted": true,
  "session.ended": true,
  "session.closed": true,
  "session.removed": true,
};
const SESSION_IDLE_EVENTS: Record<string, true> = {
  "session.idle": true,
  "session.execution.succeeded": true,
  "session.execution.failed": true,
  "session.execution.interrupted": true,
};
const SESSION_STATUS_EVENTS: Record<string, true> = {
  "session.status": true,
};
const SESSION_ACTIVITY_EVENTS: Record<string, true> = {
  "session.busy": true,
  "session.execution.started": true,
  "session.step.started": true,
  "session.tool.called": true,
  "message.created": true,
  "message.updated": true,
  "message.part.updated": true,
};
const SESSION_MODEL_EVENTS: Record<string, true> = {
  "session.model.selected": true,
  "session.created": true,
};
const V2_SUBSCRIBED_EVENTS: string[] = [
  ...Object.keys(SESSION_CLEANUP_EVENTS),
  ...Object.keys(SESSION_IDLE_EVENTS),
  ...Object.keys(SESSION_STATUS_EVENTS),
  ...Object.keys(SESSION_ACTIVITY_EVENTS),
  ...Object.keys(SESSION_MODEL_EVENTS),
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
      location.worktree ??
      location.directory ??
      location.project?.worktree ??
      location.project?.directory
    );
  }
  return undefined;
}

function isTextSystemPart(entry: unknown): entry is OpenCodeSystemPart {
  return (
    entry !== null &&
    typeof entry === "object" &&
    "type" in entry &&
    entry.type === "text" &&
    "text" in entry &&
    typeof entry.text === "string"
  );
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
  system: Array<string | OpenCodeSystemPart> | string | undefined,
  addon: string,
  preferTextPart: boolean,
): Array<string | OpenCodeSystemPart> | string | undefined {
  if (Array.isArray(system)) {
    const alreadyPresent = system.some((entry) => {
      const text = extractSystemEntryText(entry);
      return text !== undefined && text.includes(addon);
    });
    if (!alreadyPresent) {
      const useTextPart = preferTextPart || system.some(isTextSystemPart);
      system.push(useTextPart ? { type: "text", text: addon } : addon);
    }
    return system;
  }
  if (typeof system === "string" && !system.includes(addon)) {
    return system ? `${system}\n\n${addon}` : addon;
  }
  return system;
}

interface SessionModelTracker {
  rememberModel: (sessionID: string | undefined, model: ResolvedModel) => void;
  lookupAndTouch: (sessionID: string | undefined) => ResolvedModel | undefined;
  handleLifecycleEvent: (evt: OpenCodeLifecycleEvent | undefined) => void;
  clear: () => void;
}

function createSessionModelTracker(): SessionModelTracker {
  const sessionModels = new Map<string, ResolvedModel>();
  const idleSessions = new Set<string>();

  function touchSession(key: string, model: ResolvedModel): void {
    // Move to most-recently-used position and mark active (non-idle).
    sessionModels.delete(key);
    sessionModels.set(key, model);
    idleSessions.delete(key);
  }

  function markSessionActive(key: string): void {
    const existing = sessionModels.get(key);
    if (existing !== undefined) {
      touchSession(key, existing);
    }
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
    for (const candidate of sessionModels.keys()) {
      if (idleSessions.size <= MAX_IDLE_SESSIONS) {
        break;
      }
      if (!idleSessions.has(candidate)) {
        continue;
      }
      sessionModels.delete(candidate);
      idleSessions.delete(candidate);
    }
  }

  function rememberModel(sessionID: string | undefined, model: ResolvedModel): void {
    if (typeof sessionID !== "string" || sessionID.trim().length === 0) {
      return;
    }
    const key = sessionID.trim();
    // Never evict active or in-flight sessions; only prune idle entries if needed.
    touchSession(key, model);
    pruneIdleSessions();
  }

  function lookupAndTouch(sessionID: string | undefined): ResolvedModel | undefined {
    const key =
      typeof sessionID === "string" && sessionID.trim().length > 0 ? sessionID.trim() : undefined;
    if (key === undefined) {
      return undefined;
    }
    const stored = sessionModels.get(key);
    if (stored !== undefined) {
      touchSession(key, stored);
    }
    return stored;
  }

  function extractEventSessionId(payload: OpenCodeEventPayload | undefined): string | undefined {
    const raw =
      payload?.info?.id ??
      payload?.info?.sessionID ??
      payload?.sessionID ??
      payload?.id;
    return typeof raw === "string" && raw.trim().length > 0 ? raw.trim() : undefined;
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
      sessionModels.delete(sid);
      idleSessions.delete(sid);
      return;
    }
    if (SESSION_MODEL_EVENTS[evt.type]) {
      const selected = extractOpenCodeModel(payload?.model);
      if (selected.modelId) {
        rememberModel(sid, selected);
      }
      return;
    }
    if (SESSION_STATUS_EVENTS[evt.type] && sessionModels.has(sid)) {
      const statusType = extractEventStatusType(payload);
      if (statusType === "idle") {
        idleSessions.add(sid);
        pruneIdleSessions();
      } else if (statusType === "busy" || statusType === "retry") {
        markSessionActive(sid);
      }
      return;
    }
    if (SESSION_ACTIVITY_EVENTS[evt.type] && sessionModels.has(sid)) {
      markSessionActive(sid);
      return;
    }
    if (SESSION_IDLE_EVENTS[evt.type] && sessionModels.has(sid)) {
      idleSessions.add(sid);
      pruneIdleSessions();
    }
  }

  return {
    rememberModel,
    lookupAndTouch,
    handleLifecycleEvent,
    clear() {
      sessionModels.clear();
      idleSessions.clear();
    },
  };
}

/**
 * OpenCode V1 server hook factory (`(input) => Promise<Hooks>`) for DeepSeek V4.1 Flash sessions
 * (also applies to OmO Ultimate / `omo-opencode` running inside OpenCode V1).
 * Adds zero prompt tokens and zero tool interception overhead to non-DSv4.1F models.
 */
export const Dsv41fEnhancePlugin = async (
  pluginInput: OpenCodePluginInput = {},
): Promise<OpenCodeHooks> => {
  const cwd = pluginInput.worktree ?? pluginInput.directory;
  const tracker = createSessionModelTracker();

  return {
    "experimental.chat.system.transform": async (input, output) => {
      const model = extractOpenCodeModel(input?.model, input?.providerID);
      tracker.rememberModel(input?.sessionID, model);

      if (!isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const addon = buildPromptAddon(cwd);
      if (!addon) {
        return;
      }

      if (output) {
        const updated = appendPromptAddonToSystem(output.system, addon, false);
        if (typeof updated === "string") {
          output.system = updated;
        }
      }
    },

    "tool.execute.before": async (input, output) => {
      const explicit = extractOpenCodeModel(input?.model);
      const stored = tracker.lookupAndTouch(input?.sessionID);
      const model = explicit.modelId ? explicit : stored;

      if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const verdict = inspectToolCall(input?.tool ?? "", output?.args ?? input?.args ?? input?.input);
      if (verdict.action === "block") {
        throw new Error(`[dsv41f-enhance:${verdict.ruleId}] ${verdict.reason}`);
      }
    },

    "tool.execute.after": async () => {
      // No-op: OpenCode V1 does not guarantee tool.execute.after on throw/cancel;
      // session.idle and session.status(idle) are authoritative turn-end signals.
    },

    event: async (input) => {
      tracker.handleLifecycleEvent(input?.event);
    },
  };
};

/**
 * OpenCode V2 (`>= 2.x`, verified against `opencode v2.5.1`) plugin setup function.
 * Registers `session.hook("context")`, `tool.hook("execute.before")`, and a background
 * `event.subscribe(...)` lifecycle listener, returning a disposer that tears down all handles.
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

  const baseCwd = ctx.worktree ?? ctx.directory ?? extractLocationCwd(ctx.location);
  const tracker = createSessionModelTracker();
  const disposables: OpenCodeV2Disposable[] = [];

  async function resolveV2ToolModel(
    input: OpenCodeV2ToolBeforeInput,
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
    if (sid && typeof ctx.session?.get === "function") {
      try {
        const raw = await ctx.session.get({ sessionID: sid });
        const record: OpenCodeV2SessionRecord | undefined =
          raw && typeof raw === "object" && "data" in raw && raw.data !== undefined
            ? raw.data
            : raw && typeof raw === "object" && "model" in raw
              ? raw
              : undefined;
        const fetched = extractOpenCodeModel(record?.model);
        if (fetched.modelId) {
          tracker.rememberModel(sid, fetched);
          return fetched;
        }
      } catch {
        // Fail-safe as non-DSv4.1F when session lookup is unavailable.
      }
    }
    return undefined;
  }

  try {
    const contextHook = await ctx.session.hook("context", async (input) => {
      const model = extractOpenCodeModel(input?.model, input?.providerID);
      tracker.rememberModel(input?.sessionID, model);

      if (!isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const addon = buildPromptAddon(baseCwd);
      if (!addon) {
        return;
      }

      if (Array.isArray(input?.system)) {
        appendPromptAddonToSystem(input.system, addon, true);
      }
    });
    if (contextHook && typeof contextHook.dispose === "function") {
      disposables.push(contextHook);
    }

    const toolHook = await ctx.tool.hook("execute.before", async (input) => {
      const model = await resolveV2ToolModel(input);
      if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const verdict = inspectToolCall(input?.tool ?? "", input?.input ?? input?.args);
      if (verdict.action === "block") {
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
 * (`{ id, setup, server }`) while keeping V1 `server` / `Dsv41fEnhancePlugin` compatibility.
 */
export const OpenCodeV2Plugin: OpenCodeV2PluginDefinition = {
  id: PLUGIN_ID,
  setup: setupOpenCodeV2Plugin,
  server: Dsv41fEnhancePlugin,
};

export default OpenCodeV2Plugin;
