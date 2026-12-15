import { describe, expect, test } from "bun:test";

import { buildPromptAddon } from "../core/index.mjs";
import piFamilyExtension, {
  type PiBeforeAgentStartEvent,
  type PiExtensionAPI,
  type PiHookContext,
  type PiToolCallEvent,
} from "../adapters/pi-family.ts";
import openCodeDefaultPlugin, {
  Dsv41fEnhancePlugin as openCodePlugin,
  OpenCodeV2Plugin,
  PLUGIN_ID as OPENCODE_PLUGIN_ID,
  setupOpenCodeV2Plugin,
  type OpenCodeLifecycleEvent,
  type OpenCodeV2ContextHookInput,
  type OpenCodeV2PluginContext,
  type OpenCodeV2ToolBeforeInput,
} from "../adapters/opencode.ts";
import * as dshPlugin from "../adapters/dsh.mjs";
import { PKG_ROOT, withTempWorkspace, withTempWorkspaceAsync } from "./helpers.ts";

const DS_MODEL = { id: "deepseek-v4.1-flash", providerID: "deepseek" };
const OTHER_MODEL = { id: "example-model-b", providerID: "example-provider" };
const L27_CMD = "echo hi > out.py";
const L27_RE = /\[dsv41f-enhance:L27\]/;

describe("adapter contract: pi-family (omp / pi / omo)", () => {
  function setupPiHarness() {
    let onStart: ((e: PiBeforeAgentStartEvent, c?: PiHookContext) => any) | undefined;
    let onTool: ((e: PiToolCallEvent, c?: PiHookContext) => any) | undefined;
    const api: PiExtensionAPI = {
      on(event: string, handler: any) {
        if (event === "before_agent_start") onStart = handler;
        if (event === "tool_call") onTool = handler;
      },
    };
    piFamilyExtension(api);
    return { onStart: onStart!, onTool: onTool! };
  }

  test("non-DSv4.1F models receive 0 prompt modification and 0 blocks", () => {
    const { onStart, onTool } = setupPiHarness();
    const ctx: PiHookContext = {
      model: { id: "example-model-a", provider: "example-provider" },
      cwd: PKG_ROOT,
    };
    expect(onStart({ systemPrompt: "Base prompt" }, ctx)).toBeUndefined();
    expect(onStart({ systemPrompt: ["Section A", "Section B"] }, ctx)).toBeUndefined();
    expect(
      onTool({ toolName: "bash", input: { command: L27_CMD } }, ctx),
    ).toBeUndefined();
  });

  test("DSv4.1F models preserve string systemPrompt shape and block violations", () => {
    const { onStart, onTool } = setupPiHarness();
    withTempWorkspace(["go.mod"], (dir) => {
      const ctxObj: PiHookContext = {
        model: { id: "deepseek-v4.1-flash-fast", provider: "deepseek" },
        cwd: dir,
      };
      const startRes = onStart({ systemPrompt: "Base prompt" }, ctxObj);
      expect(typeof startRes?.systemPrompt).toBe("string");
      expect(startRes?.systemPrompt).toBe(`Base prompt\n\n${buildPromptAddon(dir)}`);

      // Idempotent when addon is already present in string prompt.
      expect(onStart({ systemPrompt: startRes?.systemPrompt }, ctxObj)).toBeUndefined();

      const blockRes = onTool(
        { toolName: "bash", input: { command: "pytest 2>&1 | tail -n 20" } },
        { model: "opencode-go/deepseek-v4.1-flash" },
      );
      expect(blockRes?.block).toBe(true);
      expect(blockRes?.reason).toContain("tail/head");

      const allowRes = onTool(
        { toolName: "bash", input: { command: "pytest" } },
        ctxObj,
      );
      expect(allowRes).toBeUndefined();
    });
  });

  test("OMP native string[] systemPrompt preserves all existing sections without clobbering", () => {
    const { onStart } = setupPiHarness();
    withTempWorkspace(["pyproject.toml"], (dir) => {
      const originalSections = ["Host section 1", "Host section 2"];
      const ctxObj: PiHookContext = {
        model: { id: "deepseek-v4.1-flash", provider: "deepseek" },
        cwd: dir,
        sessionId: "omp-s1",
      };
      const startRes = onStart({ systemPrompt: originalSections }, ctxObj);
      expect(Array.isArray(startRes?.systemPrompt)).toBe(true);
      const resultSections = startRes?.systemPrompt as string[];
      expect(resultSections).toHaveLength(3);
      expect(resultSections[0]).toBe("Host section 1");
      expect(resultSections[1]).toBe("Host section 2");
      expect(resultSections[2]).toBe(buildPromptAddon(dir));
      // Original input array must not be mutated.
      expect(originalSections).toEqual(["Host section 1", "Host section 2"]);

      // Idempotent when addon is already present in string[] prompt.
      expect(onStart({ systemPrompt: resultSections }, ctxObj)).toBeUndefined();
    });
  });
});

