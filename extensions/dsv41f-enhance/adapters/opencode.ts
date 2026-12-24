import { createAdapterModelGate, createSuffixLogger, injectUserTurnSuffix, steeringEnabled } from "../core/index.mjs";

interface ContextInput {
  model?: { id: string; providerID: string; variant?: string };
  messages: unknown[];
}

interface Disposable {
  dispose(): void | Promise<void>;
}

interface PluginContext {
  session: {
    hook(name: "context", handler: (input: ContextInput) => void): Disposable | Promise<Disposable>;
  };
}

export async function setupOpenCodeV2Plugin(ctx: PluginContext): Promise<() => Promise<void>> {
  const gate = createAdapterModelGate();
  if (!gate) return async () => {};
  const { lookup, suffix } = gate;
  const logSuffix = createSuffixLogger("opencode-v2");

  // The context hook supplies the model for this request, including fallback routes.
  const handle = await ctx.session.hook("context", ({ model, messages }) => {
    if (!lookup(model?.id) || !steeringEnabled()) return;
    const result = injectUserTurnSuffix(messages, suffix);
    if (!result.changed) return;
    for (let i = 0; i < messages.length; i += 1) {
      if (messages[i] !== result.messages[i]) messages[i] = result.messages[i];
    }
    logSuffix?.(model?.id);
  });
  return async () => { await handle.dispose(); };
}

export default { id: "hoa-dsv41f-enhance", setup: setupOpenCodeV2Plugin };
