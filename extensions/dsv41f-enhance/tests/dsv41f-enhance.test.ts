import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import {
  buildPromptAddon,
  createEditLoopBreaker,
  detectWorkspaceStacks,
  emitDebugLog,
  getUserTurnSuffix,
  getUserTurnSuffixSentinel,
  injectUserTurnSuffix,
  inspectToolCall,
  inspectWorktreeRelativePath,
  isDebugEnabled,
  isDsv41fModel,
  isLinkedGitWorktree,
  isSystemPromptEnabled,
  isUserTurnSteerEnabled,
  loadRules,
  parseShellQuotes,
  resolveModelProfile,
  stripReadPathSelector,
} from "../core/index.mjs";
import {
  PKG_ROOT,
  TESTS_DIR,
  withRealGitWorktreeFixture,
  withTempWorkspace,
} from "./helpers.ts";

const baseVectors = JSON.parse(readFileSync(join(TESTS_DIR, "vectors.json"), "utf8"));
const l27Vectors = JSON.parse(readFileSync(join(TESTS_DIR, "vectors-l27.json"), "utf8"));
const vectors = {
  modelCases: baseVectors.modelCases,
  guardCases: [...baseVectors.guardCases, ...l27Vectors.guardCases],
};

function loadCanonicalPromptFragments(): { core: string; stacks: Record<string, string> } {
  const rules = loadRules() as {
    prompt: {
      coreFile: string;
      stacks: Array<{ id: string; file: string }>;
    };
  };
  const core = readFileSync(join(PKG_ROOT, "spec", rules.prompt.coreFile), "utf8").trim();
  const stacks: Record<string, string> = {};
  for (const s of rules.prompt.stacks) {
    stacks[s.id] = readFileSync(join(PKG_ROOT, "spec", s.file), "utf8").trim();
  }
  return { core, stacks };
}
const CANONICAL_PROMPTS = loadCanonicalPromptFragments();

describe("spec budgets", () => {
  test("core prompt, user-turn suffix, and every stack overlay stay within spec byte budgets", () => {
    const rules = loadRules() as {
      prompt: {
        coreFile: string;
        userTurnSuffixFile: string;
        maxCoreBytes: number;
        maxUserTurnSuffixBytes: number;
        maxStackBytes: number;
        stacks: Array<{ id: string; file: string }>;
      };
    };
    const coreBytes = Buffer.byteLength(
      readFileSync(join(PKG_ROOT, "spec", rules.prompt.coreFile), "utf8"),
      "utf8",
    );
    expect(coreBytes).toBeGreaterThan(0);
    expect(coreBytes).toBeLessThanOrEqual(rules.prompt.maxCoreBytes);

    const suffixBytes = Buffer.byteLength(
      readFileSync(join(PKG_ROOT, "spec", rules.prompt.userTurnSuffixFile), "utf8"),
      "utf8",
    );
    expect(suffixBytes).toBeGreaterThan(0);
    expect(suffixBytes).toBeLessThanOrEqual(rules.prompt.maxUserTurnSuffixBytes);

    for (const stack of rules.prompt.stacks) {
      const stackBytes = Buffer.byteLength(
        readFileSync(join(PKG_ROOT, "spec", stack.file), "utf8"),
        "utf8",
      );
      expect(stackBytes).toBeGreaterThan(0);
      expect(stackBytes).toBeLessThanOrEqual(rules.prompt.maxStackBytes);
    }
  });
});

