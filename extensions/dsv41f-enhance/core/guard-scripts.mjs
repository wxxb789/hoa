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
  uv: ["build"],
  dotnet: ["test", "build", "run", "publish", "restore"],
  mix: ["test", "compile", "check", "credo", "dialyzer"],
};
const PYTHON_TEST_MODULES = new Set(["pytest", "unittest"]);
export const PYTHON_RUNNERS = new Set(["python", "python3", "py"]);
const JS_REGEX_PREFIX_KEYWORDS = new Set([
  "return",
  "throw",
  "case",
  "in",
  "instanceof",
  "typeof",
  "void",
  "delete",
  "new",
  "do",
  "else",
  "yield",
  "await",
  "of",
]);
const JS_REGEX_PREFIX_CHARS = new Set([
  "(",
  "[",
  "{",
  ":",
  ";",
  ",",
  "=",
  "!",
  "?",
  "&",
  "|",
  "+",
  "-",
  "*",
  "~",
  "%",
  "^",
  "<",
  ">",
  "/",
]);
const JS_WHITESPACE_CHARS = new Set([
  "\t",
  "\v",
  "\f",
  " ",
  "\u00a0",
  "\ufeff",
  "\r",
  "\n",
  "\u2028",
  "\u2029",
  "\u1680",
  "\u2000",
  "\u2001",
  "\u2002",
  "\u2003",
  "\u2004",
  "\u2005",
  "\u2006",
  "\u2007",
  "\u2008",
  "\u2009",
  "\u200a",
  "\u202f",
  "\u205f",
  "\u3000",
]);

/**
 * Return true when `ch` is an ECMAScript WhiteSpace or LineTerminator code unit.
 *
 * @param {string} ch
 * @returns {boolean}
 */
function isJsWhitespace(ch) {
  return JS_WHITESPACE_CHARS.has(ch);
}

/**
 * Detect whether the quote at `quoteIdx` in Python source is preceded by an
 * f-string prefix (`f`, `rf`, `fr`, case-insensitive) that is not part of a
 * longer identifier.
 *
 * @param {string} code
 * @param {number} quoteIdx
 * @returns {boolean}
 */
function isPythonFStringPrefix(code, quoteIdx) {
  let start = quoteIdx;
  while (start > 0 && /[A-Za-z]/.test(code[start - 1])) {
    start -= 1;
  }
  if (start === quoteIdx) {
    return false;
  }
  if (start > 0 && /[0-9_]/.test(code[start - 1])) {
    return false;
  }
  const prefix = code.slice(start, quoteIdx).toLowerCase();
  return prefix === "f" || prefix === "rf" || prefix === "fr";
}

/**
 * Return true when a `/` at `slashIdx` starts a JS regex literal rather than a
 * division operator, based on the last significant character or keyword before it.
 *
 * @param {string} code
 * @param {number} slashIdx
 * @param {number} segmentStart
 * @returns {boolean}
 */
function isJsRegexStart(code, slashIdx, segmentStart) {
  let j = slashIdx - 1;
  while (j >= segmentStart && isJsWhitespace(code[j])) {
    j -= 1;
  }
  if (j < segmentStart) {
    return true;
  }
  const prev = code[j];
  if ((prev === "+" || prev === "-") && j > segmentStart && code[j - 1] === prev) {
    return false;
  }
  if (JS_REGEX_PREFIX_CHARS.has(prev)) {
    return true;
  }
  if (/[A-Za-z0-9_$]/.test(prev)) {
    let k = j;
    while (k > segmentStart && /[A-Za-z0-9_$]/.test(code[k - 1])) {
      k -= 1;
    }
    return JS_REGEX_PREFIX_KEYWORDS.has(code.slice(k, j + 1));
  }
  return false;
}

/**
 * Advance past a JS regex literal starting at `startIdx` (`code[startIdx] === '/'`).
 * Returns the index immediately after the closing `/` (and trailing flag letters),
 * or `-1` if no closing `/` is found before an unescaped newline/EOF.
 *
 * @param {string} code
 * @param {number} startIdx
 * @returns {number}
 */
function skipJsRegexLiteral(code, startIdx) {
  const len = code.length;
  let i = startIdx + 1;
  let inCharClass = false;
  while (i < len) {
    const c = code[i];
    if (c === "\n" || c === "\r") {
      return -1;
    }
    if (c === "\\" && i + 1 < len) {
      if (code[i + 1] === "\n" || code[i + 1] === "\r") {
        return -1;
      }
      i += 2;
      continue;
    }
    if (c === "[") {
      inCharClass = true;
      i += 1;
      continue;
    }
    if (c === "]" && inCharClass) {
      inCharClass = false;
      i += 1;
      continue;
    }
    if (c === "/" && !inCharClass) {
      i += 1;
      while (i < len && /[A-Za-z]/.test(code[i])) {
        i += 1;
      }
      return i;
    }
    i += 1;
  }
  return -1;
}

/**
 * Scan a Python f-string format specification starting right after the top-level `:`.
 * Literal format-spec text stays masked, while nested `{...}` replacement fields are
 * recursively scanned as executable code.
 *
 * @param {string} code
 * @param {Uint8Array} mask
 * @param {number} startIdx
 * @returns {number}
 */
function scanPythonFStringFormatSpec(code, mask, startIdx) {
  const len = code.length;
  let i = startIdx;
  while (i < len) {
    const c = code[i];
    if (c === "{") {
      i = scanExecutableSegment(code, mask, i + 1, true, true);
      continue;
    }
    if (c === "}") {
      return i + 1;
    }
    i += 1;
  }
  return i;
}

