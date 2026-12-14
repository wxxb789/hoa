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

export interface OpenCodeHooks {
  "experimental.chat.system.transform": (
    input: OpenCodeSystemTransformInput,
    output: OpenCodeSystemTransformOutput,
  ) => Promise<void>;
  "tool.execute.before": (
    input: OpenCodeToolBeforeInput,
    output: OpenCodeToolBeforeOutput,
  ) => Promise<void>;
}

interface ResolvedModel {
  modelId: string | undefined;
  providerId: string | undefined;
}

const DEFAULT_SESSION_KEY = "__default__";
const MAX_TRACKED_SESSIONS = 256;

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
 * Native OpenCode plugin adapter for DeepSeek V4.1 Flash sessions.
 * Adds zero prompt tokens and zero tool interception overhead to non-DSv4.1F models.
 */
export const Dsv41fEnhancePlugin = async (
  pluginInput: OpenCodePluginInput = {},
): Promise<OpenCodeHooks> => {
  const cwd = pluginInput.worktree ?? pluginInput.directory;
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

  return {
    "experimental.chat.system.transform": async (input, output) => {
      const sessionKey = input?.sessionID ?? DEFAULT_SESSION_KEY;
      const model = extractOpenCodeModel(input?.model, input?.providerID);
      rememberModel(sessionKey, model);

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
      const sessionKey = input?.sessionID ?? DEFAULT_SESSION_KEY;
      const explicit = extractOpenCodeModel(input?.model);
      const model = explicit.modelId
        ? explicit
        : (sessionModels.get(sessionKey) ?? sessionModels.get(DEFAULT_SESSION_KEY));

      if (!model || !isDsv41fModel(model.modelId, model.providerId)) {
        return;
      }

      const verdict = inspectToolCall(input?.tool ?? "", output?.args ?? input?.args);
      if (verdict.action === "block") {
        throw new Error(`[dsv41f-enhance:${verdict.ruleId}] ${verdict.reason}`);
      }
    },
  };
};

export default Dsv41fEnhancePlugin;
