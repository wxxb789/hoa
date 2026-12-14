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
    info?: {
      id?: string;
      sessionID?: string;
    };
  };
}

export interface OpenCodeEventInput {
  event?: OpenCodeLifecycleEvent;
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
  event: (input: OpenCodeEventInput) => Promise<void>;
}

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const MAX_TRACKED_SESSIONS = 256;
const SESSION_CLEANUP_EVENTS = new Set(["session.deleted", "session.ended", "session.closed"]);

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

  function rememberModel(sessionID: string | undefined, model: ResolvedModel): void {
    if (typeof sessionID !== "string" || sessionID.trim().length === 0) {
      return;
    }
    const key = sessionID.trim();
    if (sessionModels.size >= MAX_TRACKED_SESSIONS && !sessionModels.has(key)) {
      const oldest = sessionModels.keys().next().value;
      if (oldest !== undefined) {
        sessionModels.delete(oldest);
      }
    }
    sessionModels.set(key, model);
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
      const model = explicit.modelId
        ? explicit
        : sessionKey !== undefined
          ? sessionModels.get(sessionKey)
          : undefined;

      if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const verdict = inspectToolCall(input?.tool ?? "", output?.args ?? input?.args);
      if (verdict.action === "block") {
        throw new Error(`[dsv41f-enhance:${verdict.ruleId}] ${verdict.reason}`);
      }
    },

    event: async (input) => {
      const evt = input?.event;
      if (!evt || typeof evt.type !== "string" || !SESSION_CLEANUP_EVENTS.has(evt.type)) {
        return;
      }
      const sid = evt.properties?.info?.id ?? evt.properties?.info?.sessionID ?? evt.properties?.sessionID ?? evt.properties?.id;
      if (typeof sid === "string" && sid.trim().length > 0) {
        sessionModels.delete(sid.trim());
      }
    },
  };
};

export default Dsv41fEnhancePlugin;