/**
 * Mark executable code indices inside `code` starting at `startIdx`, stopping when
 * `stopOnCloseBrace` is true and a matching `}` is consumed.
 *
 * @param {string} code
 * @param {Uint8Array} mask
 * @param {number} startIdx
 * @param {boolean} isPython
 * @param {boolean} stopOnCloseBrace
 * @returns {number}
 */
function scanExecutableSegment(code, mask, startIdx, isPython, stopOnCloseBrace) {
  const len = code.length;
  let i = startIdx;
  let braceDepth = 0;
  let groupDepth = 0;
  let sawTopLevelLambda = false;

  while (i < len) {
    const ch = code[i];

    if (stopOnCloseBrace) {
      if (ch === "{") {
        braceDepth += 1;
        mask[i] = 1;
        i += 1;
        continue;
      }
      if (ch === "}") {
        if (braceDepth === 0) {
          return i + 1;
        }
        braceDepth -= 1;
        mask[i] = 1;
        i += 1;
        continue;
      }
      if (isPython) {
        if (ch === "(" || ch === "[") {
          groupDepth += 1;
        } else if ((ch === ")" || ch === "]") && groupDepth > 0) {
          groupDepth -= 1;
        } else if (
          braceDepth === 0 &&
          groupDepth === 0 &&
          ch === "l" &&
          code.slice(i, i + 6) === "lambda" &&
          (i === startIdx || !/[A-Za-z0-9_]/.test(code[i - 1])) &&
          (i + 6 >= len || !/[A-Za-z0-9_]/.test(code[i + 6]))
        ) {
          sawTopLevelLambda = true;
        } else if (
          ch === ":" &&
          braceDepth === 0 &&
          groupDepth === 0
        ) {
          if (sawTopLevelLambda) {
            sawTopLevelLambda = false;
          } else {
            return scanPythonFStringFormatSpec(code, mask, i + 1);
          }
        }
      }
    }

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
    if (!isPython && ch === "/" && isJsRegexStart(code, i, startIdx)) {
      const afterRegex = skipJsRegexLiteral(code, i);
      if (afterRegex !== -1) {
        i = afterRegex;
        continue;
      }
    }

    if (
      isPython &&
      (ch === "'" || ch === '"') &&
      i + 2 < len &&
      code[i + 1] === ch &&
      code[i + 2] === ch
    ) {
      const q = ch;
      const isFString = isPythonFStringPrefix(code, i);
      const isRaw =
        isFString &&
        i > 0 &&
        (code[i - 1].toLowerCase() === "r" || (i > 1 && code[i - 2].toLowerCase() === "r"));
      i += 3;
      while (i < len) {
        if (isFString && !isRaw && code[i] === "\\" && i + 2 < len && code[i + 1] === "N" && code[i + 2] === "{") {
          i += 3;
          while (i < len && code[i] !== "}") i += 1;
          if (i < len) i += 1;
          continue;
        }
        if (
          code[i] === "\\" &&
          i + 1 < len &&
          (!isFString
            ? true
            : isRaw
              ? code[i + 1] === q || code[i + 1] === "\\"
              : code[i + 1] !== "{" && code[i + 1] !== "}")
        ) {
          i += 2;
          continue;
        }
        if (isFString && code[i] === "{") {
          if (i + 1 < len && code[i + 1] === "{") {
            i += 2;
            continue;
          }
          i = scanExecutableSegment(code, mask, i + 1, true, true);
          continue;
        }
        if (isFString && code[i] === "}" && i + 1 < len && code[i + 1] === "}") {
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
      const isTemplate = !isPython && q === "`";
      const isFString = isPython && isPythonFStringPrefix(code, i);
      const isRaw =
        isFString &&
        i > 0 &&
        (code[i - 1].toLowerCase() === "r" || (i > 1 && code[i - 2].toLowerCase() === "r"));
      i += 1;
      while (i < len) {
        if (isFString && !isRaw && code[i] === "\\" && i + 2 < len && code[i + 1] === "N" && code[i + 2] === "{") {
          i += 3;
          while (i < len && code[i] !== "}") i += 1;
          if (i < len) i += 1;
          continue;
        }
        if (
          code[i] === "\\" &&
          i + 1 < len &&
          (!isFString
            ? true
            : isRaw
              ? code[i + 1] === q || code[i + 1] === "\\"
              : code[i + 1] !== "{" && code[i + 1] !== "}")
        ) {
          i += 2;
          continue;
        }
        if (isTemplate && code[i] === "$" && i + 1 < len && code[i + 1] === "{") {
          i = scanExecutableSegment(code, mask, i + 2, false, true);
          continue;
        }
        if (isFString && code[i] === "{") {
          if (i + 1 < len && code[i + 1] === "{") {
            i += 2;
            continue;
          }
          i = scanExecutableSegment(code, mask, i + 1, true, true);
          continue;
        }
        if (isFString && code[i] === "}" && i + 1 < len && code[i + 1] === "}") {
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

  return i;
}

/**
 * Build a boolean mask marking indices in `code` that lie outside string literals
 * and comments (`#`, `//`, `/* ... * /`), while keeping executable interpolation
 * expressions inside JS template literals (`${...}`) and Python f-strings (`{...}`)
 * unmasked so L27 cannot be bypassed via interpolated write calls.
 *
 * @param {string} code
 * @param {boolean} isPython
 * @returns {Uint8Array}
 */
function buildExecutableCodeMask(code, isPython) {
  const mask = new Uint8Array(code.length);
  scanExecutableSegment(code, mask, 0, isPython, false);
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
