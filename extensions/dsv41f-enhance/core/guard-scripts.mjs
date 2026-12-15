/**
 * Inline script analysis (executable-code mask & write-call detection) and
 * build/test producer classification for core/guard.mjs.
 */

export const DEFAULT_BUILD_TEST_SUBCOMMANDS = {
  go: ["test", "build", "vet", "run", "generate"],
  cargo: ["test", "build", "check", "clippy", "bench", "run", "doc"],
  npm: ["test", "t", "run", "build", "ci"],
  pnpm: ["test", "run", "build", "exec"],
  yarn: ["test", "run", "build"],
  bun: ["test", "run", "build"],
  dotnet: ["test", "build", "run", "publish", "restore"],
  mix: ["test", "compile", "check", "credo", "dialyzer"],
};
const PYTHON_TEST_MODULES = new Set(["pytest", "unittest"]);
export const PYTHON_RUNNERS = new Set(["python", "python3", "py"]);

/**
 * Build a boolean mask marking indices in `code` that lie outside string literals
 * and comments (`#`, `//`, `/* ... * /`), so plain stdout printing of strings
 * mentioning write APIs does not false-positive L27.
 *
 * @param {string} code
 * @param {boolean} isPython
 * @returns {Uint8Array}
 */
function buildExecutableCodeMask(code, isPython) {
  const len = code.length;
  const mask = new Uint8Array(len);
  let i = 0;

  while (i < len) {
    const ch = code[i];

    if (isPython && ch === "#") {
      while (i < len && code[i] !== "\n") i += 1;
      continue;
    }
    if (!isPython && ch === "/" && i + 1 < len && code[i + 1] === "/") {
      i += 2;
      while (i < len && code[i] !== "\n") i += 1;
      continue;
    }
    if (!isPython && ch === "/" && i + 1 < len && code[i + 1] === "*") {
      i += 2;
      while (i + 1 < len && !(code[i] === "*" && code[i + 1] === "/")) i += 1;
      i = Math.min(len, i + 2);
      continue;
    }

    if (
      isPython &&
      (ch === "'" || ch === '"') &&
      i + 2 < len &&
      code[i + 1] === ch &&
      code[i + 2] === ch
    ) {
      const q = ch;
      i += 3;
      while (i < len) {
        if (code[i] === "\\" && i + 1 < len) {
          i += 2;
          continue;
        }
        if (i + 2 < len && code[i] === q && code[i + 1] === q && code[i + 2] === q) {
          i += 3;
          break;
        }
        i += 1;
      }
      continue;
    }

    if (ch === "'" || ch === '"' || (!isPython && ch === "`")) {
      const q = ch;
      i += 1;
      while (i < len) {
        if (code[i] === "\\" && i + 1 < len) {
          i += 2;
          continue;
        }
        if (code[i] === q) {
          i += 1;
          break;
        }
        i += 1;
      }
      continue;
    }

    mask[i] = 1;
    i += 1;
  }

  return mask;
}

/**
 * Test whether any script write regex matches starting at an executable code index
 * (not inside a string literal or comment).
 *
 * @param {string} code
 * @param {RegExp[]} patterns
 * @param {boolean} isPython
 * @returns {boolean}
 */
export function hasExecutableWriteCall(code, patterns, isPython) {
  const mask = buildExecutableCodeMask(code, isPython);
  for (const baseRe of patterns) {
    const flags = baseRe.flags.includes("g") ? baseRe.flags : `${baseRe.flags}g`;
    const re = new RegExp(baseRe.source, flags);
    let match;
    while ((match = re.exec(code)) !== null) {
      if (mask[match.index] === 1) {
        return true;
      }
      if (match[0].length === 0) {
        re.lastIndex += 1;
      }
    }
  }
  return false;
}

/**
 * Check whether a pipeline producer stage is a build/test/lint command whose exit
 * code would be masked by piping into `tail` or `head`.
 *
 * @param {{ cmdName: string, subcommand: string, argStart: number, words: Array<{ value: string }>, hasStderrToStdout: boolean }} stage
 * @param {Set<string>} buildTestCmds
 * @param {Record<string, string[]>} buildTestSubcmds
 * @returns {boolean}
 */
export function isBuildTestProducer(stage, buildTestCmds, buildTestSubcmds) {
  if (stage.hasStderrToStdout) {
    return true;
  }
  if (buildTestCmds.has(stage.cmdName)) {
    return true;
  }
  const trackedSubs = buildTestSubcmds[stage.cmdName];
  if (Array.isArray(trackedSubs) && stage.subcommand && trackedSubs.includes(stage.subcommand)) {
    return true;
  }
  if (PYTHON_RUNNERS.has(stage.cmdName)) {
    for (let idx = stage.argStart; idx < stage.words.length; idx += 1) {
      const val = stage.words[idx].value;
      if (val === "-m" && idx + 1 < stage.words.length) {
        const mod = stage.words[idx + 1].value.toLowerCase();
        if (PYTHON_TEST_MODULES.has(mod)) {
          return true;
        }
      }
    }
  }
  if (stage.cmdName === "node") {
    for (let idx = stage.argStart; idx < stage.words.length; idx += 1) {
      if (stage.words[idx].value === "--test") {
        return true;
      }
    }
  }
  return false;
}
