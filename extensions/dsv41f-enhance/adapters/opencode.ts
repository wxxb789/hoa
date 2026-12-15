import { buildPromptAddon, inspectToolCall, isDsv41fModel } from "../core/index.mjs";

export interface OpenCodeModelRef {
  id?: string;
  modelID?: string;
  modelId?: string;
  providerID?: string;
  providerId?: string;
  provider?: string;
}

export interface OpenCodePluginInput {
  directory?: string;
  worktree?: string;
}

export interface OpenCodeSystemTransformInput {
  sessionID?: string;
  model?: OpenCodeModelRef | string | null;
  providerID?: string;
}

export interface OpenCodeSystemTransformOutput {
  system: string[] | string;
}

export interface OpenCodeToolBeforeInput {
  tool: string;
  sessionID?: string;
  callID?: string;
  model?: OpenCodeModelRef | string | null;
  args?: unknown;
}

export interface OpenCodeToolBeforeOutput {
  args?: unknown;
}

export interface OpenCodeLifecycleEvent {
  type?: string;
  properties?: {
    id?: string;
    sessionID?: string;
    status?: {
      type?: string;
    } | string;
    info?: {
      id?: string;
      sessionID?: string;
    };
  };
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

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const MAX_IDLE_SESSIONS = 256;
const SESSION_CLEANUP_EVENTS: Record<string, true> = {
  "session.deleted": true,
  "session.ended": true,
  "session.closed": true,
};
const SESSION_IDLE_EVENTS: Record<string, true> = {
  "session.idle": true,
};
const SESSION_STATUS_EVENTS: Record<string, true> = {
  "session.status": true,
};
const SESSION_ACTIVITY_EVENTS: Record<string, true> = {
  "session.busy": true,
  "session.updated": true,
  "message.created": true,
  "message.updated": true,
  "message.part.updated": true,
};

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

/**
 * Native OpenCode plugin adapter for DeepSeek V4.1 Flash sessions
 * (also applies to OmO Ultimate / `omo-opencode` running inside OpenCode).
 * Adds zero prompt tokens and zero tool interception overhead to non-DSv4.1F models.
 */
export const Dsv41fEnhancePlugin = async (
  pluginInput: OpenCodePluginInput = {},
): Promise<OpenCodeHooks> => {
  const cwd = pluginInput.worktree ?? pluginInput.directory;
  const sessionModels = new Map<string, ResolvedModel>();
  const idleSessions = new Set<string>();
  const inFlightCalls = new Map<string, number>();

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

  function extractEventStatusType(evt: OpenCodeLifecycleEvent | undefined): string | undefined {
    const raw = evt?.properties?.status;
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
      if (!idleSessions.has(candidate) || (inFlightCalls.get(candidate) ?? 0) > 0) {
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

  function extractEventSessionId(evt: OpenCodeLifecycleEvent | undefined): string | undefined {
    const raw =
      evt?.properties?.info?.id ??
      evt?.properties?.info?.sessionID ??
      evt?.properties?.sessionID ??
      evt?.properties?.id;
    return typeof raw === "string" && raw.trim().length > 0 ? raw.trim() : undefined;
  }

  return {
    "experimental.chat.system.transform": async (input, output) => {
      const model = extractOpenCodeModel(input?.model, input?.providerID);
      rememberModel(input?.sessionID, model);

      if (!isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const addon = buildPromptAddon(cwd);
      if (!addon) {
        return;
      }

      if (Array.isArray(output?.system)) {
        if (!output.system.some((entry) => typeof entry === "string" && entry.includes(addon))) {
          output.system.push(addon);
        }
      } else if (typeof output?.system === "string" && !output.system.includes(addon)) {
        output.system = output.system ? `${output.system}\n\n${addon}` : addon;
      }
    },

    "tool.execute.before": async (input, output) => {
      const explicit = extractOpenCodeModel(input?.model);
      const sessionKey =
        typeof input?.sessionID === "string" && input.sessionID.trim().length > 0
          ? input.sessionID.trim()
          : undefined;
      const stored = sessionKey !== undefined ? sessionModels.get(sessionKey) : undefined;
      if (sessionKey !== undefined && stored !== undefined) {
        touchSession(sessionKey, stored);
      }
      const model = explicit.modelId ? explicit : stored;

      if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      if (sessionKey !== undefined) {
        inFlightCalls.set(sessionKey, (inFlightCalls.get(sessionKey) ?? 0) + 1);
      }

      const verdict = inspectToolCall(input?.tool ?? "", output?.args ?? input?.args);
      if (verdict.action === "block") {
        if (sessionKey !== undefined) {
          const nextCount = (inFlightCalls.get(sessionKey) ?? 1) - 1;
          if (nextCount <= 0) {
            inFlightCalls.delete(sessionKey);
          } else {
            inFlightCalls.set(sessionKey, nextCount);
          }
        }
        throw new Error(`[dsv41f-enhance:${verdict.ruleId}] ${verdict.reason}`);
      }
    },

    "tool.execute.after": async (input) => {
      const sessionKey =
        typeof input?.sessionID === "string" && input.sessionID.trim().length > 0
          ? input.sessionID.trim()
          : undefined;
      if (sessionKey === undefined) {
        return;
      }
      const nextCount = (inFlightCalls.get(sessionKey) ?? 0) - 1;
      if (nextCount <= 0) {
        inFlightCalls.delete(sessionKey);
      } else {
        inFlightCalls.set(sessionKey, nextCount);
      }
    },

    event: async (input) => {
      const evt = input?.event;
      if (!evt || typeof evt.type !== "string") {
        return;
      }
      const sid = extractEventSessionId(evt);
      if (!sid) {
        return;
      }
      if (SESSION_CLEANUP_EVENTS[evt.type]) {
        sessionModels.delete(sid);
        idleSessions.delete(sid);
        inFlightCalls.delete(sid);
        return;
      }
      if (SESSION_STATUS_EVENTS[evt.type] && sessionModels.has(sid)) {
        const statusType = extractEventStatusType(evt);
        if (statusType === "idle") {
          if ((inFlightCalls.get(sid) ?? 0) <= 0) {
            idleSessions.add(sid);
            pruneIdleSessions();
          }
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
        // Never zero active in-flight counts; only mark idle when no calls are in-flight.
        if ((inFlightCalls.get(sid) ?? 0) > 0) {
          return;
        }
        idleSessions.add(sid);
        pruneIdleSessions();
      }
    },
  };
};

export default Dsv41fEnhancePlugin;
