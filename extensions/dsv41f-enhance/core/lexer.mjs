const START_OPERATORS = [
  "2>&1",
  "1>&2",
  ">&2",
  ">&1",
  ">&-",
  "<&-",
  "1>>",
  "2>>",
  "<<-",
  "<<<",
  "&>>",
  "&&",
  "||",
  ">>",
  "<<",
  "&>",
  ">&",
  "1>",
  "2>",
  "|",
  ";",
  "&",
  ">",
  "<",
  "\n",
];

const WORD_STOP_CHARS = new Set([" ", "\t", "\r", "\n", "|", ";", "&", ">", "<"]);
const STAGE_BOUNDARY_OPS = new Set(["|", ";", "&&", "||", "&", "\n"]);
const WRAPPER_COMMANDS = new Set(["env", "sudo", "command", "nohup", "time", "nice"]);
const POWERSHELL_COMMANDS = new Set(["pwsh", "powershell"]);
const ENV_ASSIGN_RE = /^[A-Za-z_][A-Za-z0-9_]*=/;

/**
 * Normalize an executable word to its lowercase basename without `.exe`.
 *
 * @param {string} raw
 * @returns {string}
 */
function commandBasename(raw) {
  const normalized = raw.replace(/\\/g, "/");
  const base = normalized.slice(normalized.lastIndexOf("/") + 1).toLowerCase();
  return base.endsWith(".exe") ? base.slice(0, -4) : base;
}

/**
 * Match a shell operator at position `pos` (only called at token boundaries).
 *
 * @param {string} input
 * @param {number} pos
 * @returns {string | null}
 */
function matchOperator(input, pos) {
  for (const op of START_OPERATORS) {
    if (input.startsWith(op, pos)) {
      return op;
    }
  }
  return null;
}

/**
 * Quote-aware POSIX-like shell lexer / state machine.
 *
 * Tracks unquoted, single-quoted, and double-quoted spans within every word
 * token, accurately handling backslash escaping inside double quotes (including
 * escaped backslashes before backticks or `$(...)`), POSIX arithmetic expansion
 * `$((...))`, PowerShell backtick-escape mode, line continuations, and binding
 * heredoc bodies to the stage that declared `<<DELIM`.
 *
 * @param {string} command
 * @param {{ powershell?: boolean }} [opts]
 * @returns {Array<{
 *   kind: "word" | "operator" | "heredoc",
 *   text: string,
 *   value: string,
 *   start: number,
 *   end: number,
 *   spans: Array<{
 *     quote: "none" | "single" | "double",
 *     raw: string,
 *     value: string,
 *     start: number,
 *     end: number,
 *     hasUnescapedBacktick: boolean,
 *     hasUnescapedCommandSub: boolean
 *   }>
 * }>}
 */
