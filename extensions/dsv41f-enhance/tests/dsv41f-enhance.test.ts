import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import {
  buildPromptAddon,
  detectWorkspaceStacks,
  inspectToolCall,
  isDsv41fModel,
  loadRules,
  parseShellQuotes,
} from "../core/index.mjs";
import { PKG_ROOT, TESTS_DIR, withTempWorkspace } from "./helpers.ts";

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
