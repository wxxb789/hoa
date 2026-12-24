import { expect, spyOn, test } from "bun:test";
import { cpSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import piFamily from "../adapters/pi-family.ts";
import openCode, { setupOpenCodeV2Plugin } from "../adapters/opencode.ts";
import { withEnv, withTemp } from "./helpers.ts";

const flash = { id: "deepseek-v4.1-flash", provider: "example-provider" };
const other = { id: "example-model-a", provider: "example-provider" };
const flashRoute = { id: "deepseek-v4.1-flash-fast:high", providerID: "example-provider" };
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
  return { hooks, ctx: { session: { hook } } };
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

test.each([
  ["HOA_DSV41F_STEER", "off"],
  ["HOA_DSV41F_ENHANCE_DISABLE", "1"],
])("pi leaves the request unsteered when %s=%s", async (key, value) => {
  const context = createPi().get("context")!;
  const model = { model: flash };
  const event = { messages: [{ role: "user", content: "Build" }] };
  await withEnv(key, value, () => expect(context(event, model)).toBeUndefined());
  expect(context(event, model)?.messages[0].content).toBe(`Build\n\n${suffix}`);
});

test("OpenCode uses the request model, preserves history, and releases its context hook", async () => {
  const { hooks, ctx } = createOpenCode();
  expect(openCode.id).toBe("hoa-dsv41f-enhance");
  expect(openCode.setup).toBe(setupOpenCodeV2Plugin);
  const dispose = await openCode.setup(ctx);
  try {
    const context = hooks.get("context")!;
    const user = { role: "user", content: [{ type: "text", text: "Build" }] };
    const messages = [user];
    const sessionID = "test-session";
    context({ sessionID, model: flashRoute, messages });
    expect(messages[0].content).toEqual([{ type: "text", text: `Build\n\n${suffix}` }]);
    expect(user.content).toEqual([{ type: "text", text: "Build" }]);
    const fallback = [user];
    context({ sessionID, model: { id: other.id, providerID: "example-provider" }, messages: fallback });
    expect(fallback[0]).toBe(user);
  } finally {
    await dispose();
  }
  expect(hooks.has("context")).toBe(false);
});
test("debug logging is opt-in and records only actual suffix injection", async () => {
  await withTemp(async (dir) => {
    await withEnv("XDG_STATE_HOME", dir, async () => {
      const log = join(dir, "hoa", "dsv41f", "steering.jsonl");
      const event = { messages: [{ role: "user", content: "Check primary" }] };
      await withEnv("HOA_DSV41F_DEBUG", "0", () => {
        const context = createPi().get("context")!;
        expect(context(event, { model: flash })).toBeDefined();
        expect(existsSync(log)).toBe(false);
      });
      await withEnv("HOA_DSV41F_DEBUG", "1", () => {
        const context = createPi().get("context")!;
        const steered = context(event, { model: flash });
        expect(context(steered, { model: flash })).toBeUndefined();
        expect(context(event, { model: other })).toBeUndefined();
        const events = readFileSync(log, "utf8").trim().split("\n").map((line) => JSON.parse(line));
        expect(events).toEqual([{
          timestamp: expect.any(String), event: "suffix_injected", adapter: "pi-family", model: flash.id,
        }]);
      });
    });
  });
});