describe("adapter contract: opencode (V1 server hooks)", () => {
  type V1Hooks = Awaited<ReturnType<typeof openCodePlugin>>;

  const registerV1Ds = (hooks: V1Hooks, sessionID: string, out = { system: ["Base"] }) =>
    hooks["experimental.chat.system.transform"]({ sessionID, model: DS_MODEL }, out);

  const markV1Idle = (hooks: V1Hooks, sessionID: string) =>
    hooks.event({ event: { type: "session.idle", properties: { sessionID } } });

  const runV1Write = (hooks: V1Hooks, sessionID?: string) =>
    hooks["tool.execute.before"](
      sessionID === undefined ? { tool: "bash" } : { tool: "bash", sessionID },
      { args: { command: L27_CMD } },
    );

  async function churnV1IdleSessions(hooks: V1Hooks, prefix: string, count: number) {
    for (let i = 0; i < count; i += 1) {
      const sid = `${prefix}-${i}`;
      await registerV1Ds(hooks, sid);
      await markV1Idle(hooks, sid);
    }
  }

  test("non-DSv4.1F sessions have zero prompt mutation and zero tool throws", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });
    const out = { system: ["Base"] };
    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-other", model: OTHER_MODEL },
      out,
    );
    expect(out.system).toEqual(["Base"]);

    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-other" },
        { args: { command: "cat <<EOF > a.py\nx\nEOF" } },
      ),
    ).resolves.toBeUndefined();
  });

  test("DSv4.1F sessions inject prompt addon, isolate sessions, and clean up on session.deleted", async () => {
    await withTempWorkspaceAsync(["pyproject.toml"], async (asyncDir) => {
      const hooks = await openCodePlugin({ worktree: asyncDir });
      const out = { system: ["Base"] };
      await registerV1Ds(hooks, "s-ds", out);
      expect(out.system).toHaveLength(2);
      expect(out.system[1]).toBe(buildPromptAddon(asyncDir));

      await expect(
        hooks["tool.execute.before"](
          { tool: "bash", sessionID: "s-ds" },
          { args: { command: `gh pr create --body "Fix \`bug\`"` } },
        ),
      ).rejects.toThrow(/\[dsv41f-enhance:L34\]/);

      await expect(
        hooks["tool.execute.before"](
          { tool: "bash", sessionID: "s-ds" },
          { args: { command: `gh pr create --body 'Fix \`bug\`'` } },
        ),
      ).resolves.toBeUndefined();

      // Untracked or missing sessionID must NOT borrow s-ds's DSv4.1F model.
      await expect(runV1Write(hooks, "s-unknown")).resolves.toBeUndefined();
      await expect(runV1Write(hooks)).resolves.toBeUndefined();

      // session.deleted cleans up tracked session entry.
      await hooks.event({
        event: { type: "session.deleted", properties: { info: { id: "s-ds" } } },
      });
      await expect(runV1Write(hooks, "s-ds")).resolves.toBeUndefined();
    });
  });

  test("never evicts active or in-flight sessions when >256 other sessions pass through, and prunes idle ones", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    // Register an active long-lived DSv4.1F session and start an in-flight tool call on it.
    await registerV1Ds(hooks, "s-active");
    await hooks["tool.execute.before"](
      { tool: "bash", sessionID: "s-active" },
      { args: { command: "pytest" } },
    );

    // Churn 300 other sessions (all transitioning to idle) to exceed MAX_IDLE_SESSIONS (256).
    await churnV1IdleSessions(hooks, "s-churn", 300);

    // Active/in-flight session MUST still be tracked and guarded.
    await expect(runV1Write(hooks, "s-active")).rejects.toThrow(L27_RE);

    // Oldest idle churned session was pruned once idle count exceeded 256.
    await expect(runV1Write(hooks, "s-churn-0")).resolves.toBeUndefined();

    // Finish the in-flight call and end the active session via session.ended -> cleaned up.
    await hooks["tool.execute.after"]({ tool: "bash", sessionID: "s-active" });
    await hooks.event({
      event: { type: "session.ended", properties: { sessionID: "s-active" } },
    });
    await expect(runV1Write(hooks, "s-active")).resolves.toBeUndefined();
  });

  test("marks a session idle on session.idle or session.status:idle even if tool.execute.after never fires", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    await registerV1Ds(hooks, "s-failed-tool-a");
    // Start a tool call that throws/cancels so OpenCode V1 skips tool.execute.after.
    await hooks["tool.execute.before"](
      { tool: "bash", sessionID: "s-failed-tool-a" },
      { args: { command: "pytest" } },
    );
    await markV1Idle(hooks, "s-failed-tool-a");

    await registerV1Ds(hooks, "s-failed-tool-b");
    await hooks["tool.execute.before"](
      { tool: "bash", sessionID: "s-failed-tool-b" },
      { args: { command: "pytest" } },
    );
    await hooks.event({
      event: {
        type: "session.status",
        properties: { sessionID: "s-failed-tool-b", status: { type: "idle" } },
      },
    });

    // Churn >256 idle sessions to trigger eviction.
    await churnV1IdleSessions(hooks, "s-idle-a", 270);

    // Both failed-tool sessions transitioned to idle and must be evicted (no permanent leak).
    await expect(runV1Write(hooks, "s-failed-tool-a")).resolves.toBeUndefined();
    await expect(runV1Write(hooks, "s-failed-tool-b")).resolves.toBeUndefined();
  });

  test("does not promote an idle session back to active on session.updated metadata events", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    await registerV1Ds(hooks, "s-renamed-idle");
    await markV1Idle(hooks, "s-renamed-idle");
    // Metadata edit (e.g. session rename) on an idle session must not mark it active.
    await hooks.event({
      event: { type: "session.updated", properties: { info: { id: "s-renamed-idle" } } },
    });

    await churnV1IdleSessions(hooks, "s-idle-upd", 260);
    await expect(runV1Write(hooks, "s-renamed-idle")).resolves.toBeUndefined();
  });

  test("clears idle state and refreshes recency when an idle session transitions back to busy", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    // Register s-resumed first, then mark it idle.
    await registerV1Ds(hooks, "s-resumed");
    await markV1Idle(hooks, "s-resumed");

    // Register s-truly-idle next and mark it idle too.
    await registerV1Ds(hooks, "s-truly-idle");
    await markV1Idle(hooks, "s-truly-idle");

    // Transition s-resumed back to busy via session.status.
    await hooks.event({
      event: {
        type: "session.status",
        properties: { sessionID: "s-resumed", status: { type: "busy" } },
      },
    });

    // Churn 260 idle sessions so cap (256) evicts oldest truly idle sessions.
    await churnV1IdleSessions(hooks, "s-idle-b", 260);

    // s-truly-idle was evicted, while s-resumed (busy) MUST remain tracked and guarded.
    await expect(runV1Write(hooks, "s-truly-idle")).resolves.toBeUndefined();
    await expect(runV1Write(hooks, "s-resumed")).rejects.toThrow(L27_RE);
  });

  test("does not evict busy sessions when >1024 active sessions exist while pruning idle sessions to <=256", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    // Register 1030 active/busy sessions (> 1024).
    for (let i = 0; i < 1030; i += 1) {
      await registerV1Ds(hooks, `s-busy-${i}`);
    }

    // Also churn 260 idle sessions to confirm idle pruning still caps idle sessions at <= 256.
    await churnV1IdleSessions(hooks, "s-idle-cap", 260);

    // The earliest busy session MUST still be tracked and guarded.
    await expect(runV1Write(hooks, "s-busy-0")).rejects.toThrow(L27_RE);

    // Oldest idle session beyond MAX_IDLE_SESSIONS (256) was pruned; recent idle sessions remain.
    await expect(runV1Write(hooks, "s-idle-cap-0")).resolves.toBeUndefined();
    await expect(runV1Write(hooks, "s-idle-cap-259")).rejects.toThrow(L27_RE);
  });
});

