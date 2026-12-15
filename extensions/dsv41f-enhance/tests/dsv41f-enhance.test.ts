import { describe, expect, test } from "bun:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildPromptAddon,
  detectWorkspaceStacks,
  inspectToolCall,
  isDsv41fModel,
  loadRules,
  parseShellQuotes,
} from "../core/index.mjs";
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

const TESTS_DIR = fileURLToPath(new URL(".", import.meta.url));
const PKG_ROOT = resolve(TESTS_DIR, "..");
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

function withTempWorkspace(files: string[], fn: (dir: string) => void): void {
  const dir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-test-"));
  try {
    for (const rel of files) {
      writeFileSync(join(dir, rel), "", "utf8");
    }
    fn(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

describe("spec budgets", () => {
  test("core prompt is <= 1536 bytes and every stack overlay is <= 500 bytes", () => {
    const rules = loadRules() as {
      prompt: {
        coreFile: string;
        maxCoreBytes: number;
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
      onTool({ toolName: "bash", input: { command: "echo hi > out.py" } }, ctx),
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
  test("non-DSv4.1F sessions have zero prompt mutation and zero tool throws", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });
    const out = { system: ["Base"] };
    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-other", model: { id: "example-model-b", providerID: "example-provider" } },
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
    const asyncDir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-oc-"));
    try {
      writeFileSync(join(asyncDir, "pyproject.toml"), "", "utf8");
      const hooks = await openCodePlugin({ worktree: asyncDir });
      const out = { system: ["Base"] };
      await hooks["experimental.chat.system.transform"](
        { sessionID: "s-ds", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
        out,
      );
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
      await expect(
        hooks["tool.execute.before"](
          { tool: "bash", sessionID: "s-unknown" },
          { args: { command: "echo hi > out.py" } },
        ),
      ).resolves.toBeUndefined();
      await expect(
        hooks["tool.execute.before"](
          { tool: "bash" },
          { args: { command: "echo hi > out.py" } },
        ),
      ).resolves.toBeUndefined();

      // session.deleted cleans up tracked session entry.
      await hooks.event({
        event: { type: "session.deleted", properties: { info: { id: "s-ds" } } },
      });
      await expect(
        hooks["tool.execute.before"](
          { tool: "bash", sessionID: "s-ds" },
          { args: { command: "echo hi > out.py" } },
        ),
      ).resolves.toBeUndefined();
    } finally {
      rmSync(asyncDir, { recursive: true, force: true });
    }
  });

  test("never evicts active or in-flight sessions when >256 other sessions pass through, and prunes idle ones", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });
    const out = { system: ["Base"] };

    // Register an active long-lived DSv4.1F session and start an in-flight tool call on it.
    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-active", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
      out,
    );
    await hooks["tool.execute.before"](
      { tool: "bash", sessionID: "s-active" },
      { args: { command: "pytest" } },
    );

    // Churn 300 other sessions (all transitioning to idle) to exceed MAX_IDLE_SESSIONS (256).
    for (let i = 0; i < 300; i += 1) {
      const sid = `s-churn-${i}`;
      await hooks["experimental.chat.system.transform"](
        { sessionID: sid, model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
        { system: ["Base"] },
      );
      await hooks.event({
        event: { type: "session.idle", properties: { sessionID: sid } },
      });
    }

    // Active/in-flight session MUST still be tracked and guarded.
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-active" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);

    // Oldest idle churned session was pruned once idle count exceeded 256.
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-churn-0" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();

    // Finish the in-flight call and end the active session via session.ended -> cleaned up.
    await hooks["tool.execute.after"]({ tool: "bash", sessionID: "s-active" });
    await hooks.event({
      event: { type: "session.ended", properties: { sessionID: "s-active" } },
    });
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-active" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();
  });

  test("marks a session idle on session.idle or session.status:idle even if tool.execute.after never fires", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-failed-tool-a", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
      { system: ["Base"] },
    );
    // Start a tool call that throws/cancels so OpenCode V1 skips tool.execute.after.
    await hooks["tool.execute.before"](
      { tool: "bash", sessionID: "s-failed-tool-a" },
      { args: { command: "pytest" } },
    );
    await hooks.event({
      event: { type: "session.idle", properties: { sessionID: "s-failed-tool-a" } },
    });

    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-failed-tool-b", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
      { system: ["Base"] },
    );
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
    for (let i = 0; i < 270; i += 1) {
      const sid = `s-idle-a-${i}`;
      await hooks["experimental.chat.system.transform"](
        { sessionID: sid, model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
        { system: ["Base"] },
      );
      await hooks.event({
        event: { type: "session.idle", properties: { sessionID: sid } },
      });
    }

    // Both failed-tool sessions transitioned to idle and must be evicted (no permanent leak).
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-failed-tool-a" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-failed-tool-b" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();
  });

  test("does not promote an idle session back to active on session.updated metadata events", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-renamed-idle", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
      { system: ["Base"] },
    );
    await hooks.event({
      event: { type: "session.idle", properties: { sessionID: "s-renamed-idle" } },
    });
    // Metadata edit (e.g. session rename) on an idle session must not mark it active.
    await hooks.event({
      event: { type: "session.updated", properties: { info: { id: "s-renamed-idle" } } },
    });

    for (let i = 0; i < 260; i += 1) {
      const sid = `s-idle-upd-${i}`;
      await hooks["experimental.chat.system.transform"](
        { sessionID: sid, model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
        { system: ["Base"] },
      );
      await hooks.event({
        event: { type: "session.idle", properties: { sessionID: sid } },
      });
    }

    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-renamed-idle" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();
  });

  test("clears idle state and refreshes recency when an idle session transitions back to busy", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    // Register s-resumed first, then mark it idle.
    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-resumed", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
      { system: ["Base"] },
    );
    await hooks.event({
      event: { type: "session.idle", properties: { sessionID: "s-resumed" } },
    });

    // Register s-truly-idle next and mark it idle too.
    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-truly-idle", model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
      { system: ["Base"] },
    );
    await hooks.event({
      event: { type: "session.idle", properties: { sessionID: "s-truly-idle" } },
    });

    // Transition s-resumed back to busy via session.status.
    await hooks.event({
      event: {
        type: "session.status",
        properties: { sessionID: "s-resumed", status: { type: "busy" } },
      },
    });

    // Churn 260 idle sessions so cap (256) evicts oldest truly idle sessions.
    for (let i = 0; i < 260; i += 1) {
      const sid = `s-idle-b-${i}`;
      await hooks["experimental.chat.system.transform"](
        { sessionID: sid, model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
        { system: ["Base"] },
      );
      await hooks.event({
        event: { type: "session.idle", properties: { sessionID: sid } },
      });
    }

    // s-truly-idle was evicted, while s-resumed (busy) MUST remain tracked and guarded.
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-truly-idle" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-resumed" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);
  });

  test("does not evict busy sessions when >1024 active sessions exist while pruning idle sessions to <=256", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });

    // Register 1030 active/busy sessions (> 1024).
    for (let i = 0; i < 1030; i += 1) {
      await hooks["experimental.chat.system.transform"](
        {
          sessionID: `s-busy-${i}`,
          model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        },
        { system: ["Base"] },
      );
    }

    // Also churn 260 idle sessions to confirm idle pruning still caps idle sessions at <= 256.
    for (let i = 0; i < 260; i += 1) {
      const sid = `s-idle-cap-${i}`;
      await hooks["experimental.chat.system.transform"](
        { sessionID: sid, model: { id: "deepseek-v4.1-flash", providerID: "deepseek" } },
        { system: ["Base"] },
      );
      await hooks.event({
        event: { type: "session.idle", properties: { sessionID: sid } },
      });
    }

    // The earliest busy session MUST still be tracked and guarded.
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-busy-0" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);

    // Oldest idle session beyond MAX_IDLE_SESSIONS (256) was pruned; recent idle sessions remain.
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-idle-cap-0" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).resolves.toBeUndefined();
    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-idle-cap-259" },
        { args: { command: "echo hi > out.py" } },
      ),
    ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);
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

    return { ctx, sessionHooks, toolHooks, disposed, pushEvent, getSubscribedTypes: () => subscribedTypes };
  }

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
    const dir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-ocv2-"));
    try {
      writeFileSync(join(dir, "pyproject.toml"), "", "utf8");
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
      await contextHook({ sessionID: "ses-other", model: { id: "example-model-b", providerID: "example-provider" }, system: otherSystem });
      expect(otherSystem).toHaveLength(1);
      await expect(toolHook({ tool: "shell", sessionID: "ses-other", input: { command: "echo hi > a.py" } })).resolves.toBeUndefined();
      const dsSystem = [{ type: "text" as const, text: "Base prompt" }];
      await contextHook({ sessionID: "ses-ds", model: { id: "deepseek-v4.1-flash", providerID: "opendesign" }, system: dsSystem });
      expect(dsSystem).toHaveLength(2);
      expect(dsSystem[1]).toEqual({ type: "text", text: buildPromptAddon(dir) });
      await contextHook({ sessionID: "ses-ds", model: { id: "deepseek-v4.1-flash", providerID: "opendesign" }, system: dsSystem });
      expect(dsSystem).toHaveLength(2);
      await expect(toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: `gh pr create --body "Fix \`bug\`"` } })).rejects.toThrow(/\[dsv41f-enhance:L34\]/);
      await expect(toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: "pytest" } })).resolves.toBeUndefined();
      await host.pushEvent({ type: "session.deleted", data: { sessionID: "ses-ds" } });
      await expect(toolHook({ tool: "shell", sessionID: "ses-ds", input: { command: "echo hi > out.py" } })).resolves.toBeUndefined();
      await dispose();
      expect(host.disposed).toEqual(["session:context", "tool:execute.before"]);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("V2 setup falls back to ctx.session.get on hot-reloaded sessions and degrades on non-server context", async () => {
    const noopDispose = await openCodeDefaultPlugin.setup({});
    await expect(noopDispose()).resolves.toBeUndefined();

    const host = createFakeV2Host({
      directory: PKG_ROOT,
      sessionRecords: {
        "ses-reloaded": {
          id: "ses-reloaded",
          model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        },
      },
    });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const toolHook = host.toolHooks.get("execute.before")!;
    await expect(
      toolHook({ tool: "shell", sessionID: "ses-reloaded", input: { command: "echo hi > out.py" } }),
    ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);
    await dispose();
  });

  test("V2 isolates activeRequestModel from mid-turn session.model.selected switches (DS -> non-DS and non-DS -> DS)", async () => {
    const host = createFakeV2Host({ directory: PKG_ROOT });
    const dispose = await openCodeDefaultPlugin.setup(host.ctx);
    const contextHook = host.sessionHooks.get("context")!;
    const toolHook = host.toolHooks.get("execute.before")!;

    try {
      // Case 1: Active DSv4.1F turn -> mid-turn session.model.selected switches to non-DS ->
      // in-flight tool call MUST still be guarded by DSv4.1F.
      const dsSystem = [{ type: "text" as const, text: "Base" }];
      await contextHook({
        sessionID: "ses-ds-mid",
        model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        system: dsSystem,
      });
      await host.pushEvent({
        type: "session.step.started",
        data: {
          sessionID: "ses-ds-mid",
          model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        },
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: {
          sessionID: "ses-ds-mid",
          model: { id: "example-model-b", providerID: "example-provider" },
        },
      });
      await expect(
        toolHook({
          tool: "shell",
          sessionID: "ses-ds-mid",
          input: { command: "echo hi > out.py" },
        }),
      ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);

      // Once the step/turn completes, activeRequestModel clears and the newly selected non-DS model takes effect.
      await host.pushEvent({
        type: "session.step.ended",
        data: { sessionID: "ses-ds-mid" },
      });
      await host.pushEvent({
        type: "session.execution.succeeded",
        data: { sessionID: "ses-ds-mid" },
      });
      // Even before the next context hook fires, fallback uses selectedModel (now non-DS).
      await expect(
        toolHook({
          tool: "shell",
          sessionID: "ses-ds-mid",
          input: { command: "echo hi > out.py" },
        }),
      ).resolves.toBeUndefined();
      // Next turn's context hook also runs cleanly under the newly selected non-DS model.
      const nextSystem = [{ type: "text" as const, text: "Base" }];
      await contextHook({
        sessionID: "ses-ds-mid",
        model: { id: "example-model-b", providerID: "example-provider" },
        system: nextSystem,
      });
      expect(nextSystem).toHaveLength(1);
      await expect(
        toolHook({
          tool: "shell",
          sessionID: "ses-ds-mid",
          input: { command: "echo hi > out.py" },
        }),
      ).resolves.toBeUndefined();

      // Case 2: Active non-DS turn -> mid-turn session.model.selected switches to DSv4.1F ->
      // in-flight tool call MUST NOT be falsely blocked.
      const nonDsSystem = [{ type: "text" as const, text: "Base" }];
      await contextHook({
        sessionID: "ses-nonds-mid",
        model: { id: "example-model-b", providerID: "example-provider" },
        system: nonDsSystem,
      });
      await host.pushEvent({
        type: "session.step.started",
        data: {
          sessionID: "ses-nonds-mid",
          model: { id: "example-model-b", providerID: "example-provider" },
        },
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: {
          sessionID: "ses-nonds-mid",
          model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        },
      });
      await expect(
        toolHook({
          tool: "shell",
          sessionID: "ses-nonds-mid",
          input: { command: "echo hi > out.py" },
        }),
      ).resolves.toBeUndefined();

      // Once the non-DS turn errors/aborts/completes, activeRequestModel clears and
      // the newly selected DSv4.1F model is picked up cleanly.
      await host.pushEvent({
        type: "session.execution.interrupted",
        data: { sessionID: "ses-nonds-mid" },
      });
      await expect(
        toolHook({
          tool: "shell",
          sessionID: "ses-nonds-mid",
          input: { command: "echo hi > out.py" },
        }),
      ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);

      // Next turn with DSv4.1F injects addon and guards tool calls.
      const nextDsSystem = [{ type: "text" as const, text: "Base" }];
      await contextHook({
        sessionID: "ses-nonds-mid",
        model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        system: nextDsSystem,
      });
      expect(nextDsSystem).toHaveLength(2);
      await expect(
        toolHook({
          tool: "shell",
          sessionID: "ses-nonds-mid",
          input: { command: "echo hi > out.py" },
        }),
      ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);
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
        model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        system: [{ type: "text" as const, text: "Base" }],
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: {
          sessionID: "ses-step-fail",
          model: { id: "example-model-b", providerID: "example-provider" },
        },
      });
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-step-fail", input: { command: "echo hi > out.py" } }),
      ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);
      await host.pushEvent({
        type: "session.step.failed",
        data: { sessionID: "ses-step-fail" },
      });
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-step-fail", input: { command: "echo hi > out.py" } }),
      ).resolves.toBeUndefined();

      // session.execution.failed clears activeRequestModel so selectedModel takes over.
      await contextHook({
        sessionID: "ses-exec-fail",
        model: { id: "example-model-b", providerID: "example-provider" },
        system: [{ type: "text" as const, text: "Base" }],
      });
      await host.pushEvent({
        type: "session.model.selected",
        data: {
          sessionID: "ses-exec-fail",
          model: { id: "deepseek-v4.1-flash", providerID: "deepseek" },
        },
      });
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-exec-fail", input: { command: "echo hi > out.py" } }),
      ).resolves.toBeUndefined();
      await host.pushEvent({
        type: "session.execution.failed",
        data: { sessionID: "ses-exec-fail" },
      });
      await expect(
        toolHook({ tool: "shell", sessionID: "ses-exec-fail", input: { command: "echo hi > out.py" } }),
      ).rejects.toThrow(/\[dsv41f-enhance:L27\]/);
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

    const asyncDir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-dsh-"));
    try {
      writeFileSync(join(asyncDir, "Cargo.toml"), "", "utf8");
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
    } finally {
      rmSync(asyncDir, { recursive: true, force: true });
    }
  });
});
