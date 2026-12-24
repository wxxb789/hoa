import { afterEach, beforeEach, describe, expect, spyOn, test } from "bun:test";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { buildPromptAddon, getUserTurnSuffix } from "../core/index.mjs";
import piFamilyExtension, {
  type PiBeforeAgentStartEvent,
  type PiContextEvent,
  type PiExtensionAPI,
  type PiHookContext,
  type PiToolCallEvent,
  type PiToolResultEvent,
} from "../adapters/pi-family.ts";
import * as openCodeModule from "../adapters/opencode.ts";
import openCodeDefaultPlugin, {
  OpenCodeV2Plugin,
  PLUGIN_ID as OPENCODE_PLUGIN_ID,
  setupOpenCodeV2Plugin,
  type OpenCodeLifecycleEvent,
  type OpenCodeV2ContextHookInput,
  type OpenCodeV2PluginContext,
  type OpenCodeV2ToolAfterInput,
  type OpenCodeV2ToolBeforeInput,
} from "../adapters/opencode.ts";
import * as dshPlugin from "../adapters/dsh.mjs";
import {
  PKG_ROOT,
  withEnv,
  withEnvAsync,
  withRealGitWorktreeFixture,
  withRealGitWorktreeFixtureAsync,
  withTempWorkspace,
  withTempWorkspaceAsync,
} from "./helpers.ts";

const DS_MODEL = { id: "deepseek-v4.1-flash", providerID: "deepseek" };
const DS_HIGH_MODEL = { id: "deepseek-v4.1-flash-1214:high", providerID: "opendesign" };
const OTHER_MODEL = { id: "example-model-b", providerID: "example-provider" };
const L27_CMD = "echo hi > out.py";
const L27_RE = /\[dsv41f-enhance:L27\]/;
const TRUNCATED_RULES = '{\n  "private": private-fragment';

const ISOLATED_ENV_KEYS = [
  "HOA_DSV41F_STEER",
  "HOA_DSV41F_SYSTEM_PROMPT",
  "HOA_DSV41F_DEBUG",
  "HOA_DSV41F_ENHANCE_DISABLE",
  "HOA_DSV41F_ENHANCE_EXTRA_MODELS",
  "HOA_DSV41F_ENHANCE_SPEC_DIR",
] as const;

const savedEnv: Record<string, string | undefined> = {};

beforeEach(() => {
  for (const key of ISOLATED_ENV_KEYS) {
    savedEnv[key] = process.env[key];
    delete process.env[key];
  }
});

afterEach(() => {
  for (const key of ISOLATED_ENV_KEYS) {
    const prev = savedEnv[key];
    if (prev === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = prev;
    }
  }
});

async function withInvalidRules(run: () => void | Promise<void>, text = TRUNCATED_RULES) {
  await withTempWorkspaceAsync([], async (dir) => {
    const rulesPath = join(dir, "rules.json");
    writeFileSync(rulesPath, text);
    const warn = spyOn(console, "warn").mockImplementation(() => {});
    try {
      await withEnvAsync({ HOA_DSV41F_ENHANCE_SPEC_DIR: dir }, async () => run());
      expect(warn).toHaveBeenCalledTimes(1);
      const warning = warn.mock.calls[0]!.join(" ");
      expect(warning).toContain(rulesPath);
      expect(warning).not.toContain('"private"');
      expect(warning).not.toContain("private-fragment");
    } finally {
      warn.mockRestore();
    }
  });
}