export function parseShellQuotes(command, opts = {}) {
  if (typeof command !== "string" || command.length === 0) {
    return [];
  }

  const forcePowerShell = Boolean(opts?.powershell);
  const len = command.length;
  const tokens = [];
  /** @type {Array<{ delim: string, stripTabs: boolean, token: any }>} */
  const pendingHeredocs = [];
  /** @type {{ stripTabs: boolean } | null} */
  let expectHeredocDelim = null;
  let stageIsPowerShell = forcePowerShell;
  let stageCommandSeen = false;
  let i = 0;

  while (i < len) {
    const ch = command[i];

    // Skip horizontal whitespace.
    if (ch === " " || ch === "\t" || ch === "\r") {
      i += 1;
      continue;
    }

    // Skip top-level POSIX backslash line continuations (`\` + LF or CRLF).
    if (!forcePowerShell && ch === "\\" && i + 1 < len) {
      if (command[i + 1] === "\n") {
        i += 2;
        continue;
      }
      if (command[i + 1] === "\r" && i + 2 < len && command[i + 2] === "\n") {
        i += 3;
        continue;
      }
    }

    // Skip shell comment to end of line (keep newline as separator).
    if (ch === "#") {
      while (i < len && command[i] !== "\n") {
        i += 1;
      }
      continue;
    }

    // Handle newline (and populate any pending heredoc placeholders on subsequent lines).
    if (ch === "\n") {
      const nlStart = i;
      i += 1;
      expectHeredocDelim = null;
      stageIsPowerShell = forcePowerShell;
      stageCommandSeen = false;
      if (pendingHeredocs.length > 0) {
        const queued = pendingHeredocs.splice(0, pendingHeredocs.length);
        for (const hd of queued) {
          const bodyStart = i;
          const bodyLines = [];
          while (i < len) {
            const lineStart = i;
            let nl = command.indexOf("\n", i);
            if (nl === -1) nl = len;
            const rawLine = command.slice(lineStart, nl).replace(/\r$/, "");
            i = nl < len ? nl + 1 : len;
            const cmpLine = hd.stripTabs ? rawLine.replace(/^\t+/, "") : rawLine;
            if (cmpLine === hd.delim) {
              break;
            }
            bodyLines.push(rawLine);
          }
          const body = bodyLines.join("\n");
          hd.token.text = body;
          hd.token.value = body;
          hd.token.start = bodyStart;
          hd.token.end = i;
        }
      }
      tokens.push({
        kind: "operator",
        text: "\n",
        value: "\n",
        start: nlStart,
        end: nlStart + 1,
        spans: [],
      });
      continue;
    }

    // Match operator at token boundary.
    const op = matchOperator(command, i);
    if (op !== null) {
      tokens.push({
        kind: "operator",
        text: op,
        value: op,
        start: i,
        end: i + op.length,
        spans: [],
      });
      if (op === "<<" || op === "<<-") {
        expectHeredocDelim = { stripTabs: op === "<<-" };
      } else {
        expectHeredocDelim = null;
      }
      if (STAGE_BOUNDARY_OPS.has(op)) {
        stageIsPowerShell = forcePowerShell;
        stageCommandSeen = false;
      }
      i += op.length;
      continue;
    }

    // Parse a word token composed of one or more quote-mode spans.
    const wordStart = i;
    const spans = [];
    let wordValue = "";

    while (i < len) {
      const c = command[i];
      if (WORD_STOP_CHARS.has(c)) {
        break;
      }

      if (c === "'") {
        // Single-quoted span: everything is literal until the closing `'`.
        const spanStart = i;
        i += 1;
        const innerStart = i;
        while (i < len && command[i] !== "'") {
          i += 1;
        }
        const raw = command.slice(innerStart, i);
        if (i < len && command[i] === "'") {
          i += 1;
        }
        spans.push({
          quote: "single",
          raw,
          value: raw,
          start: spanStart,
          end: i,
          hasUnescapedBacktick: false,
          hasUnescapedCommandSub: false,
        });
        wordValue += raw;
        continue;
      }

      if (c === '"') {
        // Double-quoted span: handle POSIX escapes or PowerShell backtick escapes.
        const spanStart = i;
        i += 1;
        const innerStart = i;
        let spanVal = "";
        let hasBacktick = false;
        let hasCommandSub = false;

        while (i < len && command[i] !== '"') {
          const cur = command[i];

          if (forcePowerShell) {
            // In native PowerShell, backtick (`) is the escape char and `\` is literal.
            if (cur === "`") {
              if (i + 1 < len) {
                spanVal += command[i + 1];
                i += 2;
              } else {
                spanVal += cur;
                i += 1;
              }
              continue;
            }
            if (cur === "$" && i + 1 < len && command[i + 1] === "(") {
              if (i + 2 < len && command[i + 2] === "(") {
                spanVal += "$((";
                i += 3;
                continue;
              }
              hasCommandSub = true;
              spanVal += cur;
              i += 1;
              continue;
            }
            spanVal += cur;
            i += 1;
            continue;
          }

          if (cur === "\\" && i + 1 < len) {
            const nxt = command[i + 1];
            if (nxt === '"' || nxt === "\\" || nxt === "`" || nxt === "$") {
              spanVal += nxt;
              i += 2;
              continue;
            }
            if (nxt === "\n") {
              i += 2;
              continue;
            }
            if (nxt === "\r" && i + 2 < len && command[i + 2] === "\n") {
              i += 3;
              continue;
            }
            spanVal += cur + nxt;
            i += 2;
            continue;
          }
          if (cur === "`") {
            if (stageIsPowerShell) {
              // Inside a `pwsh` / `powershell` stage, backtick is an escape char, not command sub.
              if (i + 1 < len && command[i + 1] === "$") {
                spanVal += "`$";
                i += 2;
                continue;
              }
              spanVal += cur;
              i += 1;
              continue;
            }
            hasBacktick = true;
            spanVal += cur;
            i += 1;
            continue;
          }
          if (cur === "$" && i + 1 < len && command[i + 1] === "(") {
            if (i + 2 < len && command[i + 2] === "(") {
              // POSIX arithmetic expansion `$((...))` is not command substitution.
              spanVal += "$((";
              i += 3;
              continue;
            }
            hasCommandSub = true;
            spanVal += cur;
            i += 1;
            continue;
          }
          spanVal += cur;
          i += 1;
        }

        const raw = command.slice(innerStart, i);
        if (i < len && command[i] === '"') {
          i += 1;
        }
        spans.push({
          quote: "double",
          raw,
          value: spanVal,
          start: spanStart,
          end: i,
          hasUnescapedBacktick: hasBacktick,
          hasUnescapedCommandSub: hasCommandSub,
        });
        wordValue += spanVal;
        continue;
      }

      // Unquoted span until whitespace, operator, or quote start.
      const spanStart = i;
      let spanVal = "";
      let hasBacktick = false;
      let hasCommandSub = false;

      while (i < len) {
        const cur = command[i];
        if (WORD_STOP_CHARS.has(cur) || cur === "'" || cur === '"') {
          break;
        }
        if (forcePowerShell) {
          if (cur === "`" && i + 1 < len) {
            spanVal += command[i + 1];
            i += 2;
            continue;
          }
          if (cur === "$" && i + 1 < len && command[i + 1] === "(") {
            if (i + 2 < len && command[i + 2] === "(") {
              spanVal += "$((";
              i += 3;
              continue;
            }
            hasCommandSub = true;
          }
          spanVal += cur;
          i += 1;
          continue;
        }
        if (cur === "\\" && i + 1 < len) {
          const nxt = command[i + 1];
          if (nxt === "\n") {
            i += 2;
            continue;
          }
          if (nxt === "\r" && i + 2 < len && command[i + 2] === "\n") {
            i += 3;
            continue;
          }
          spanVal += nxt;
          i += 2;
          continue;
        }
        if (cur === "`") {
          if (!stageIsPowerShell) {
            hasBacktick = true;
          }
        } else if (cur === "$" && i + 1 < len && command[i + 1] === "(") {
          if (i + 2 < len && command[i + 2] === "(") {
            spanVal += "$((";
            i += 3;
            continue;
          }
          hasCommandSub = true;
        }
        spanVal += cur;
        i += 1;
      }

      const raw = command.slice(spanStart, i);
      if (raw.length > 0) {
        spans.push({
          quote: "none",
          raw,
          value: spanVal,
          start: spanStart,
          end: i,
          hasUnescapedBacktick: hasBacktick,
          hasUnescapedCommandSub: hasCommandSub,
        });
        wordValue += spanVal;
      }
    }

    if (spans.length === 0) {
      continue;
    }

    const token = {
      kind: /** @type {const} */ ("word"),
      text: command.slice(wordStart, i),
      value: wordValue,
      start: wordStart,
      end: i,
      spans,
    };
    tokens.push(token);

    if (expectHeredocDelim !== null) {
      // Insert placeholder immediately in the declaring stage so compound/piped
      // heredocs remain owned by the stage that declared `<<DELIM`.
      const placeholder = {
        kind: /** @type {const} */ ("heredoc"),
        text: "",
        value: "",
        start: i,
        end: i,
        spans: [],
      };
      tokens.push(placeholder);
      pendingHeredocs.push({
        delim: wordValue,
        stripTabs: expectHeredocDelim.stripTabs,
        token: placeholder,
      });
      expectHeredocDelim = null;
    } else if (!stageCommandSeen && !forcePowerShell && !ENV_ASSIGN_RE.test(wordValue)) {
      const base = commandBasename(wordValue);
      if (!WRAPPER_COMMANDS.has(base)) {
        stageCommandSeen = true;
        if (POWERSHELL_COMMANDS.has(base)) {
          stageIsPowerShell = true;
        }
      }
    }
  }

  // Drop placeholders for any unterminated heredoc declarations that had no body newline.
  if (pendingHeredocs.length > 0) {
    const unfilled = new Set(pendingHeredocs.map((hd) => hd.token));
    return tokens.filter((tok) => !unfilled.has(tok));
  }

  return tokens;
}
