import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { createModelMatcher } from "../core/model.mjs";
import { injectUserTurnSuffix, inspectToolCall } from "../core/index.mjs";
import baseVectors from "./vectors.json";
import additionalVectors from "./vectors-l27.json";
import { guard, models } from "../spec/rules.json";

const suffix = readFileSync(new URL("../spec/prompts/user-turn-suffix.md", import.meta.url), "utf8").trim();
const matches = createModelMatcher(models);

test.each(baseVectors.modelCases)("model allowlist: $name", ({ modelId, expected }) => {
  expect(matches(modelId)).toBe(expected);
});

describe("injectUserTurnSuffix (ephemeral per-turn steering)", () => {

  test("appends bilingual suffix to every string user message without mutating input", () => {
    const original = [
      { role: "user", content: "First question" },
      { role: "assistant", content: "First answer" },
      { role: "user", content: "Second question" },
    ];
    const res = injectUserTurnSuffix(original, suffix);
    expect(res.changed).toBe(true);
    expect(res.messages).not.toBe(original);
    expect(res.messages[0].content).toBe(`First question\n\n${suffix}`);
    expect(res.messages[2].content).toBe(`Second question\n\n${suffix}`);
    // Original transcript untouched.
    expect(original[2].content).toBe("Second question");

    // Idempotent on retry / multi-step loop.
    const again = injectUserTurnSuffix(res.messages, suffix);
    expect(again.changed).toBe(false);
    expect(again.messages).toBe(res.messages);
  });

  test("appends to structured content-part arrays while preserving images and non-text parts", () => {
    const imagePart = { type: "image", data: "abc" };
    const textPart = { type: "text", text: "Inspect this screenshot" };
    const original = [{ role: "user", content: [imagePart, textPart] }];

    const res = injectUserTurnSuffix(original, suffix);
    expect(res.changed).toBe(true);
    expect(res.messages[0].content).toHaveLength(2);
    expect(res.messages[0].content[0]).toBe(imagePart);
    expect(res.messages[0].content[1]).toEqual({
      type: "text",
      text: `Inspect this screenshot\n\n${suffix}`,
    });
    // Original text part untouched.
    expect(textPart.text).toBe("Inspect this screenshot");
  });

  test("skips tool-result-only user messages", () => {
    const original = [
      { role: "user", content: [{ type: "text", text: "Fix the bug" }] },
      { role: "assistant", content: [{ type: "tool_use", id: "t1" }] },
      { role: "user", content: [{ type: "tool_result", tool_use_id: "t1", content: "ok" }] },
    ];
    const res = injectUserTurnSuffix(original, suffix);
    expect(res.changed).toBe(true);
    expect(res.messages[0].content[0]).toEqual({
      type: "text",
      text: `Fix the bug\n\n${suffix}`,
    });
    expect(res.messages[2]).toBe(original[2]);

    // If only tool-result user messages exist, makes no mutation.
    const onlyToolResults = [
      { role: "user", content: [{ type: "tool_result", tool_use_id: "t1", content: "ok" }] },
    ];
    const skipped = injectUserTurnSuffix(onlyToolResults, suffix);
    expect(skipped.changed).toBe(false);
    expect(skipped.messages).toBe(onlyToolResults);
  });

  test("skips DSH plugin/tool sourced user-role messages", () => {
    const original = [
      { role: "user", source: { kind: "user" }, content: [{ type: "text", text: "Real prompt" }] },
      { role: "user", source: { kind: "plugin", plugin: "runtime" }, content: [{ type: "text", text: "Runtime context" }] },
      { role: "user", source: { kind: "tool", callId: "c1" }, content: [{ type: "tool-result", text: "output" }] },
    ];
    const res = injectUserTurnSuffix(original, suffix);
    expect(res.changed).toBe(true);
    expect(res.messages[0].content[0]).toEqual({
      type: "text",
      text: `Real prompt\n\n${suffix}`,
    });
    expect(res.messages[1]).toBe(original[1]);
    expect(res.messages[2]).toBe(original[2]);
  });
});

describe("inspectToolCall (shared vectors)", () => {
  for (const tc of [...baseVectors.guardCases, ...additionalVectors.guardCases]) {
    test(tc.name, () => {
      const verdict = inspectToolCall(tc.tool, tc.args, guard);
      expect(verdict.action).toBe(tc.action);
      if (tc.action === "block") {
        expect(verdict.action === "block" ? verdict.ruleId : "").toBe(tc.ruleId);
        expect(verdict.action === "block" ? verdict.reason.length : 0).toBeGreaterThan(10);
      }
    });
  }
});