describe("adapter contract: opencode (V2 native plugin)", () => {
  function createFakeV2Host(options?: {
    directory?: string;
    sessionRecords?: Record<string, { id: string; model?: { id: string; providerID: string } }>;
  }) {
    const sessionHooks = new Map<string, (input: OpenCodeV2ContextHookInput) => void | Promise<void>>();
    const toolHooks = new Map<string, (input: OpenCodeV2ToolBeforeInput) => void | Promise<void>>();
    const disposed: string[] = [];
    const queue: Array<{ evt: OpenCodeLifecycleEvent; consumed: () => void }> = [];
    let wakeReader: (() => void) | undefined;
    let streamClosed = false;
    let subscribedTypes: string[] | undefined;

    const pushEvent = async (evt: OpenCodeLifecycleEvent): Promise<void> => {
      const { promise, resolve } = Promise.withResolvers<void>();
      queue.push({ evt, consumed: resolve });
      const wake = wakeReader;
      wakeReader = undefined;
      wake?.();
      await promise;
      // Flush one microtask so the consumer finishes processing the yielded event.
      await Promise.resolve();
    };

    const ctx: OpenCodeV2PluginContext = {
      location: options?.directory
        ? { directory: options.directory, project: { id: "proj-1", directory: options.directory } }
        : undefined,
      session: {
        async hook(name, handler) {
          sessionHooks.set(name, handler);
          return {
            async dispose() {
              disposed.push(`session:${name}`);
              sessionHooks.delete(name);
            },
          };
        },
        async get({ sessionID }) {
          return options?.sessionRecords?.[sessionID];
        },
      },
      tool: {
        async hook(name, handler) {
          toolHooks.set(name, handler);
          return {
            async dispose() {
              disposed.push(`tool:${name}`);
              toolHooks.delete(name);
            },
          };
        },
      },
      event: {
        subscribe(opts) {
          subscribedTypes = opts?.types;
          const signal = opts?.signal;
          signal?.addEventListener(
            "abort",
            () => {
              streamClosed = true;
              const wake = wakeReader;
              wakeReader = undefined;
              wake?.();
            },
            { once: true },
          );
          return {
            async *[Symbol.asyncIterator]() {
              while (!streamClosed && !signal?.aborted) {
                const next = queue.shift();
                if (next) {
                  yield next.evt;
                  next.consumed();
                  continue;
                }
                const { promise, resolve } = Promise.withResolvers<void>();
                wakeReader = resolve;
                await promise;
              }
            },
          };
        },
      },
    };

    return {
      ctx,
      sessionHooks,
      toolHooks,
      disposed,
      pushEvent,
      getSubscribedTypes: () => subscribedTypes,
    };
  }

  const runV2Write = (
    toolHook: (input: OpenCodeV2ToolBeforeInput) => void | Promise<void>,
    sessionID: string,
  ) => toolHook({ tool: "shell", sessionID, input: { command: L27_CMD } });

  test("default export satisfies OpenCode V2 module schema ({ id, setup, server })", () => {
    expect(openCodeDefaultPlugin).toBe(OpenCodeV2Plugin);
    expect(openCodeDefaultPlugin.id).toBe(OPENCODE_PLUGIN_ID);
    expect(openCodeDefaultPlugin.id).toBe("hoa-dsv41f-enhance");
    expect(typeof openCodeDefaultPlugin.setup).toBe("function");
    expect(openCodeDefaultPlugin.setup).toBe(setupOpenCodeV2Plugin);
    expect(typeof openCodeDefaultPlugin.server).toBe("function");
    expect(openCodeDefaultPlugin.server).toBe(openCodePlugin);
  });

  test("V2 setup appends AI.SystemPart text entries, guards shell tool, and disposes cleanly", async () => {
    await withTempWorkspaceAsync(["pyproject.toml"], async (dir) => {
      const host = createFakeV2Host({ directory: dir });
      const dispose = await openCodeDefaultPlugin.setup(host.ctx);
      const contextHook = host.sessionHooks.get("context")!;
      const toolHook = host.toolHooks.get("execute.before")!;
      const subscribed = host.getSubscribedTypes()!;
      expect(subscribed).toEqual([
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
      ]);
      for (const nonV2Event of [
        "session.closed",
        "session.ended",
        "session.removed",
        "session.busy",
        "message.created",
        "message.updated",
        "message.part.updated",
      ]) {
        expect(subscribed).not.toContain(nonV2Event);
      }
      const otherSystem = [{ type: "text" as const, text: "Base prompt" }];
      await contextHook({ sessionID: "ses-other", model: OTHER_MODEL, system: otherSystem });
      expect(otherSystem).toHaveLength(1);
      await expect(runV2Write(toolHook, "ses-other")).resolves.toBeUndefined();

      const dsSystem = [{ type: "text" as const, text: "Base prompt" }];
      await contextHook({
        sessionID: "ses-ds",
        model: { id: "deepseek-v4.1-flash", providerID: "opendesign" },
        system: dsSystem,
      });
      expect(dsSystem).toHaveLength(2);
      expect(dsSystem[1]).toEqual({ type: "text", text: buildPromptAddon(dir) });
      await contextHook({
        sessionID: "ses-ds",
        model: { id: "deepseek-v4.1-flash", providerID: "opendesign" },
        system: dsSystem,
      });
      expect(dsSystem).toHaveLength(2);
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: `gh pr create --body "Fix \`bug\`"` } }),
      ).rejects.toThrow(/\[dsv41f-enhance:L34\]/);
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: "pytest" } }),
      ).resolves.toBeUndefined();
      await host.pushEvent({ type: "session.deleted", data: { sessionID: "ses-ds" } });
      await expect(runV2Write(toolHook, "ses-ds")).resolves.toBeUndefined();
      await dispose();
      expect(host.disposed).toEqual(["session:context", "tool:execute.before"]);
    });
  });

  test("V2 setup falls back to ctx.session.get on hot-reloaded sessions and degrades on non-server context", async () => {
    const noopDispose = await openCodeDefaultPlugin.setup({});
    await expect(noopDispose()).resolves.toBeUndefined();

    const host = createFakeV2Host({
      directory: PKG_ROOT,
      sessionRecords: { "ses-reloaded": { id: "ses-reloaded", model: DS_MODEL } },
    });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const toolHook = host.toolHooks.get("execute.before")!;
    await expect(runV2Write(toolHook, "ses-reloaded")).rejects.toThrow(L27_RE);
    await dispose();
  });

  test("V2 isolates activeRequestModel from mid-turn session.model.selected switches (DS -> non-DS and non-DS -> DS)", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const toolHook = host.toolHooks.get("execute.before")!;

    try {
      // Case 1: Active DSv4.1F turn -> mid-turn switch to non-DS -> in-flight tool call still guarded.
      await contextHook({
        sessionID: "ses-ds-mid",
        model: DS_MODEL,
        system: [{ type: "text" as const, text: "Base" }],
      });
      await host.pushEvent({
        type: "session.step.started",
        data: { sessionID: "ses-ds-mid", model: DS_MODEL },
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: { sessionID: "ses-ds-mid", model: OTHER_MODEL },
      });
      await expect(runV2Write(toolHook, "ses-ds-mid")).rejects.toThrow(L27_RE);

      // Once step/turn completes, activeRequestModel clears and newly selected non-DS takes effect.
      await host.pushEvent({ type: "session.step.ended", data: { sessionID: "ses-ds-mid" } });
      await host.pushEvent({ type: "session.execution.succeeded", data: { sessionID: "ses-ds-mid" } });
      await expect(runV2Write(toolHook, "ses-ds-mid")).resolves.toBeUndefined();

      const nextSystem = [{ type: "text" as const, text: "Base" }];
      await contextHook({ sessionID: "ses-ds-mid", model: OTHER_MODEL, system: nextSystem });
      expect(nextSystem).toHaveLength(1);
      await expect(runV2Write(toolHook, "ses-ds-mid")).resolves.toBeUndefined();

      // Case 2: Active non-DS turn -> mid-turn switch to DSv4.1F -> in-flight tool call NOT blocked.
      await contextHook({
        sessionID: "ses-nonds-mid",
        model: OTHER_MODEL,
        system: [{ type: "text" as const, text: "Base" }],
      });
      await host.pushEvent({
        type: "session.step.started",
        data: { sessionID: "ses-nonds-mid", model: OTHER_MODEL },
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: { sessionID: "ses-nonds-mid", model: DS_MODEL },
      });
      await expect(runV2Write(toolHook, "ses-nonds-mid")).resolves.toBeUndefined();

      // Once non-DS turn interrupts, activeRequestModel clears and DSv4.1F takes over.
      await host.pushEvent({ type: "session.execution.interrupted", data: { sessionID: "ses-nonds-mid" } });
      await expect(runV2Write(toolHook, "ses-nonds-mid")).rejects.toThrow(L27_RE);

      const nextDsSystem = [{ type: "text" as const, text: "Base" }];
      await contextHook({ sessionID: "ses-nonds-mid", model: DS_MODEL, system: nextDsSystem });
      expect(nextDsSystem).toHaveLength(2);
      await expect(runV2Write(toolHook, "ses-nonds-mid")).rejects.toThrow(L27_RE);
    } finally {
      await dispose();
    }
  });

  test("V2 clears activeRequestModel on session.step.failed and session.execution.failed", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const toolHook = host.toolHooks.get("execute.before")!;

    try {
      // session.step.failed clears activeRequestModel so selectedModel takes over.
      await contextHook({
        sessionID: "ses-step-fail",
        model: DS_MODEL,
        system: [{ type: "text" as const, text: "Base" }],
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: { sessionID: "ses-step-fail", model: OTHER_MODEL },
      });
      await expect(runV2Write(toolHook, "ses-step-fail")).rejects.toThrow(L27_RE);
      await host.pushEvent({ type: "session.step.failed", data: { sessionID: "ses-step-fail" } });
      await expect(runV2Write(toolHook, "ses-step-fail")).resolves.toBeUndefined();

      // session.execution.failed clears activeRequestModel so selectedModel takes over.
      await contextHook({
        sessionID: "ses-exec-fail",
        model: OTHER_MODEL,
        system: [{ type: "text" as const, text: "Base" }],
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: { sessionID: "ses-exec-fail", model: DS_MODEL },
      });
      await expect(runV2Write(toolHook, "ses-exec-fail")).resolves.toBeUndefined();
      await host.pushEvent({ type: "session.execution.failed", data: { sessionID: "ses-exec-fail" } });
      await expect(runV2Write(toolHook, "ses-exec-fail")).rejects.toThrow(L27_RE);
    } finally {
      await dispose();
    }
  });
});

