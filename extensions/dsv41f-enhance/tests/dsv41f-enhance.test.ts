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
import openCodePlugin from "../adapters/opencode.ts";
import * as dshPlugin from "../adapters/dsh.mjs";

const TESTS_DIR = fileURLToPath(new URL(".", import.meta.url));
const PKG_ROOT = resolve(TESTS_DIR, "..");
const vectors = JSON.parse(readFileSync(join(TESTS_DIR, "vectors.json"), "utf8"));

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
      expect(addon).toContain("DeepSeek V4.1 Flash Execution Guardrails");
      expect(addon).toContain("Go Stack Notes");
      expect(addon).not.toContain("Python Stack Notes");
    });
  });

  test("detects Python stack from pyproject.toml", () => {
    withTempWorkspace(["pyproject.toml"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["python"]);
      expect(buildPromptAddon(dir)).toContain("Python Stack Notes");
    });
  });

  test("detects Rust stack from Cargo.toml", () => {
    withTempWorkspace(["Cargo.toml"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["rust"]);
      expect(buildPromptAddon(dir)).toContain("Rust Stack Notes");
    });
  });

  test("detects TypeScript stack from package.json", () => {
    withTempWorkspace(["package.json"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["typescript"]);
      expect(buildPromptAddon(dir)).toContain("TypeScript/JavaScript Stack Notes");
    });
  });

  test("detects .NET stack from *.fsproj", () => {
    withTempWorkspace(["App.fsproj"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["dotnet"]);
      expect(buildPromptAddon(dir)).toContain(".NET Stack Notes");
    });
  });

  test("detects Elixir stack from mix.exs", () => {
    withTempWorkspace(["mix.exs"], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual(["elixir"]);
      expect(buildPromptAddon(dir)).toContain("Elixir Stack Notes");
    });
  });

  test("returns core guidance only for empty directory", () => {
    withTempWorkspace([], (dir) => {
      expect(detectWorkspaceStacks(dir)).toEqual([]);
      const addon = buildPromptAddon(dir);
      expect(addon).toContain("DeepSeek V4.1 Flash Execution Guardrails");
      expect(addon).not.toContain("Stack Notes");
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
      model: { id: "claude-opus-5-5", provider: "anthropic" },
      cwd: PKG_ROOT,
    };
    expect(onStart({ systemPrompt: "Base prompt" }, ctx)).toBeUndefined();
    expect(
      onTool({ toolName: "bash", input: { command: "echo hi > out.py" } }, ctx),
    ).toBeUndefined();
  });

  test("DSv4.1F models (object and string forms) receive prompt addon and tool blocks", () => {
    const { onStart, onTool } = setupPiHarness();
    withTempWorkspace(["go.mod"], (dir) => {
      const ctxObj: PiHookContext = {
        model: { id: "deepseek-v4.1-flash-fast", provider: "deepseek" },
        cwd: dir,
      };
      const startRes = onStart({ systemPrompt: "Base prompt" }, ctxObj);
      expect(startRes?.systemPrompt).toContain("Base prompt");
      expect(startRes?.systemPrompt).toContain("DeepSeek V4.1 Flash Execution Guardrails");
      expect(startRes?.systemPrompt).toContain("Go Stack Notes");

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
});

describe("adapter contract: opencode", () => {
  test("non-DSv4.1F sessions have zero prompt mutation and zero tool throws", async () => {
    const hooks = await openCodePlugin({ directory: PKG_ROOT });
    const out = { system: ["Base"] };
    await hooks["experimental.chat.system.transform"](
      { sessionID: "s-gemini", model: { id: "gemini-4-neon", providerID: "google" } },
      out,
    );
    expect(out.system).toEqual(["Base"]);

    await expect(
      hooks["tool.execute.before"](
        { tool: "bash", sessionID: "s-gemini" },
        { args: { command: "cat <<EOF > a.py\nx\nEOF" } },
      ),
    ).resolves.toBeUndefined();
  });

  test("DSv4.1F sessions inject prompt addon and throw descriptive error on violation", async () => {
    let dir = "";
    withTempWorkspace(["pyproject.toml"], (tmp) => {
      dir = tmp;
    });
    // Recreate temp dir for async test lifecycle.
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
      expect(out.system[1]).toContain("Python Stack Notes");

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
    } finally {
      rmSync(asyncDir, { recursive: true, force: true });
      void dir;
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
      variables: { provider: "openai", model: "gpt-6.2-sol" },
    };
    const res = await assemble(baseAssembly, { scope: "agent-1" }, async () => baseAssembly);
    expect(res.sections).toHaveLength(1);

    const decision = await preExec(
      { name: "bash", arguments: { command: "echo x > foo.py" }, scope: "agent-1" },
      async () => ({ kind: "allow" }),
    );
    expect(decision).toEqual({ kind: "allow" });
  });

  test("DSv4.1F model appends prompt section and denies violating shell calls", async () => {
    const handlers = setupDshHarness();
    const assemble = handlers.get("system-prompt/assemble")!;
    const preExec = handlers.get("tools/pre-execute")!;
    const agentObj = { id: "agent-ds" };

    const asyncDir = mkdtempSync(join(tmpdir(), "hoa-dsv41f-dsh-"));
    try {
      writeFileSync(join(asyncDir, "Cargo.toml"), "", "utf8");
      const baseAssembly = {
        sections: [{ name: "core", text: "Hello" }],
        contexts: [],
        tools: [],
        variables: { provider: "deepseek", model: "deepseek-v4.1-flash-eco", cwd: asyncDir },
      };
      const res = await assemble(baseAssembly, { scope: agentObj }, async () => baseAssembly);
      expect(res.sections).toHaveLength(2);
      expect(res.sections[1].name).toBe("hoa:dsv41f-enhance");
      expect(res.sections[1].text).toContain("Rust Stack Notes");

      const denied = await preExec(
        { name: "bash", arguments: { command: "cat /tmp/secret.log" }, agent: agentObj },
        async () => ({ kind: "allow" }),
      );
      expect(denied.kind).toBe("deny");
      expect(denied.reason).toContain("/tmp/");

      const allowed = await preExec(
        { name: "bash", arguments: { command: "cargo test" }, agent: agentObj },
        async () => ({ kind: "allow" }),
      );
      expect(allowed).toEqual({ kind: "allow" });
    } finally {
      rmSync(asyncDir, { recursive: true, force: true });
    }
  });
});
