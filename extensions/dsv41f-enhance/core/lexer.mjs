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
 * escaped backslashes before backticks or `$(...)`) and capturing heredoc bodies.
 *
 * @param {string} command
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
export function parseShellQuotes(command) {
  if (typeof command !== "string" || command.length === 0) {
    return [];
  }

  const len = command.length;
  const tokens = [];
  /** @type {Array<{ delim: string, stripTabs: boolean }>} */
  const pendingHeredocs = [];
  /** @type {{ stripTabs: boolean } | null} */
  let expectHeredocDelim = null;
  let i = 0;

  while (i < len) {
    const ch = command[i];

    // Skip horizontal whitespace.
    if (ch === " " || ch === "\t" || ch === "\r") {
      i += 1;
      continue;
    }

    // Skip shell comment to end of line (keep newline as separator).
    if (ch === "#") {
      while (i < len && command[i] !== "\n") {
        i += 1;
      }
      continue;
    }

    // Handle newline (and collect any pending heredoc bodies on subsequent lines).
    if (ch === "\n") {
      const nlStart = i;
      i += 1;
      expectHeredocDelim = null;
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
          tokens.push({
            kind: "heredoc",
            text: body,
            value: body,
            start: bodyStart,
            end: i,
            spans: [],
          });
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
        // Double-quoted span: track POSIX escapes for `"`, `\`, `` ` ``, `$`, `\n`.
        const spanStart = i;
        i += 1;
        const innerStart = i;
        let spanVal = "";
        let hasBacktick = false;
        let hasCommandSub = false;

        while (i < len && command[i] !== '"') {
          const cur = command[i];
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
            spanVal += cur + nxt;
            i += 2;
            continue;
          }
          if (cur === "`") {
            hasBacktick = true;
            spanVal += cur;
            i += 1;
            continue;
          }
          if (cur === "$" && i + 1 < len && command[i + 1] === "(") {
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
        if (cur === "\\" && i + 1 < len) {
          const nxt = command[i + 1];
          if (nxt === "\n") {
            i += 2;
            continue;
          }
          spanVal += nxt;
          i += 2;
          continue;
        }
        if (cur === "`") {
          hasBacktick = true;
        } else if (cur === "$" && i + 1 < len && command[i + 1] === "(") {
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
      pendingHeredocs.push({
        delim: wordValue,
        stripTabs: expectHeredocDelim.stripTabs,
      });
      expectHeredocDelim = null;
    }
  }

  return tokens;
}
