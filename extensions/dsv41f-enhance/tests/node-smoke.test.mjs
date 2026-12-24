import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { createModelMatcher } from "../core/model.mjs";
import { injectUserTurnSuffix, inspectToolCall } from "../core/index.mjs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const { guard, models } = JSON.parse(read("../spec/rules.json"));
const { modelCases, guardCases } = JSON.parse(read("./vectors.json"));
const additional = JSON.parse(read("./vectors-l27.json"));

test("Node dispatch can use the bundled model matcher and guard", () => {
  const matches = createModelMatcher(models);
  for (const { name, modelId, expected } of modelCases) assert.equal(matches(modelId), expected, name);
  for (const row of [...guardCases, ...additional.guardCases]) {
    const verdict = inspectToolCall(row.tool, row.args, guard);
    assert.equal(verdict.action, row.action, row.name);
    if (row.action === "block") assert.equal(verdict.ruleId, row.ruleId, row.name);
  }
});

test("Node can steer consecutive user messages without changing the transcript", () => {
  const suffix = read("../spec/prompts/user-turn-suffix.md").trim();
  const messages = [{ role: "user", content: "Ping" }, { role: "user", content: "Pong" }];
  const rewritten = injectUserTurnSuffix(messages, suffix);
  assert.deepEqual(rewritten.messages.map((message) => message.content), [`Ping\n\n${suffix}`, `Pong\n\n${suffix}`]);
  assert.deepEqual(messages.map((message) => message.content), ["Ping", "Pong"]);
});
