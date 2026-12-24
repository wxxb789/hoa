import { createAdapterModelGate, createSuffixLogger, injectUserTurnSuffix, steeringEnabled } from "../core/index.mjs";

interface PiContextEvent {
  messages: unknown[];
}

interface PiHookContext {
  model?: { id: string } | null;
}

interface PiExtensionAPI {
  on(
    event: "context",
    handler: (event: PiContextEvent, ctx: PiHookContext) => { messages: unknown[] } | undefined,
  ): void;
}

export default function dsv41fEnhanceExtension(pi: PiExtensionAPI): void {
  const gate = createAdapterModelGate();
  if (!gate) return;
  const { lookup, suffix } = gate;
  const logSuffix = createSuffixLogger("pi-family");

  pi.on("context", ({ messages }, ctx) => {
    const model = ctx.model?.id;
    if (!lookup(model) || !steeringEnabled()) return;
    const result = injectUserTurnSuffix(messages, suffix);
    if (!result.changed) return;
    logSuffix?.(model);
    return { messages: result.messages };
  });
}