describe("isDsv41fModel (shared vectors)", () => {
  for (const tc of vectors.modelCases) {
    test(tc.name, () => {
      const result = isDsv41fModel(tc.modelId, tc.providerId, {
        env: tc.env ?? {},
      });
      expect(result).toBe(tc.expected);
    });
  }

  test("HOA_DSV41F_ENHANCE_DISABLE=1 short-circuits before loading broken/missing specDir", () => {
    const missingSpec = join(PKG_ROOT, "__nonexistent_spec_dir__");
    expect(
      isDsv41fModel("deepseek-v4.1-flash", "deepseek", {
        env: { HOA_DSV41F_ENHANCE_DISABLE: "1" },
        specDir: missingSpec,
      }),
    ).toBe(false);
    expect(
      inspectToolCall("bash", { command: "echo hi > a.py" }, {
        env: { HOA_DSV41F_ENHANCE_DISABLE: "1" },
        specDir: missingSpec,
      }),
    ).toEqual({ action: "allow" });
  });

  test("resolveModelProfile returns canonical profile for allowlisted models and null for unlisted/SOTA models", () => {
    const matched = resolveModelProfile("opendesign/deepseek-v4.1-flash-1214:high", undefined, {
      env: {},
    });
    expect(matched).not.toBeNull();
    expect(matched?.id).toBe("deepseek-v4.1-flash");
    expect(matched?.steerDefault).toBe(true);
    expect(matched?.systemPromptDefault).toBe(false);

    for (const unlisted of [
      "anthropic/claude-opus-4:high",
      "google/gemini-2.5-pro:high",
      "openai/gpt-5:high",
      "deepseek/deepseek-r1:high",
      "deepseek/deepseek-v4.1-pro#max",
    ]) {
      expect(resolveModelProfile(unlisted, undefined, { env: {} })).toBeNull();
      expect(isDsv41fModel(unlisted, undefined, { env: {} })).toBe(false);
    }
  });

  test("HOA_DSV41F_STEER and HOA_DSV41F_SYSTEM_PROMPT toggles honor defaults and explicit overrides", () => {
    const profile = resolveModelProfile("deepseek-v4.1-flash:high", undefined, { env: {} });
    expect(isUserTurnSteerEnabled(profile, { env: {} })).toBe(true);
    expect(isUserTurnSteerEnabled(profile, { env: { HOA_DSV41F_STEER: "off" } })).toBe(false);
    expect(isUserTurnSteerEnabled(profile, { env: { HOA_DSV41F_STEER: "0" } })).toBe(false);
    expect(isUserTurnSteerEnabled(profile, { env: { HOA_DSV41F_STEER: "false" } })).toBe(false);
    expect(isUserTurnSteerEnabled(profile, { env: { HOA_DSV41F_ENHANCE_DISABLE: "1" } })).toBe(false);

    expect(isSystemPromptEnabled(profile, { env: {} })).toBe(false);
    expect(isSystemPromptEnabled(profile, { env: { HOA_DSV41F_SYSTEM_PROMPT: "on" } })).toBe(true);
    expect(isSystemPromptEnabled(profile, { env: { HOA_DSV41F_SYSTEM_PROMPT: "1" } })).toBe(true);
    expect(isSystemPromptEnabled(profile, { env: { HOA_DSV41F_SYSTEM_PROMPT: "off" } })).toBe(false);
    expect(
      isSystemPromptEnabled(profile, {
        env: { HOA_DSV41F_SYSTEM_PROMPT: "on", HOA_DSV41F_ENHANCE_DISABLE: "1" },
      }),
    ).toBe(false);
  });
});