describe("adapter contract: dsh (Cordis plugin)", () => {
  function setupDshHarness() {
    const handlers = new Map<string, (...args: any[]) => any>();
    const ctx = {
      on(event: string, fn: (...args: any[]) => any) {
        handlers.set(event, fn);
      },
    };
    dshPlugin.apply(ctx);
    return handlers;
  }

  test("exports canonical plugin name", () => {
    expect(dshPlugin.name).toBe("hoa-dsv41f-enhance");
  });

  test("non-DSv4.1F model passes through assembly and tools/pre-execute unchanged", async () => {
    const handlers = setupDshHarness();
    const assemble = handlers.get("system-prompt/assemble")!;
    const preExec = handlers.get("tools/pre-execute")!;

    const baseAssembly = {
      sections: [{ name: "core", text: "Hello" }],
      contexts: [],
      tools: [],
      variables: { provider: "example-provider", model: "example-model-b" },
    };
    const res = await assemble(baseAssembly, { scope: "agent-1" }, async () => baseAssembly);
    expect(res.sections).toHaveLength(1);

    const decision = await preExec(
      { name: "bash", arguments: { command: "echo x > foo.py" }, scope: "agent-1" },
      async () => ({ kind: "allow" }),
    );
    expect(decision).toEqual({ kind: "allow" });
  });

  test("DSv4.1F model appends prompt section and isolates concurrent/ownerless agents", async () => {
    const handlers = setupDshHarness();
    const assemble = handlers.get("system-prompt/assemble")!;
    const preExec = handlers.get("tools/pre-execute")!;
    const agentDs = { id: "agent-ds" };
    const agentOther = { id: "agent-other" };
    const agentUnknown = { id: "agent-untracked" };

    await withTempWorkspaceAsync(["Cargo.toml"], async (asyncDir) => {
      const dsAssembly = {
        sections: [{ name: "core", text: "Hello" }],
        contexts: [],
        tools: [],
        variables: { provider: "deepseek", model: "deepseek-v4.1-flash-eco", cwd: asyncDir },
      };
      const otherAssembly = {
        sections: [{ name: "core", text: "Hello" }],
        contexts: [],
        tools: [],
        variables: { provider: "example-provider", model: "example-model-a", cwd: asyncDir },
      };

      const res = await assemble(dsAssembly, { scope: agentDs }, async () => dsAssembly);
      expect(res.sections).toHaveLength(2);
      expect(res.sections[1].name).toBe("hoa:dsv41f-enhance");
      expect(res.sections[1].text).toBe(buildPromptAddon(asyncDir));
      expect(typeof res.sections[1].order).toBe("number");
      expect(Number.isFinite(res.sections[1].order)).toBe(true);

      // When existing sections specify numeric orders, appended section emits a finite order placed after them.
      const orderedAssembly = {
        sections: [
          { name: "harness:identity", order: -1000, text: "Identity" },
          { name: "deployment:persona", order: 0, text: "Persona" },
          { name: "tool:bash", order: 1000, text: "Bash" },
        ],
        contexts: [],
        tools: [],
        variables: { provider: "deepseek", model: "deepseek-v4.1-flash", cwd: asyncDir },
      };
      const orderedRes = await assemble(
        orderedAssembly,
        { scope: { id: "agent-ordered" } },
        async () => orderedAssembly,
      );
      expect(orderedRes.sections).toHaveLength(4);
      for (const sec of orderedRes.sections) {
        expect(typeof sec.order).toBe("number");
        expect(Number.isFinite(sec.order)).toBe(true);
      }
      expect(orderedRes.sections[3].name).toBe("hoa:dsv41f-enhance");
      expect(orderedRes.sections[3].order).toBeGreaterThan(1000);

      const otherRes = await assemble(
        otherAssembly,
        { scope: agentOther },
        async () => otherAssembly,
      );
      expect(otherRes.sections).toHaveLength(1);

      // Agent running DSv4.1F is guarded.
      const denied = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" }, agent: agentDs },
        async () => ({ kind: "allow" }),
      );
      expect(denied.kind).toBe("deny");
      expect(denied.reason).toContain("/tmp/");

      // Concurrent non-DSv4.1F agent is unaffected.
      const otherAllowed = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" }, agent: agentOther },
        async () => ({ kind: "allow" }),
      );
      expect(otherAllowed).toEqual({ kind: "allow" });

      // Untracked agent and ownerless call MUST fail-safe as non-DSv4.1F (zero leakage).
      const unknownAllowed = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" }, agent: agentUnknown },
        async () => ({ kind: "allow" }),
      );
      expect(unknownAllowed).toEqual({ kind: "allow" });

      const ownerlessAllowed = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" } },
        async () => ({ kind: "allow" }),
      );
      expect(ownerlessAllowed).toEqual({ kind: "allow" });

      // DSv4.1F agent's safe command still passes.
      const allowed = await preExec(
        { name: "bash", arguments: { command: "cargo test" }, agent: agentDs },
        async () => ({ kind: "allow" }),
      );
      expect(allowed).toEqual({ kind: "allow" });
    });
  });
});
