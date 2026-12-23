import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  buildPromptAddon,
  createEditLoopBreaker,
  detectWorkspaceStacks,
  getUserTurnSuffix,
  injectUserTurnSuffix,
  inspectToolCall,
  inspectWorktreeRelativePath,
  isDsv41fModel,
  parseShellQuotes,
  resolveModelProfile,
} from "../core/index.mjs";
import * as dshPlugin from "../adapters/dsh.mjs";

const TESTS_DIR = fileURLToPath(new URL(".", import.meta.url));
const baseVectors = JSON.parse(readFileSync(join(TESTS_DIR, "vectors.json"), "utf8"));
const l27Vectors = JSON.parse(readFileSync(join(TESTS_DIR, "vectors-l27.json"), "utf8"));
const vectors = {
  modelCases: baseVectors.modelCases,
  guardCases: [...baseVectors.guardCases, ...l27Vectors.guardCases],
};

describe("Node 20+ zero-dep ESM core parity", () => {
  it("matches all shared modelCases vectors", () => {
    for (const tc of vectors.modelCases) {
      const actual = isDsv41fModel(tc.modelId, tc.providerId, { env: tc.env ?? {} });
      assert.equal(actual, tc.expected, `modelCase failed: ${tc.name}`);
    }
  });

  it("matches all shared guardCases vectors", () => {
    for (const tc of vectors.guardCases) {
      const verdict = inspectToolCall(tc.tool, tc.args, { env: {} });
      assert.equal(verdict.action, tc.action, `guardCase action failed: ${tc.name}`);
      if (tc.action === "block") {
        assert.equal(verdict.ruleId, tc.ruleId, `guardCase ruleId failed: ${tc.name}`);
      }
    }
  });

  it("parses quote spans accurately under Node", () => {
    const tokens = parseShellQuotes(`gh pr create --body 'ok \`a\`' --title "bad \`b\`"`);
    const words = tokens.filter((t) => t.kind === "word");
    assert.equal(words[4].spans[0].quote, "single");
    assert.equal(words[4].spans[0].hasUnescapedBacktick, false);
    assert.equal(words[6].spans[0].quote, "double");
    assert.equal(words[6].spans[0].hasUnescapedBacktick, true);
  });

  it("detects stack overlays and runs dsh Cordis adapter under Node", async () => {
    const dir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-node-"));
    try {
      writeFileSync(join(dir, "go.mod"), "", "utf8");
      assert.deepEqual(detectWorkspaceStacks(dir), ["go"]);
      const expectedCore = readFileSync(join(TESTS_DIR, "../spec/prompts/core.md"), "utf8").trim();
      const expectedGo = readFileSync(join(TESTS_DIR, "../spec/prompts/stacks/go.md"), "utf8").trim();
      assert.equal(buildPromptAddon(dir), `${expectedCore}\n\n${expectedGo}`);

      assert.equal(resolveModelProfile("opendesign/deepseek-v4.1-flash-1214:high")?.id, "deepseek-v4.1-flash");
      const suffix = getUserTurnSuffix();
      const injected = injectUserTurnSuffix([{ role: "user", content: "Ping" }], suffix);
      assert.equal(injected.changed, true);
      assert.equal(injected.messages[0].content, `Ping\n\n${suffix}`);

      const handlers = new Map();
      dshPlugin.apply({ on: (evt, fn) => handlers.set(evt, fn) });
      const base = {
        sections: [],
        contexts: [],
        tools: [],
        variables: { provider: "deepseek", model: "deepseek-v4.1-flash:high", cwd: dir },
      };
      // Default: system-prompt/assemble does not mutate sections.
      const assembled = await handlers.get("system-prompt/assemble")(
        base,
        { scope: "s1" },
        async () => base,
      );
      assert.equal(assembled.sections.length, 0);
      // DSH intentionally does not register agent/pre-step (would durably append suffix to log).
      assert.equal(handlers.has("agent/pre-step"), false);

      // Opt-in legacy system-prompt/assemble via HOA_DSV41F_SYSTEM_PROMPT=on.
      const prevSys = process.env.HOA_DSV41F_SYSTEM_PROMPT;
      process.env.HOA_DSV41F_SYSTEM_PROMPT = "on";
      try {
        const orderedBase = {
          sections: [
            { name: "harness:identity", order: -1000, text: "Identity" },
            { name: "tool:bash", order: 1000, text: "Bash" },
          ],
          contexts: [],
          tools: [],
          variables: { provider: "deepseek", model: "deepseek-v4.1-flash", cwd: dir },
        };
        const orderedAssembled = await handlers.get("system-prompt/assemble")(
          orderedBase,
          { scope: "s2" },
          async () => orderedBase,
        );
        assert.equal(orderedAssembled.sections.length, 3);
        for (const sec of orderedAssembled.sections) {
          assert.equal(typeof sec.order, "number");
          assert.equal(Number.isFinite(sec.order), true);
        }
        assert.ok(orderedAssembled.sections[2].order > orderedAssembled.sections[1].order);
      } finally {
        if (prevSys === undefined) delete process.env.HOA_DSV41F_SYSTEM_PROMPT;
        else process.env.HOA_DSV41F_SYSTEM_PROMPT = prevSys;
      }

      // WT1 worktree guard + LP1 loop-breaker smoke under Node.
      const mainRepo = join(dir, "main");
      const wtRepo = join(dir, "wt");
      mkdirSync(mainRepo, { recursive: true });
      execFileSync("git", ["init", "-q", "-b", "main"], { cwd: mainRepo });
      execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: mainRepo });
      execFileSync("git", ["config", "user.name", "Test User"], { cwd: mainRepo });
      writeFileSync(join(mainRepo, "a.go"), "package main\n", "utf8");
      execFileSync("git", ["add", "a.go"], { cwd: mainRepo });
      execFileSync("git", ["commit", "-q", "-m", "init"], { cwd: mainRepo });
      execFileSync("git", ["worktree", "add", "-q", "-b", "wt", wtRepo], { cwd: mainRepo });
      const wtDecision = inspectWorktreeRelativePath("edit", { path: "main.go" }, wtRepo, { env: {} });
      assert.equal(wtDecision.action, "block");
      assert.equal(wtDecision.ruleId, "WT1");
      assert.equal(
        inspectWorktreeRelativePath("edit", { path: "main.go" }, mainRepo, { env: {} }).action,
        "allow",
      );
      const breaker = createEditLoopBreaker({ env: {} });
      for (let i = 0; i < 3; i += 1) {
        breaker.recordOutcome("s1", "edit", { path: "main.go" }, true, wtRepo);
      }
      assert.equal(breaker.beforeToolCall("s1", "edit", { path: "main.go" }, wtRepo).action, "block");

      const denied = await handlers.get("tools/pre-execute")(
        { name: "bash", arguments: { command: "echo hi > file.go" }, scope: "s1" },
        async () => ({ kind: "allow" }),
      );
      assert.equal(denied.kind, "deny");

      // Ownerless call must fail-safe as non-DSv4.1F without borrowing s1's model.
      const ownerless = await handlers.get("tools/pre-execute")(
        { name: "bash", arguments: { command: "echo hi > file.go" } },
        async () => ({ kind: "allow" }),
      );
      assert.deepEqual(ownerless, { kind: "allow" });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("honors kill-switch before loading missing specDir", () => {
    const missingSpec = join(TESTS_DIR, "__nonexistent_spec__");
    assert.equal(
      isDsv41fModel("deepseek-v4.1-flash", "deepseek", {
        env: { HOA_DSV41F_ENHANCE_DISABLE: "1" },
        specDir: missingSpec,
      }),
      false,
    );
    assert.deepEqual(
      inspectToolCall("bash", { command: "echo hi > a.py" }, {
        env: { HOA_DSV41F_ENHANCE_DISABLE: "1" },
        specDir: missingSpec,
      }),
      { action: "allow" },
    );
  });
});
