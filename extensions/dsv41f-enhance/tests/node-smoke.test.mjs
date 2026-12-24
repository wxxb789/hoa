import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { createModelMatcher } from "../core/model.mjs";
import { injectUserTurnSuffix } from "../core/index.mjs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const { models } = JSON.parse(read("../spec/rules.json"));
const modelCases = JSON.parse(read("./model-cases.json"));
test("Node dispatch uses the exact base-model allowlist", () => {
  const matches = createModelMatcher(models);
  for (const { name, modelId, expected } of modelCases) assert.equal(matches(modelId), expected, name);
});

test("Node can steer consecutive user messages without changing the transcript", () => {
  const suffix = read("../spec/prompts/user-turn-suffix.md").trim();
  const messages = [{ role: "user", content: "Ping" }, { role: "user", content: "Pong" }];
  const rewritten = injectUserTurnSuffix(messages, suffix);
  assert.deepEqual(rewritten.messages.map((message) => message.content), [`Ping\n\n${suffix}`, `Pong\n\n${suffix}`]);
  assert.deepEqual(messages.map((message) => message.content), ["Ping", "Pong"]);
});