describe("injectUserTurnSuffix (ephemeral per-turn steering)", () => {
  const suffix = getUserTurnSuffix();
  const sentinel = getUserTurnSuffixSentinel();

  test("appends bilingual suffix to latest string user message without mutating input", () => {
    const original = [
      { role: "user", content: "First question" },
      { role: "assistant", content: "First answer" },
      { role: "user", content: "Second question" },
    ];
    const res = injectUserTurnSuffix(original, suffix, { sentinel });
    expect(res.changed).toBe(true);
    expect(res.messages).not.toBe(original);
    expect(res.messages[0]).toBe(original[0]);
    expect(res.messages[2].content).toBe(`Second question\n\n${suffix}`);
    // Original transcript untouched.
    expect(original[2].content).toBe("Second question");

    // Idempotent on retry / multi-step loop.
    const again = injectUserTurnSuffix(res.messages, suffix, { sentinel });
    expect(again.changed).toBe(false);
    expect(again.messages).toBe(res.messages);
  });

  test("appends to structured content-part arrays while preserving images and non-text parts", () => {
    const imagePart = { type: "image", data: "abc" };
    const textPart = { type: "text", text: "Inspect this screenshot" };
    const original = [{ role: "user", content: [imagePart, textPart] }];

    const res = injectUserTurnSuffix(original, suffix, { sentinel });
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

  test("skips tool-result-only user messages and attaches to the latest real user turn", () => {
    const original = [
      { role: "user", content: [{ type: "text", text: "Fix the bug" }] },
      { role: "assistant", content: [{ type: "tool_use", id: "t1" }] },
      { role: "user", content: [{ type: "tool_result", tool_use_id: "t1", content: "ok" }] },
    ];
    const res = injectUserTurnSuffix(original, suffix, { sentinel });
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
    const skipped = injectUserTurnSuffix(onlyToolResults, suffix, { sentinel });
    expect(skipped.changed).toBe(false);
    expect(skipped.messages).toBe(onlyToolResults);
  });

  test("skips DSH plugin/tool sourced user-role messages", () => {
    const original = [
      { role: "user", source: { kind: "user" }, content: [{ type: "text", text: "Real prompt" }] },
      { role: "user", source: { kind: "plugin", plugin: "runtime" }, content: [{ type: "text", text: "Runtime context" }] },
      { role: "user", source: { kind: "tool", callId: "c1" }, content: [{ type: "tool-result", text: "output" }] },
    ];
    const res = injectUserTurnSuffix(original, suffix, { sentinel });
    expect(res.changed).toBe(true);
    expect(res.messages[0].content[0]).toEqual({
      type: "text",
      text: `Real prompt\n\n${suffix}`,
    });
    expect(res.messages[1]).toBe(original[1]);
    expect(res.messages[2]).toBe(original[2]);
  });
});

describe("runtime guards: linked-worktree path (WT1), edit loop-breaker (LP1), and HOA_DSV41F_DEBUG", () => {
  test("WT1 distinguishes real git worktree from main repo and git submodule, and handles patchText", () => {
    withRealGitWorktreeFixture(({ mainDir, worktreeDir, submoduleDir }) => {
      expect(isLinkedGitWorktree(worktreeDir)).toBe(true);
      expect(isLinkedGitWorktree(mainDir)).toBe(false);
      expect(isLinkedGitWorktree(submoduleDir)).toBe(false);

      const blockedEdit = inspectWorktreeRelativePath(
        "edit",
        { path: "src/app.ts" },
        worktreeDir,
        { env: {} },
      );
      expect(blockedEdit.action).toBe("block");
      if (blockedEdit.action === "block") {
        expect(blockedEdit.ruleId).toBe("WT1");
        expect(blockedEdit.reason).toContain(join(worktreeDir, "src", "app.ts"));
      }

      const blockedPatch = inspectWorktreeRelativePath(
        "apply_patch",
        { input: "*** Begin Patch\n*** Update File: src/app.ts\n*** End Patch\n" },
        worktreeDir,
        { env: {} },
      );
      expect(blockedPatch.action).toBe("block");

      // OpenCode / native `patch` tool with `patchText` parameter.
      const blockedNativePatch = inspectWorktreeRelativePath(
        "patch",
        { patchText: "*** Begin Patch\n*** Add File: src/new.ts\n+hi\n*** End Patch\n" },
        worktreeDir,
        { env: {} },
      );
      expect(blockedNativePatch.action).toBe("block");

      const absTarget = join(worktreeDir, "src", "app.ts");
      expect(
        inspectWorktreeRelativePath("write", { path: absTarget }, worktreeDir, { env: {} }),
      ).toEqual({ action: "allow" });

      // Main repo and git submodule allow relative paths (not linked worktrees).
      expect(
        inspectWorktreeRelativePath("edit", { path: "src/app.ts" }, mainDir, { env: {} }),
      ).toEqual({ action: "allow" });
      expect(
        inspectWorktreeRelativePath("edit", { path: "src/app.ts" }, submoduleDir, { env: {} }),
      ).toEqual({ action: "allow" });
    });

    // Non-worktree directory (no .git file) allows relative paths.
    withTempWorkspace(["package.json"], (plainDir) => {
      expect(isLinkedGitWorktree(plainDir)).toBe(false);
      expect(
        inspectWorktreeRelativePath("edit", { path: "src/app.ts" }, plainDir, { env: {} }),
      ).toEqual({ action: "allow" });
    });
  });

  test("LP1 blocks after 3 consecutive failed edits on same file and resets on OMP selector read, file switch, or success", () => {
    expect(stripReadPathSelector("Q:/path/file.ts:50-100:raw")).toBe("Q:/path/file.ts");
    expect(stripReadPathSelector("Q:/path/file.ts:raw:2-4")).toBe("Q:/path/file.ts");
    expect(stripReadPathSelector("/repo/src/a.ts:5-16,960-973")).toBe("/repo/src/a.ts");
    expect(stripReadPathSelector("C:\\repo\\src\\a.ts:-10")).toBe("C:\\repo\\src\\a.ts");

    const breaker = createEditLoopBreaker({ env: {} });
    const argsA = { path: "src/foo.ts" };
    const argsB = { path: "src/bar.ts" };
    expect(breaker.beforeToolCall("s1", "edit", argsA, PKG_ROOT)).toEqual({ action: "allow" });
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    // Switching to a different file resets File A's consecutive streak.
    breaker.recordOutcome("s1", "edit", argsB, true, PKG_ROOT);
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    expect(breaker.beforeToolCall("s1", "edit", argsA, PKG_ROOT)).toEqual({ action: "allow" });
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);

    const blocked = breaker.beforeToolCall("s1", "edit", argsA, PKG_ROOT);
    expect(blocked.action).toBe("block");
    if (blocked.action === "block") {
      expect(blocked.ruleId).toBe("LP1");
      expect(blocked.reason).toContain("3 consecutive");
    }

    // Different session unaffected.
    expect(breaker.beforeToolCall("s2", "edit", argsA, PKG_ROOT)).toEqual({ action: "allow" });

    // Reading the file with OMP :50-100:raw selector clears the loop streak.
    const absFoo = join(PKG_ROOT, "src", "foo.ts");
    expect(breaker.beforeToolCall("s1", "read", { path: `${absFoo}:50-100:raw` }, PKG_ROOT)).toEqual({
      action: "allow",
    });
    expect(breaker.beforeToolCall("s1", "edit", argsA, PKG_ROOT)).toEqual({ action: "allow" });

    // Successful edit resets streak.
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    breaker.recordOutcome("s1", "edit", argsA, false, PKG_ROOT);
    breaker.recordOutcome("s1", "edit", argsA, true, PKG_ROOT);
    expect(breaker.beforeToolCall("s1", "edit", argsA, PKG_ROOT)).toEqual({ action: "allow" });
  });

  test("HOA_DSV41F_DEBUG=1 emits structured telemetry and is silent when unset", () => {
    const lines: string[] = [];
    expect(isDebugEnabled({ env: {} })).toBe(false);
    emitDebugLog("pi-family", "loaded", {}, { env: {}, sink: (l) => lines.push(l) });
    expect(lines).toHaveLength(0);

    expect(isDebugEnabled({ env: { HOA_DSV41F_DEBUG: "1" } })).toBe(true);
    emitDebugLog(
      "pi-family",
      "user_suffix_injected",
      { profile: "deepseek-v4.1-flash" },
      { env: { HOA_DSV41F_DEBUG: "1" }, sink: (l) => lines.push(l) },
    );
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain("[dsv41f-enhance:debug]");
    expect(lines[0]).toContain('"event":"user_suffix_injected"');
  });
});

describe("parseShellQuotes lexer edge cases", () => {
  test("distinguishes single quotes, double quotes, and escape sequences", () => {
    const tokens = parseShellQuotes(
      `gh pr create --body 'literal \`x\` $(y)' --title "escaped \\\`z\\\` and unescaped $(id)"`,
    );
    const words = tokens.filter((t) => t.kind === "word");
    const singleArg = words[4];
    expect(singleArg.spans).toHaveLength(1);
    expect(singleArg.spans[0].quote).toBe("single");
    expect(singleArg.spans[0].hasUnescapedBacktick).toBe(false);
    expect(singleArg.spans[0].hasUnescapedCommandSub).toBe(false);

    const doubleArg = words[6];
    expect(doubleArg.spans).toHaveLength(1);
    expect(doubleArg.spans[0].quote).toBe("double");
    expect(doubleArg.spans[0].hasUnescapedBacktick).toBe(false);
    expect(doubleArg.spans[0].hasUnescapedCommandSub).toBe(true);
  });

  test("tracks escaped backslash before backtick inside double quotes", () => {
    const tokens = parseShellQuotes(`gh pr create --body "ok \\\\\`boom\`"`);
    const bodyArg = tokens.filter((t) => t.kind === "word")[4];
    expect(bodyArg.spans[0].quote).toBe("double");
    expect(bodyArg.spans[0].hasUnescapedBacktick).toBe(true);
  });

  test("captures heredoc bodies without splitting them as shell commands", () => {
    const tokens = parseShellQuotes("python3 - <<'EOF'\nopen('a.py', 'w').write('x')\nEOF\necho ok");
    const heredocs = tokens.filter((t) => t.kind === "heredoc");
    expect(heredocs).toHaveLength(1);
    expect(heredocs[0].value).toBe("open('a.py', 'w').write('x')");
  });

  test("binds heredoc token immediately to its declaring stage before &&", () => {
    const tokens = parseShellQuotes("python3 - <<'EOF' && echo done\nprint(1)\nEOF");
    const andIdx = tokens.findIndex((t) => t.kind === "operator" && t.text === "&&");
    const hdIdx = tokens.findIndex((t) => t.kind === "heredoc");
    expect(hdIdx).toBeGreaterThan(-1);
    expect(andIdx).toBeGreaterThan(hdIdx);
    expect(tokens[hdIdx].value).toBe("print(1)");
  });

  test("does not flag POSIX arithmetic expansion $((1 + 2)) as command substitution", () => {
    const tokens = parseShellQuotes('gh pr create --body "Sum: $((1 + 2))"');
    const bodyArg = tokens.filter((t) => t.kind === "word")[4];
    expect(bodyArg.spans[0].quote).toBe("double");
    expect(bodyArg.spans[0].hasUnescapedCommandSub).toBe(false);
    expect(bodyArg.spans[0].hasUnescapedBacktick).toBe(false);
  });

  test("treats backticks as escapes in PowerShell mode and pwsh invocations", () => {
    const psTokens = parseShellQuotes('gh pr create --body "Line1`nLine2 `$(safe)"', {
      powershell: true,
    });
    const psBody = psTokens.filter((t) => t.kind === "word")[4];
    expect(psBody.spans[0].hasUnescapedBacktick).toBe(false);
    expect(psBody.spans[0].hasUnescapedCommandSub).toBe(false);

    const invokedTokens = parseShellQuotes('pwsh -NoProfile -Command "Write-Host `n"');
    const cmdArg = invokedTokens.filter((t) => t.kind === "word")[3];
    expect(cmdArg.spans[0].hasUnescapedBacktick).toBe(false);

    // In PowerShell mode, `$((...))` is still a real subexpression (not POSIX arithmetic).
    const psArithTokens = parseShellQuotes('gh pr create --body "Val $((1 + 2))"', {
      powershell: true,
    });
    const psArithBody = psArithTokens.filter((t) => t.kind === "word")[4];
    expect(psArithBody.spans[0].hasUnescapedCommandSub).toBe(true);

    const invokedArithTokens = parseShellQuotes('pwsh -NoProfile -Command "Val $((1 + 2))"');
    const invokedArithArg = invokedArithTokens.filter((t) => t.kind === "word")[3];
    expect(invokedArithArg.spans[0].hasUnescapedCommandSub).toBe(true);
  });
});

describe("inspectToolCall (shared vectors)", () => {
  for (const tc of vectors.guardCases) {
    test(tc.name, () => {
      const verdict = inspectToolCall(tc.tool, tc.args, { env: {} });
      expect(verdict.action).toBe(tc.action);
      if (tc.action === "block") {
        expect(verdict.action === "block" ? verdict.ruleId : "").toBe(tc.ruleId);
        expect(verdict.action === "block" ? verdict.reason.length : 0).toBeGreaterThan(10);
      }
    });
  }
});

describe("buildPromptAddon & stack detection", () => {
  test("detects Go stack from go.mod", () => {
    withTempWorkspace(["go.mod"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["go"]);
      const addon = buildPromptAddon(dir);
      expect(addon).toBe(`${CANONICAL_PROMPTS.core}\n\n${CANONICAL_PROMPTS.stacks.go}`);
    });
  });

  test("detects Python stack from pyproject.toml", () => {
    withTempWorkspace(["pyproject.toml"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["python"]);
      expect(buildPromptAddon(dir)).toBe(
        `${CANONICAL_PROMPTS.core}\n\n${CANONICAL_PROMPTS.stacks.python}`,
      );
    });
  });

  test("detects Rust stack from Cargo.toml", () => {
    withTempWorkspace(["Cargo.toml"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["rust"]);
      expect(buildPromptAddon(dir)).toBe(
        `${CANONICAL_PROMPTS.core}\n\n${CANONICAL_PROMPTS.stacks.rust}`,
      );
    });
  });

  test("detects TypeScript stack from package.json", () => {
    withTempWorkspace(["package.json"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["typescript"]);
      expect(buildPromptAddon(dir)).toBe(
        `${CANONICAL_PROMPTS.core}\n\n${CANONICAL_PROMPTS.stacks.typescript}`,
      );
    });
  });

  test("detects .NET stack from *.fsproj", () => {
    withTempWorkspace(["App.fsproj"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["dotnet"]);
      expect(buildPromptAddon(dir)).toBe(
        `${CANONICAL_PROMPTS.core}\n\n${CANONICAL_PROMPTS.stacks.dotnet}`,
      );
    });
  });

  test("detects Elixir stack from mix.exs", () => {
    withTempWorkspace(["mix.exs"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["elixir"]);
      expect(buildPromptAddon(dir)).toBe(
        `${CANONICAL_PROMPTS.core}\n\n${CANONICAL_PROMPTS.stacks.elixir}`,
      );
    });
  });

  test("returns core guidance only for empty directory", () => {
    withTempWorkspace([], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual([]);
      const addon = buildPromptAddon(dir);
      expect(addon).toBe(CANONICAL_PROMPTS.core);
    });
  });
});