describe("adapter contract: pi-family (omp / pi / omo)", () => {
  function setupPiHarness() {
    let onStart: ((e: PiBeforeAgentStartEvent, c?: PiHookContext) => any) | undefined;
    let onContext: ((e: PiContextEvent, c?: PiHookContext) => any) | undefined;
    let onTool: ((e: PiToolCallEvent, c?: PiHookContext) => any) | undefined;
    let onResult: ((e: PiToolResultEvent, c?: PiHookContext) => any) | undefined;
    let onShutdown: ((e?: Record<string, unknown>, c?: PiHookContext) => any) | undefined;
    const api: PiExtensionAPI = {
      on(event: string, handler: any) {
        if (event === "before_agent_start") onStart = handler;
        if (event === "context") onContext = handler;
        if (event === "tool_call") onTool = handler;
        if (event === "tool_result") onResult = handler;
        if (event === "session_shutdown") onShutdown = handler;
      },
    };
    piFamilyExtension(api);
    return {
      onStart: onStart!,
      onContext: onContext!,
      onTool: onTool!,
      onResult: onResult!,
      onShutdown: onShutdown!,
    };
  }

  test.each([OTHER_MODEL, DS_MODEL])("malformed rules fail open for $id", async (model) => {
    await withInvalidRules(() => {
      const { onStart, onContext, onTool, onResult, onShutdown } = setupPiHarness();
      expect(onTool?.({ toolName: "bash", input: { command: L27_CMD } }, { model })).toBeUndefined();
      expect([onStart, onContext, onTool, onResult, onShutdown]).toEqual(Array(5).fill(undefined));
    });
  });

  test("valid JSON missing the rules schema leaves the plugin inactive", async () => {
    await withInvalidRules(() => {
      expect(setupPiHarness().onTool).toBeUndefined();
    }, "{}");
  });

  test("invalid model aliases do not crash unrelated models or register hooks", async () => {
    const rules = JSON.parse(readFileSync(join(PKG_ROOT, "spec", "rules.json"), "utf8"));
    rules.model.profiles[DS_MODEL.id].exactAliases.push(7);
    await withInvalidRules(() => {
      const { onTool } = setupPiHarness();
      expect(onTool?.({ toolName: "bash", input: { command: L27_CMD } }, { model: OTHER_MODEL })).toBeUndefined();
      expect(onTool).toBeUndefined();
    }, JSON.stringify(rules));
  });

  test("registered guard ignores a later broken spec override and honors the kill switch", async () => {
    const { onTool } = setupPiHarness();
    const call = { toolName: "bash", input: { command: L27_CMD } };
    await withTempWorkspaceAsync([], async (dir) => {
      writeFileSync(join(dir, "rules.json"), TRUNCATED_RULES);
      withEnv({ HOA_DSV41F_ENHANCE_SPEC_DIR: dir }, () => {
        expect(onTool(call, { model: OTHER_MODEL })).toBeUndefined();
        expect(onTool(call, { model: DS_MODEL })?.block).toBe(true);
        withEnv({ HOA_DSV41F_ENHANCE_DISABLE: "1" }, () => {
          expect(onTool(call, { model: DS_MODEL })).toBeUndefined();
        });
        expect(onTool(call, { model: DS_MODEL })?.block).toBe(true);
      });
    });
  });

  test("non-DSv4.1F models receive 0 prompt modification, 0 message mutation, and 0 blocks", () => {
    const { onStart, onContext, onTool } = setupPiHarness();
    const ctx: PiHookContext = {
      model: { id: "example-model-a:high", provider: "example-provider" },
      cwd: PKG_ROOT,
    };
    const msgs = [{ role: "user", content: "Hello" }];
    withEnv({ HOA_DSV41F_SYSTEM_PROMPT: "on" }, () => {
      expect(onStart({ systemPrompt: "Base prompt" }, ctx)).toBeUndefined();
      expect(onStart({ systemPrompt: ["Section A", "Section B"] }, ctx)).toBeUndefined();
      expect(onContext({ messages: msgs }, ctx)).toBeUndefined();
      expect(msgs).toEqual([{ role: "user", content: "Hello" }]);
      expect(
        onTool({ toolName: "bash", input: { command: L27_CMD } }, ctx),
      ).toBeUndefined();
    });
  });

  test("DSv4.1F models default to ephemeral context suffix (0 systemPrompt mutation) and honor kill-switch", () => {
    const { onStart, onContext, onTool } = setupPiHarness();
    withTempWorkspace(["go.mod"], (dir) => {
      const ctxObj: PiHookContext = {
        model: { id: "deepseek-v4.1-flash-1214:high", provider: "opendesign" },
        cwd: dir,
        sessionId: "pi-s1",
      };
      // Default: systemPrompt is untouched.
      expect(onStart({ systemPrompt: "Base prompt" }, ctxObj)).toBeUndefined();

      // The prior request prefix survives the next real turn plus host-authored messages.
      const transcript = [
        { role: "user", content: "Check build" },
        { role: "assistant", content: "Running..." },
        { role: "toolResult", content: "build output\n".repeat(2000) },
      ];
      const nextTranscript = [
        ...transcript,
        { role: "user", content: "Agent follow-up", attribution: "agent" },
        { role: "user", content: "Host context", synthetic: true },
        { role: "user", content: [{ type: "text", text: "Fix the test" }] },
      ];
      const previousRequest = onContext({ messages: transcript }, ctxObj);
      const ctxRes = onContext({ messages: nextTranscript }, ctxObj);
      expect(ctxRes).toBeDefined();
      expect(Buffer.from(JSON.stringify(ctxRes.messages.slice(0, transcript.length)))).toEqual(
        Buffer.from(JSON.stringify(previousRequest.messages)),
      );
      expect(ctxRes.messages.slice(3, 5)).toEqual(nextTranscript.slice(3, 5));
      expect(ctxRes.messages[5]).toEqual({
        role: "user",
        content: [{ type: "text", text: `Fix the test\n\n${getUserTurnSuffix()}` }],
      });
      // Persisted transcript must remain untouched.
      expect(nextTranscript[5]).toEqual({
        role: "user",
        content: [{ type: "text", text: "Fix the test" }],
      });
      // Idempotent on second pass.
      expect(onContext({ messages: ctxRes.messages }, ctxObj)).toBeUndefined();

      // HOA_DSV41F_STEER=off disables user-turn suffix injection immediately.
      withEnv({ HOA_DSV41F_STEER: "off" }, () => {
        expect(onContext({ messages: nextTranscript }, ctxObj)).toBeUndefined();
      });

      const blockRes = onTool(
        { toolName: "bash", input: { command: "pytest 2>&1 | tail -n 20" } },
        { model: "opencode-go/deepseek-v4.1-flash#high" },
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

  test("DSv4.1F models opt into legacy string and string[] systemPrompt when HOA_DSV41F_SYSTEM_PROMPT=on", () => {
    const { onStart } = setupPiHarness();
    withTempWorkspace(["go.mod"], (dir) => {
      const ctxObj: PiHookContext = {
        model: { id: "deepseek-v4.1-flash-fast:high", provider: "deepseek" },
        cwd: dir,
      };
      withEnv({ HOA_DSV41F_SYSTEM_PROMPT: "on" }, () => {
        const startRes = onStart({ systemPrompt: "Base prompt" }, ctxObj);
        expect(typeof startRes?.systemPrompt).toBe("string");
        expect(startRes?.systemPrompt).toBe(`Base prompt\n\n${buildPromptAddon(dir)}`);

        // Idempotent when addon is already present in string prompt.
        expect(onStart({ systemPrompt: startRes?.systemPrompt }, ctxObj)).toBeUndefined();
      });
    });

    withTempWorkspace(["pyproject.toml"], (dir) => {
      const originalSections = ["Host section 1", "Host section 2"];
      const ctxObj: PiHookContext = {
        model: { id: "deepseek-v4.1-flash", provider: "deepseek" },
        cwd: dir,
        sessionId: "omp-s1",
      };
      withEnv({ HOA_DSV41F_SYSTEM_PROMPT: "on" }, () => {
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

  test("DSv4.1F enforces WT1 real worktree guard, LP1 with OMP sessionManager isolation/selector-read reset, and bidirectional model switch", () => {
    const { onStart, onContext, onTool, onResult, onShutdown } = setupPiHarness();
    withRealGitWorktreeFixture(({ mainDir, worktreeDir, submoduleDir }) => {
      const ctxA: PiHookContext = {
        model: { id: "deepseek-v4.1-flash:high", provider: "opendesign" },
        cwd: worktreeDir,
        sessionManager: { getSessionId: () => "omp-ses-a" },
      };
      const ctxB: PiHookContext = {
        model: { id: "deepseek-v4.1-flash:high", provider: "opendesign" },
        cwd: worktreeDir,
        sessionManager: { getSessionId: () => "omp-ses-b" },
      };
      const wtBlocked = onTool({ toolName: "edit", input: { path: "a.ts" } }, ctxA);
      expect(wtBlocked?.block).toBe(true);
      expect(wtBlocked?.reason).toContain("Linked git worktree");

      // Main repo & submodule allow relative paths.
      expect(onTool({ toolName: "edit", input: { path: "a.ts" } }, { ...ctxA, cwd: mainDir })).toBeUndefined();
      expect(onTool({ toolName: "edit", input: { path: "a.ts" } }, { ...ctxA, cwd: submoduleDir })).toBeUndefined();

      // 3 consecutive failed absolute-path edits trigger LP1 on session A, not session B.
      const absPath = `${worktreeDir}/b.ts`;
      for (let i = 0; i < 3; i += 1) {
        expect(onTool({ toolName: "edit", input: { path: absPath } }, ctxA)).toBeUndefined();
        onResult({ toolName: "edit", input: { path: absPath }, isError: true }, ctxA);
      }
      const loopBlocked = onTool({ toolName: "edit", input: { path: absPath } }, ctxA);
      expect(loopBlocked?.block).toBe(true);
      expect(loopBlocked?.reason).toContain("3 consecutive");
      // Session B isolated via sessionManager.getSessionId().
      expect(onTool({ toolName: "edit", input: { path: absPath } }, ctxB)).toBeUndefined();

      // OMP read with `:50-100:raw` selector resets LP1 streak on session A.
      expect(onTool({ toolName: "read", input: { path: `${absPath}:50-100:raw` } }, ctxA)).toBeUndefined();
      expect(onTool({ toolName: "edit", input: { path: absPath } }, ctxA)).toBeUndefined();

      // Bidirectional model switching: Flash -> SOTA disables steering & guards, SOTA -> Flash re-enables.
      onStart({ systemPrompt: "Base" }, ctxA);
      const sotaCtx: PiHookContext = {
        model: { id: "example-model-b:high", provider: "example-provider" },
        cwd: worktreeDir,
        sessionManager: { getSessionId: () => "omp-ses-a" },
      };
      onStart({ systemPrompt: "Base" }, sotaCtx);
      expect(onContext({ messages: [{ role: "user", content: "Hi" }] }, sotaCtx)).toBeUndefined();
      expect(onTool({ toolName: "bash", input: { command: L27_CMD } }, sotaCtx)).toBeUndefined();

      onStart({ systemPrompt: "Base" }, ctxA);
      const reSteered = onContext({ messages: [{ role: "user", content: "Hi" }] }, ctxA);
      expect(reSteered?.messages[0].content).toBe(`Hi\n\n${getUserTurnSuffix()}`);

      // session_shutdown clears tracked session state.
      onShutdown({}, ctxA);
      expect(
        onTool(
          { toolName: "bash", input: { command: L27_CMD } },
          { sessionManager: { getSessionId: () => "omp-ses-a" } },
        ),
      ).toBeUndefined();
    });
  });
});

describe("adapter contract: opencode (V2 native plugin)", () => {
  function createFakeV2Host(options?: {
    directory?: string;
    sessionRecords?: Record<
      string,
      {
        id: string;
        model?: { id: string; providerID: string };
        directory?: string;
        worktree?: string;
        location?: { directory?: string; worktree?: string };
      }
    >;
  }) {
    const sessionHooks = new Map<string, (input: OpenCodeV2ContextHookInput) => void | Promise<void>>();
    const toolHooks = new Map<
      string,
      (input: OpenCodeV2ToolBeforeInput & OpenCodeV2ToolAfterInput) => void | Promise<void>
    >();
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
    sessionID?: string,
  ) =>
    toolHook(
      sessionID === undefined
        ? { tool: "shell", input: { command: L27_CMD } }
        : { tool: "shell", sessionID, input: { command: L27_CMD } },
    );

  test.each([OTHER_MODEL, DS_MODEL])("malformed rules fail open for $id", async (model) => {
    await withInvalidRules(async () => {
      const sessionID = "malformed-rules-session";
      const host = createFakeV2Host({ sessionRecords: { [sessionID]: { id: sessionID, model } } });
      const dispose = await setupOpenCodeV2Plugin(host.ctx);
      try {
        const before = host.toolHooks.get("execute.before");
        if (before) await runV2Write(before, sessionID);
        expect(host.toolHooks.size).toBe(0);
        expect(host.sessionHooks.size).toBe(0);
        expect(host.getSubscribedTypes()).toBeUndefined();
      } finally {
        await dispose();
      }
    });
  });

  const registerV2Ds = (
    contextHook: (input: OpenCodeV2ContextHookInput) => void | Promise<void>,
    sessionID: string,
  ) => contextHook({ sessionID, model: DS_MODEL, messages: [] });

  async function churnV2IdleSessions(
    contextHook: (input: OpenCodeV2ContextHookInput) => void | Promise<void>,
    pushEvent: (evt: OpenCodeLifecycleEvent) => Promise<void>,
    prefix: string,
    count: number,
    idleEventType: "session.idle" | "session.execution.succeeded" = "session.idle",
  ) {
    for (let i = 0; i < count; i += 1) {
      const sid = `${prefix}-${i}`;
      await registerV2Ds(contextHook, sid);
      await pushEvent({ type: idleEventType, data: { sessionID: sid } });
    }
  }

  test("default export satisfies pure OpenCode V2 module schema ({ id, setup }) with zero V1 exports", () => {
    expect(openCodeDefaultPlugin).toBe(OpenCodeV2Plugin);
    expect(openCodeDefaultPlugin.id).toBe(OPENCODE_PLUGIN_ID);
    expect(openCodeDefaultPlugin.id).toBe("hoa-dsv41f-enhance");
    expect(typeof openCodeDefaultPlugin.setup).toBe("function");
    expect(openCodeDefaultPlugin.setup).toBe(setupOpenCodeV2Plugin);
    expect("server" in openCodeDefaultPlugin).toBe(false);
    expect(Object.keys(openCodeDefaultPlugin).sort()).toEqual(["id", "setup"]);
    expect(Object.keys(openCodeModule).sort()).toEqual([
      "OpenCodeV2Plugin",
      "PLUGIN_ID",
      "default",
      "setupOpenCodeV2Plugin",
    ]);
  });

  test("V2 setup injects ephemeral user suffix by default, gates AI.SystemPart behind opt-in, guards shell tool, and disposes cleanly", async () => {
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
      const otherMessages = [{ role: "user", content: "Hello" }];
      await contextHook({
        sessionID: "ses-other",
        model: OTHER_MODEL,
        system: otherSystem,
        messages: otherMessages,
      });
      expect(otherSystem).toHaveLength(1);
      expect(otherMessages).toEqual([{ role: "user", content: "Hello" }]);
      await expect(runV2Write(toolHook, "ses-other")).resolves.toBeUndefined();

      const dsSystem = [{ type: "text" as const, text: "Base prompt" }];
      const origUserMsg = { role: "user", content: [{ type: "text", text: "Fix bug" }] };
      const dsMessages = [origUserMsg];
      await contextHook({
        sessionID: "ses-ds",
        model: { id: "deepseek-v4.1-flash-1214:high", providerID: "opendesign" },
        system: dsSystem,
        messages: dsMessages,
      });
      // Default: system untouched, ephemeral suffix injected onto cloned user message.
      expect(dsSystem).toHaveLength(1);
      expect(dsMessages).toHaveLength(1);
      expect(dsMessages[0]).toEqual({
        role: "user",
        content: [{ type: "text", text: `Fix bug\n\n${getUserTurnSuffix()}` }],
      });
      expect(origUserMsg.content[0].text).toBe("Fix bug");

      // Idempotent second call.
      await contextHook({
        sessionID: "ses-ds",
        model: { id: "deepseek-v4.1-flash-1214:high", providerID: "opendesign" },
        system: dsSystem,
        messages: dsMessages,
      });
      expect(dsMessages[0]).toEqual({
        role: "user",
        content: [{ type: "text", text: `Fix bug\n\n${getUserTurnSuffix()}` }],
      });

      // HOA_DSV41F_STEER=off disables ephemeral suffix injection through V2 context hook.
      await withEnvAsync({ HOA_DSV41F_STEER: "off" }, async () => {
        const offMessages = [{ role: "user", content: [{ type: "text", text: "No steer" }] }];
        await contextHook({
          sessionID: "ses-ds",
          model: { id: "deepseek-v4.1-flash-1214:high", providerID: "opendesign" },
          system: dsSystem,
          messages: offMessages,
        });
        expect(offMessages[0]).toEqual({
          role: "user",
          content: [{ type: "text", text: "No steer" }],
        });
      });

      // Opt-in system prompt via HOA_DSV41F_SYSTEM_PROMPT=on.
      await withEnvAsync({ HOA_DSV41F_SYSTEM_PROMPT: "on" }, async () => {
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
      });
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: `gh pr create --body "Fix \`bug\`"` } }),
      ).rejects.toThrow(/\[dsv41f-enhance:L34\]/);
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: "pytest" } }),
      ).resolves.toBeUndefined();
      // Untracked or missing sessionID must fail-safe without borrowing ses-ds's DeepSeek model.
      await expect(runV2Write(toolHook, "ses-unknown")).resolves.toBeUndefined();
      await expect(runV2Write(toolHook)).resolves.toBeUndefined();
      await host.pushEvent({ type: "session.deleted", data: { sessionID: "ses-ds" } });
      await expect(runV2Write(toolHook, "ses-ds")).resolves.toBeUndefined();
      await dispose();
      expect(host.disposed).toEqual([
        "session:context",
        "tool:execute.before",
        "tool:execute.after",
      ]);
    });
  });

  test("V2 wires tool.hook(execute.after) for LP1, enforces WT1 with session cwd, and clears LP1 on session.deleted", async () => {
    await withRealGitWorktreeFixtureAsync(async ({ mainDir, worktreeDir }) => {
      // Host base directory is mainDir (not a linked worktree), while ses-lp1 lives in worktreeDir
      // (proving V2 resolves per-session cwd via ctx.session.get even when model is already tracked!).
      const host = createFakeV2Host({
        directory: mainDir,
        sessionRecords: {
          "ses-lp1": {
            id: "ses-lp1",
            model: DS_HIGH_MODEL,
            location: { directory: worktreeDir },
          },
        },
      });
      const dispose = await openCodeDefaultPlugin.setup(host.ctx);
      const contextHook = host.sessionHooks.get("context")!;
      const beforeHook = host.toolHooks.get("execute.before")!;
      const afterHook = host.toolHooks.get("execute.after")!;
      expect(afterHook).toBeDefined();

      try {
        // Model is already tracked via contextHook (no tracker miss), yet ses-lp1 cwd is resolved
        // from ctx.session.get (worktreeDir), NOT plugin host base directory (mainDir).
        await contextHook({ sessionID: "ses-lp1", model: DS_HIGH_MODEL, messages: [] });
        // WT1 blocks relative path in linked worktree.
        await expect(
          beforeHook({ tool: "edit", sessionID: "ses-lp1", id: "w1", input: { path: "rel.ts" } }),
        ).rejects.toThrow(/\[dsv41f-enhance:WT1\]/);

        // 3 consecutive structured-error edits via execute.after trip LP1.
        const absFile = `${worktreeDir}/target.ts`;
        for (let i = 0; i < 3; i += 1) {
          await beforeHook({ tool: "edit", sessionID: "ses-lp1", id: `e-${i}`, input: { path: absFile } });
          await afterHook({
            tool: "edit",
            sessionID: "ses-lp1",
            id: `e-${i}`,
            status: "error",
            error: "oldString not found",
          });
        }
        await expect(
          beforeHook({ tool: "edit", sessionID: "ses-lp1", id: "e-3", input: { path: absFile } }),
        ).rejects.toThrow(/\[dsv41f-enhance:LP1\]/);

        // session.deleted clears LP1 state so a recreated session ID starts clean.
        await host.pushEvent({ type: "session.deleted", data: { sessionID: "ses-lp1" } });
        await contextHook({ sessionID: "ses-lp1", model: DS_HIGH_MODEL, messages: [] });
        await expect(
          beforeHook({ tool: "edit", sessionID: "ses-lp1", id: "e-4", input: { path: absFile } }),
        ).resolves.toBeUndefined();

        // Cross-session composite `(sessionID, id)` isolation:
        // Session A fails 3 times with identical `call_1` -> Session B using `call_1` is NOT blocked.
        await contextHook({ sessionID: "ses-a", model: DS_HIGH_MODEL, messages: [] });
        await contextHook({ sessionID: "ses-b", model: DS_HIGH_MODEL, messages: [] });
        const sharedTarget = `${worktreeDir}/cross-session.ts`;
        await beforeHook({
          tool: "edit",
          sessionID: "ses-b",
          id: "call_1",
          input: { path: sharedTarget },
        });
        for (let i = 0; i < 3; i += 1) {
          await beforeHook({
            tool: "edit",
            sessionID: "ses-a",
            id: "call_1",
            input: { path: sharedTarget },
          });
          await afterHook({
            tool: "edit",
            sessionID: "ses-a",
            id: "call_1",
            status: "error",
            error: "mismatch",
          });
        }
        await expect(
          beforeHook({
            tool: "edit",
            sessionID: "ses-a",
            id: "call_1",
            input: { path: sharedTarget },
          }),
        ).rejects.toThrow(/\[dsv41f-enhance:LP1\]/);
        // Session B's in-flight `call_1` completes cleanly and its next edit is NOT blocked.
        await afterHook({ tool: "edit", sessionID: "ses-b", id: "call_1", status: "completed" });
        await expect(
          beforeHook({
            tool: "edit",
            sessionID: "ses-b",
            id: "call_1",
            input: { path: sharedTarget },
          }),
        ).resolves.toBeUndefined();
      } finally {
        await dispose();
      }
    });
  });

  test("V2 execute.after gates on allowlisted model, ignores free-form 'error:' result text, detects native structured errors, and bounds inFlightCalls", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const beforeHook = host.toolHooks.get("execute.before")!;
    const afterHook = host.toolHooks.get("execute.after")!;

    try {
      // 1. Non-allowlisted session: execute.after must NOT accumulate LP1 strikes.
      await contextHook({ sessionID: "ses-sota", model: OTHER_MODEL, messages: [] });
      for (let i = 0; i < 4; i += 1) {
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `sota-${i}`,
          input: { filePath: "/abs/x.ts" },
          status: "error",
          error: "edit failed",
        });
      }
      // Switching that session to Flash starts clean (0 strikes leaked from SOTA turns).
      await registerV2Ds(contextHook, "ses-sota");
      await expect(
        beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: "f-0",
          input: { filePath: "/abs/x.ts" },
        }),
      ).resolves.toBeUndefined();

      // 2. Completed edit whose diff/LSP result text contains "error:" / "Error:" MUST NOT
      // false-positive as an error — and must reset prior LP1 strikes.
      for (let i = 0; i < 2; i += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `pre-err-${i}`,
          input: { filePath: "/abs/diff.ts" },
        });
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `pre-err-${i}`,
          status: "error",
          error: "mismatch",
        });
      }
      for (let i = 0; i < 4; i += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `ok-${i}`,
          input: { filePath: "/abs/diff.ts" },
        });
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `ok-${i}`,
          status: "completed",
          result: {
            title: "edit",
            output: "+ console.log('Error: expected validation message')\nLSP diagnostics: 0 error: ok",
            metadata: {},
          },
        });
      }
      // Record 1 post-success failure: if the prior completed edit reset LP1 strikes, total is 1 (< 3)
      // and the next edit is allowed; without a reset, total would hit 3 and throw LP1.
      await beforeHook({
        tool: "edit",
        sessionID: "ses-sota",
        id: "post-ok-err-0",
        input: { filePath: "/abs/diff.ts" },
      });
      await afterHook({
        tool: "edit",
        sessionID: "ses-sota",
        id: "post-ok-err-0",
        status: "error",
        error: "post-reset failure",
      });
      await expect(
        beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: "ok-4",
          input: { filePath: "/abs/diff.ts" },
        }),
      ).resolves.toBeUndefined();

      // 3. Native V2 structured error shapes (`status: "error"`, `result.metadata.error`,
      // and `error` field) trip LP1 after 3 consecutive strikes.
      const structuredErrorPayloads: Array<Partial<OpenCodeV2ToolAfterInput>> = [
        { status: "error" },
        { status: "completed", result: { metadata: { error: "patch rejected" } } },
        { status: "error", error: "oldString not found" },
      ];
      for (let i = 0; i < 3; i += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `err-${i}`,
          input: { filePath: "/abs/y.ts" },
        });
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `err-${i}`,
          ...structuredErrorPayloads[i],
        });
      }
      await expect(
        beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: "err-3",
          input: { filePath: "/abs/y.ts" },
        }),
      ).rejects.toThrow(/\[dsv41f-enhance:LP1\]/);

      // 4. Bounded inFlightCalls cap (> MAX_IN_FLIGHT_CALLS = 512): oldest calls are evicted,
      // and stale/evicted execute.after without sessionID or input fails safe cleanly.
      const retainedTarget = "/abs/cap-599.ts";
      // Pre-seed 2 strikes on /abs/cap-0.ts before filling inFlightCalls so that an un-evicted
      // error outcome for leak-0 (without input) pushes /abs/cap-0.ts to strike 3 and trips LP1.
      for (let k = 0; k < 2; k += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `seed-cap0-${k}`,
          input: { filePath: "/abs/cap-0.ts" },
        });
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `seed-cap0-${k}`,
          status: "error",
        });
      }
      for (let i = 0; i < 600; i += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `leak-${i}`,
          input: { filePath: `/abs/cap-${i}.ts` },
        });
      }
      // leak-0 was evicted (>512 calls ago): an error afterHook without input cannot recover its path,
      // so /abs/cap-0.ts stays at 2 strikes (allowed). Without eviction, this would add strike 3 -> LP1.
      await afterHook({ tool: "edit", sessionID: "ses-sota", id: "leak-0", status: "error" });
      await expect(
        beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: "leak-0-next",
          input: { filePath: "/abs/cap-0.ts" },
        }),
      ).resolves.toBeUndefined();

      // By contrast, recent call leak-599 is still retained in inFlightCalls: afterHook without
      // input recovers /abs/cap-599.ts (strike 1), and 2 more failed edits on that path trip LP1.
      await afterHook({ tool: "edit", sessionID: "ses-sota", id: "leak-599", status: "error" });
      for (let k = 0; k < 2; k += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `ret-${k}`,
          input: { filePath: retainedTarget },
        });
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `ret-${k}`,
          status: "error",
        });
      }
      await expect(
        beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: "ret-2",
          input: { filePath: retainedTarget },
        }),
      ).rejects.toThrow(/\[dsv41f-enhance:LP1\]/);

      // Pre-seed 2 strikes on /abs/cap-598.ts while leak-598 is still retained (<512 calls ago),
      // then fire session.idle: idle must clear ses-sota::leak-598 from inFlightCalls so a
      // subsequent error afterHook with real sessionID (and no input) cannot add strike 3 -> LP1.
      // Select DS_MODEL on ses-sota via session.model.selected so ses-sota remains allowlisted
      // after session.idle clears activeRequestModel.
      await host.pushEvent({
        type: "session.model.selected",
        data: { sessionID: "ses-sota", model: DS_MODEL },
      });
      for (let k = 0; k < 2; k += 1) {
        await beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `seed-cap598-${k}`,
          input: { filePath: "/abs/cap-598.ts" },
        });
        await afterHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: `seed-cap598-${k}`,
          status: "error",
        });
      }
      await host.pushEvent({ type: "session.idle", data: { sessionID: "ses-sota" } });
      await afterHook({ tool: "edit", sessionID: "ses-sota", id: "leak-598", status: "error" });
      await expect(
        beforeHook({
          tool: "edit",
          sessionID: "ses-sota",
          id: "leak-598-next",
          input: { filePath: "/abs/cap-598.ts" },
        }),
      ).resolves.toBeUndefined();
      // Stale execute.after without sessionID still fails safe without throwing.
      await expect(
        afterHook({ tool: "shell", id: "leak-598", status: "completed", result: { output: "ok" } }),
      ).resolves.toBeUndefined();
    } finally {
      await dispose();
    }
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
      const nextDsMsgs = [{ role: "user", content: "Continue" }];
      await contextHook({
        sessionID: "ses-nonds-mid",
        model: DS_MODEL,
        system: nextDsSystem,
        messages: nextDsMsgs,
      });
      expect(nextDsSystem).toHaveLength(1);
      expect(nextDsMsgs[0]).toEqual({ role: "user", content: `Continue\n\n${getUserTurnSuffix()}` });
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

  test("never evicts active or in-flight sessions when >256 other sessions pass through, and prunes idle ones", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const beforeHook = host.toolHooks.get("execute.before")!;
    const afterHook = host.toolHooks.get("execute.after")!;

    try {
      // Register an active long-lived DSv4.1F session and start an in-flight tool call on it.
      await registerV2Ds(contextHook, "s-active");
      await beforeHook({ tool: "shell", sessionID: "s-active", id: "c-active", input: { command: "pytest" } });

      // Churn 300 other sessions (transitioning to idle via session.execution.succeeded) to exceed MAX_IDLE_SESSIONS (256).
      await churnV2IdleSessions(contextHook, host.pushEvent, "s-churn", 300, "session.execution.succeeded");

      // Active/in-flight session MUST still be tracked and guarded.
      await expect(runV2Write(beforeHook, "s-active")).rejects.toThrow(L27_RE);

      // Oldest idle churned session was pruned once idle count exceeded 256.
      await expect(runV2Write(beforeHook, "s-churn-0")).resolves.toBeUndefined();

      // Finish the in-flight call and delete the active session via session.deleted -> cleaned up.
      await afterHook({ tool: "shell", sessionID: "s-active", id: "c-active", status: "completed" });
      await host.pushEvent({ type: "session.deleted", data: { sessionID: "s-active" } });
      await expect(runV2Write(beforeHook, "s-active")).resolves.toBeUndefined();
    } finally {
      await dispose();
    }
  });

  test("marks a session idle on session.idle or session.status:idle even if execute.after never fires", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const beforeHook = host.toolHooks.get("execute.before")!;

    try {
      await registerV2Ds(contextHook, "s-failed-tool-a");
      // Start a tool call that aborts/throws before execute.after runs.
      await beforeHook({ tool: "shell", sessionID: "s-failed-tool-a", id: "c-a", input: { command: "pytest" } });
      await host.pushEvent({ type: "session.idle", data: { sessionID: "s-failed-tool-a" } });

      await registerV2Ds(contextHook, "s-failed-tool-b");
      await beforeHook({ tool: "shell", sessionID: "s-failed-tool-b", id: "c-b", input: { command: "pytest" } });
      await host.pushEvent({
        type: "session.status",
        data: { sessionID: "s-failed-tool-b", status: { type: "idle" } },
      });

      // Churn >256 idle sessions to trigger eviction.
      await churnV2IdleSessions(contextHook, host.pushEvent, "s-idle-a", 270);

      // Both failed-tool sessions transitioned to idle and must be evicted (no permanent leak).
      await expect(runV2Write(beforeHook, "s-failed-tool-a")).resolves.toBeUndefined();
      await expect(runV2Write(beforeHook, "s-failed-tool-b")).resolves.toBeUndefined();
    } finally {
      await dispose();
    }
  });

  test("does not promote an idle session back to active on non-activity subscribed events (session.model.selected)", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const beforeHook = host.toolHooks.get("execute.before")!;

    try {
      await registerV2Ds(contextHook, "s-idle-model-switch");
      await host.pushEvent({ type: "session.idle", data: { sessionID: "s-idle-model-switch" } });
      // Changing the selected model on an idle session must preserve idle state so it remains evictable.
      await host.pushEvent({
        type: "session.model.selected",
        data: { sessionID: "s-idle-model-switch", model: DS_HIGH_MODEL },
      });

      await churnV2IdleSessions(contextHook, host.pushEvent, "s-idle-upd", 260);
      await expect(runV2Write(beforeHook, "s-idle-model-switch")).resolves.toBeUndefined();
    } finally {
      await dispose();
    }
  });

  test("clears idle state and refreshes recency when an idle session transitions back to active", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const beforeHook = host.toolHooks.get("execute.before")!;

    try {
      // Register s-resumed-status and s-resumed-exec first, then mark them idle.
      await registerV2Ds(contextHook, "s-resumed-status");
      await host.pushEvent({ type: "session.idle", data: { sessionID: "s-resumed-status" } });

      await registerV2Ds(contextHook, "s-resumed-exec");
      await host.pushEvent({ type: "session.idle", data: { sessionID: "s-resumed-exec" } });

      // Register s-truly-idle next and mark it idle too.
      await registerV2Ds(contextHook, "s-truly-idle");
      await host.pushEvent({ type: "session.idle", data: { sessionID: "s-truly-idle" } });

      // Transition s-resumed-status back to busy via session.status and s-resumed-exec via session.execution.started.
      await host.pushEvent({
        type: "session.status",
        data: { sessionID: "s-resumed-status", status: { type: "busy" } },
      });
      await host.pushEvent({
        type: "session.execution.started",
        data: { sessionID: "s-resumed-exec" },
      });

      // Churn 260 idle sessions so cap (256) evicts oldest truly idle sessions.
      await churnV2IdleSessions(contextHook, host.pushEvent, "s-idle-b", 260);

      // s-truly-idle was evicted, while both resumed sessions MUST remain tracked and guarded.
      await expect(runV2Write(beforeHook, "s-truly-idle")).resolves.toBeUndefined();
      await expect(runV2Write(beforeHook, "s-resumed-status")).rejects.toThrow(L27_RE);
      await expect(runV2Write(beforeHook, "s-resumed-exec")).rejects.toThrow(L27_RE);
    } finally {
      await dispose();
    }
  });

  test("does not evict busy sessions when >1024 active sessions exist while pruning idle sessions to <=256", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const beforeHook = host.toolHooks.get("execute.before")!;

    try {
      // Register 1030 active/busy sessions (> 1024).
      for (let i = 0; i < 1030; i += 1) {
        await registerV2Ds(contextHook, `s-busy-${i}`);
      }

      // Also churn 260 idle sessions to confirm idle pruning still caps idle sessions at <= 256.
      await churnV2IdleSessions(contextHook, host.pushEvent, "s-idle-cap", 260);

      // The earliest busy session MUST still be tracked and guarded.
      await expect(runV2Write(beforeHook, "s-busy-0")).rejects.toThrow(L27_RE);

      // Oldest idle session beyond MAX_IDLE_SESSIONS (256) was pruned; recent idle sessions remain.
      await expect(runV2Write(beforeHook, "s-idle-cap-0")).resolves.toBeUndefined();
      await expect(runV2Write(beforeHook, "s-idle-cap-259")).rejects.toThrow(L27_RE);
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

  test.each([OTHER_MODEL, DS_MODEL])("malformed rules fail open for $id", async (model) => {
    await withInvalidRules(async () => {
      const handlers = setupDshHarness();
      const before = handlers.get("tools/pre-execute");
      const allow = () => ({ kind: "allow" });
      const call = { model, name: "bash", arguments: { command: L27_CMD } };
      expect(await (before ? before(call, allow) : allow())).toEqual({ kind: "allow" });
      expect(handlers.size).toBe(0);
    });
  });

  test("non-DSv4.1F model passes through assembly and tools/pre-execute unchanged", async () => {
    const handlers = setupDshHarness();
    const assemble = handlers.get("system-prompt/assemble")!;
    const preExec = handlers.get("tools/pre-execute")!;
    // DSH must NOT register agent/pre-step (which durably appends user messages to session log).
    expect(handlers.has("agent/pre-step")).toBe(false);

    const baseAssembly = {
      sections: [{ name: "core", text: "Hello" }],
      contexts: [],
      tools: [],
      variables: { provider: "example-provider", model: "example-model-b:high" },
    };
    const res = await assemble(baseAssembly, { scope: "agent-1" }, async () => baseAssembly);
    expect(res.sections).toHaveLength(1);

    const decision = await preExec(
      { name: "bash", arguments: { command: "echo x > foo.py" }, scope: "agent-1" },
      async () => ({ kind: "allow" }),
    );
    expect(decision).toEqual({ kind: "allow" });
  });

  test("DSv4.1F gates system-prompt/assemble behind opt-in, prefers effective route over stale agent.options, uses session.header.cwd, and avoids LP1 double-counting", async () => {
    const handlers = setupDshHarness();
    const assemble = handlers.get("system-prompt/assemble")!;
    const onRequest = handlers.get("agent/request")!;
    const preExec = handlers.get("tools/pre-execute")!;
    const onResult = handlers.get("tools/result")!;
    const agentDs = { id: "agent-ds", options: { provider: "deepseek", model: "deepseek-v4.1-flash" } };
    const agentOther = { id: "agent-other" };
    const agentUnknown = { id: "agent-untracked" };

    await withTempWorkspaceAsync(["Cargo.toml"], async (asyncDir) => {
      const dsAssembly = {
        sections: [{ name: "core", text: "Hello" }],
        contexts: [],
        tools: [],
        variables: { provider: "deepseek", model: "deepseek-v4.1-flash-eco:high", cwd: asyncDir },
      };
      const otherAssembly = {
        sections: [{ name: "core", text: "Hello" }],
        contexts: [],
        tools: [],
        variables: { provider: "example-provider", model: "example-model-a", cwd: asyncDir },
      };

      // Default: system-prompt/assemble tracks model but does NOT mutate sections.
      const defaultRes = await assemble(dsAssembly, { scope: agentDs }, async () => dsAssembly);
      expect(defaultRes.sections).toHaveLength(1);

      // Opt-in legacy system-prompt/assemble via HOA_DSV41F_SYSTEM_PROMPT=on.
      await withEnvAsync({ HOA_DSV41F_SYSTEM_PROMPT: "on" }, async () => {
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
      });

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

      // Bidirectional route switch: creation-time agent.options is Flash, but effective route
      // switches to SOTA via agent/request -> guards MUST deactivate immediately.
      await onRequest(
        { agent: agentDs },
        async () => ({ provider: "example-provider", model: "example-model-b:high" }),
      );
      const afterSotaSwitch = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" }, agent: agentDs },
        async () => ({ kind: "allow" }),
      );
      expect(afterSotaSwitch).toEqual({ kind: "allow" });

      // Switching back SOTA -> Flash re-arms guards immediately.
      await onRequest(
        { agent: agentDs },
        async () => ({ provider: "opendesign", model: "deepseek-v4.1-flash-1214:high" }),
      );
      const afterFlashSwitch = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" }, agent: agentDs },
        async () => ({ kind: "allow" }),
      );
      expect(afterFlashSwitch.kind).toBe("deny");
    });

    // Real linked worktree resolved via agent.session.header.cwd + no LP1 double-counting on WT1 deny.
    await withRealGitWorktreeFixtureAsync(async ({ worktreeDir }) => {
      const agentWt = {
        id: "agent-wt",
        options: { provider: "deepseek", model: "deepseek-v4.1-flash:high" },
        session: { header: { cwd: worktreeDir } },
      };
      for (let i = 0; i < 2; i += 1) {
        const call = {
          callId: `wt-call-${i}`,
          name: "edit",
          arguments: { path: "rel.ts" },
          agent: agentWt,
        };
        const wtDenied = await preExec(call, async () => ({ kind: "allow" }));
        expect(wtDenied.kind).toBe("deny");
        expect(wtDenied.reason).toContain("Linked git worktree");
        // Real DSH emits tools/result with isError: true even after pre-execute deny.
        // Deduplication ensures this does NOT double-count to 4 strikes after only 2 calls!
        onResult(call, { isError: true, error: { message: wtDenied.reason } });
      }
      // On attempt 3, LP1 must NOT have tripped yet (count is 2, not 4); WT1 handles relative path,
      // while an absolute-path edit on the same resolved file is still allowed.
      const absPath = `${worktreeDir}/rel.ts`;
      const thirdAbs = await preExec(
        { callId: "abs-call-3", name: "edit", arguments: { path: absPath }, agent: agentWt },
        async () => ({ kind: "allow" }),
      );
      expect(thirdAbs).toEqual({ kind: "allow" });

      // Concurrent DSH agents sharing identical provider `callId` ("call-shared-1"):
      // Agent A's pre-blocked call must NOT suppress Agent B's real failed edit outcome!
      const agentA = {
        id: "agent-concurrent-a",
        options: { provider: "deepseek", model: "deepseek-v4.1-flash:high" },
        session: { header: { cwd: worktreeDir } },
      };
      const agentB = {
        id: "agent-concurrent-b",
        options: { provider: "deepseek", model: "deepseek-v4.1-flash:high" },
        session: { header: { cwd: worktreeDir } },
      };
      const absShared = `${worktreeDir}/shared.ts`;
      for (let i = 0; i < 3; i += 1) {
        const sharedId = `call-shared-${i}`;
        // Agent A gets pre-blocked by WT1 on `sharedId`.
        const deniedA = await preExec(
          { callId: sharedId, name: "edit", arguments: { path: "rel.ts" }, agent: agentA },
          async () => ({ kind: "allow" }),
        );
        expect(deniedA.kind).toBe("deny");
        // Agent B runs an allowed absolute edit with the SAME provider `callId`, which fails at runtime.
        const callB = {
          callId: sharedId,
          name: "edit",
          arguments: { path: absShared },
          agent: agentB,
        };
        expect(await preExec(callB, async () => ({ kind: "allow" }))).toEqual({ kind: "allow" });
        onResult(callB, { isError: true, error: { message: "patch mismatch" } });
      }
      // Agent B accumulated all 3 real failures (none swallowed by Agent A's pre-blocked callId) -> LP1 trips.
      const lp1B = await preExec(
        { callId: "call-shared-3", name: "edit", arguments: { path: absShared }, agent: agentB },
        async () => ({ kind: "allow" }),
      );
      expect(lp1B.kind).toBe("deny");
      expect(lp1B.reason).toContain("3 consecutive");

      // Same-agent simultaneous calls reusing identical provider `callId` ("call_same"):
      // execCtxA is blocked by WT1 (strike 1 on same-agent.ts), while execCtxB is allowed and
      // fails at runtime on the same file (strike 2). A's post-deny tools/result is deduplicated
      // (still 2, NOT 3!). Then one more real failure reaches 3 and trips LP1 — proving:
      // 1. A's pre-block marker did NOT swallow B's real failure (otherwise count would be 2, not 3), AND
      // 2. A's own tools/result did NOT double-count WT1 (otherwise count would already be 3 after pair 1).
      const agentSame = {
        id: "agent-same-concurrent",
        options: { provider: "deepseek", model: "deepseek-v4.1-flash:high" },
        session: { header: { cwd: worktreeDir } },
      };
      const absSame = `${worktreeDir}/same-agent.ts`;
      const execCtxA = {
        callId: "call_same",
        name: "edit",
        arguments: { path: "same-agent.ts" },
        agent: agentSame,
      };
      const execCtxB = {
        callId: "call_same",
        name: "edit",
        arguments: { path: absSame },
        agent: agentSame,
      };
      const deniedA = await preExec(execCtxA, async () => ({ kind: "allow" }));
      expect(deniedA.kind).toBe("deny");
      expect(deniedA.reason).toContain("Linked git worktree");
      expect(await preExec(execCtxB, async () => ({ kind: "allow" }))).toEqual({ kind: "allow" });
      // B's real failure arrives BEFORE A's blocked tools/result callback:
      // strike 1 (WT1 on A) + strike 2 (real error on B) + 0 (deduped A tools/result) = 2 strikes.
      onResult(execCtxB, { isError: true, error: { message: "real edit error" } });
      onResult(execCtxA, { isError: true, error: { message: deniedA.reason } });

      // Count is 2 (< 3), so attempt 3 is allowed; when it fails, count hits 3 -> attempt 4 trips LP1.
      const execCtxC = {
        callId: "call_same_3",
        name: "edit",
        arguments: { path: absSame },
        agent: agentSame,
      };
      expect(await preExec(execCtxC, async () => ({ kind: "allow" }))).toEqual({ kind: "allow" });
      onResult(execCtxC, { isError: true, error: { message: "second real edit error" } });

      const lp1Same = await preExec(
        { callId: "call_same_4", name: "edit", arguments: { path: absSame }, agent: agentSame },
        async () => ({ kind: "allow" }),
      );
      expect(lp1Same.kind).toBe("deny");
      expect(lp1Same.reason).toContain("3 consecutive");
    });
  });
});
