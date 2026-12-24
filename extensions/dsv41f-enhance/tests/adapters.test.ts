import { expect, spyOn, test } from "bun:test";
import { cpSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import piFamily from "../adapters/pi-family.ts";
import openCode from "../adapters/opencode.ts";
import dsh from "../adapters/dsh.mjs";
import { withEnv, withTemp } from "./helpers.ts";

const flash = { id: "deepseek-v4.1-flash", provider: "example-provider" };
const other = { id: "example-model-a", provider: "example-provider" };
const flashRoute = { id: "deepseek-v4.1-flash-fast:high", providerID: "example-provider" };
const command = "echo hi > out.txt";
const suffix = readFileSync(new URL("../spec/prompts/user-turn-suffix.md", import.meta.url), "utf8").trim();
const broken = '{\n  "private": private-fragment';

function createPi(plugin = piFamily) {
  const hooks = new Map<string, Function>();
  plugin({ on: (name, hook) => { hooks.set(name, hook); } });
  return hooks;
}

function createOpenCode() {
  const hooks = new Map<string, Function>();
  const hook = (name: string, handler: Function) => {
    hooks.set(name, handler);
    return { dispose: () => { hooks.delete(name); } };
  };
  return { hooks, ctx: { session: { hook }, tool: { hook } } };
}

function createDsh(plugin = dsh) {
  const hooks = new Map<string, Function>();
  plugin.apply({ on: (name: string, handler: Function) => { hooks.set(name, handler); } });
  return hooks;
}

async function withBrokenRules(text: string, run: (dir: string) => unknown): Promise<void> {
  await withTemp(async (dir) => {
    for (const folder of ["adapters", "core", "spec"]) {
      cpSync(new URL(`../${folder}`, import.meta.url), join(dir, folder), { recursive: true });
    }
    const rules = join(dir, "spec", "rules.json");
    writeFileSync(rules, text);
    const warn = spyOn(console, "warn").mockImplementation(() => {});
    try {
      await run(dir);
      expect(warn).toHaveBeenCalledTimes(1);
      const warning = warn.mock.calls[0]!.join(" ");
      expect(warning).toContain(rules);
      expect(warning).not.toContain("private-fragment");
    } finally {
      warn.mockRestore();
    }
  });
}

test.each([broken, '{}', '{"models":[123]}'])("pi fails open on invalid rules: %s", async (text) => {
  await withBrokenRules(text, async (dir) => {
    const plugin = (await import(pathToFileURL(join(dir, "adapters", "pi-family.ts")).href)).default;
    const hooks = createPi(plugin);
    for (const model of [other, flash]) {
      expect(hooks.get("tool_call")?.({ toolName: "bash", input: { command } }, { model })).toBeUndefined();
    }
    expect(hooks.size).toBe(0);
  });
});

test("OpenCode fails open on malformed rules", async () => {
  await withBrokenRules(broken, async (dir) => {
    const plugin = (await import(pathToFileURL(join(dir, "adapters", "opencode.ts")).href)).default;
    const { hooks, ctx } = createOpenCode();
    const dispose = await plugin.setup(ctx);
    expect(hooks.size).toBe(0);
    await dispose();
  });
});

test("DSH fails open on malformed rules", async () => {
  await withBrokenRules(broken, async (dir) => {
    const plugin = (await import(pathToFileURL(join(dir, "adapters", "dsh.mjs")).href)).default;
    expect(createDsh(plugin).size).toBe(0);
  });
});

test("pi steers every real turn and preserves the previous serialized prefix", () => {
  const context = createPi().get("context")!;
  const model = { model: flash };
  const question = { role: "user", content: "Check build" };
  const messages = [question, { role: "assistant", content: "Running" },
    { role: "toolResult", content: "build output\n".repeat(2000) }];
  const generated = [
    { role: "user", content: "Agent follow-up", attribution: "agent" },
    { role: "user", content: "Host context", synthetic: true },
  ];
  const part = { type: "text", text: "Fix it" };
  const followUp = { role: "user", content: [part] };
  const previous = context({ messages }, model).messages;
  const next = context({ messages: [...messages, ...generated, followUp] }, model).messages;
  expect(Buffer.from(JSON.stringify(next.slice(0, messages.length)))).toEqual(Buffer.from(JSON.stringify(previous)));
  expect(next.slice(messages.length, -1)).toEqual(generated);
  expect(next.at(-1).content).toEqual([{ ...part, text: `Fix it\n\n${suffix}` }]);
  expect(question.content).toBe("Check build");
  expect(part.text).toBe("Fix it");
  expect(context({ messages: next }, model)).toBeUndefined();
  expect(context({ messages }, { model: other })).toBeUndefined();
});

test("pi honors the kill switch for shell checks and the steering switch independently", async () => {
  const hooks = createPi();
  const context = hooks.get("context")!;
  const before = hooks.get("tool_call")!;
  const model = { model: flash };
  const event = { messages: [{ role: "user", content: "Build" }] };
  const call = { toolName: "bash", input: { command } };
  expect(before(call, model)?.block).toBe(true);
  expect(before(call, { model: other })).toBeUndefined();
  await withEnv("HOA_DSV41F_STEER", "off", () => {
    expect(context(event, model)).toBeUndefined();
    expect(before(call, model)?.block).toBe(true);
  });
  await withEnv("HOA_DSV41F_ENHANCE_DISABLE", "1", () => {
    expect(context(event, model)).toBeUndefined();
    expect(before(call, model)).toBeUndefined();
  });
});

test("OpenCode uses the request model for steering and shell checks", async () => {
  const { hooks, ctx } = createOpenCode();
  const dispose = await openCode.setup(ctx);
  try {
    const context = hooks.get("context")!;
    const before = hooks.get("execute.before")!;
    const user = { role: "user", content: [{ type: "text", text: "Build" }] };
    const messages = [user];
    const sessionID = "test-session";
    const tool = { tool: "shell", sessionID, input: { command } };
    context({ sessionID, model: flashRoute, messages });
    expect(messages[0].content).toEqual([{ type: "text", text: `Build\n\n${suffix}` }]);
    expect(user.content).toEqual([{ type: "text", text: "Build" }]);
    await expect(before(tool)).rejects.toThrow("L27");
    const fallback = [user];
    context({ sessionID, model: other, messages: fallback });
    expect(fallback[0]).toBe(user);
    await expect(before(tool)).resolves.toBeUndefined();
  } finally {
    await dispose();
  }
});

test("DSH gates the shell call on the routed model, without borrowing unrelated scopes", async () => {
  const hooks = createDsh();
  const request = hooks.get("agent/request")!;
  const before = hooks.get("tools/pre-execute")!;
  const agent = {};
  const tool = { agent, name: "bash", arguments: { command } };
  const allow = () => ({ kind: "allow" });
  await request({ agent }, () => ({ model: flash.id }));
  expect((await before(tool, allow)).kind).toBe("deny");
  expect(await before({ ...tool, agent: {} }, allow)).toEqual(allow());
  await request({ agent }, () => ({ model: other.id }));
  expect(await before(tool, allow)).toEqual(allow());
});
