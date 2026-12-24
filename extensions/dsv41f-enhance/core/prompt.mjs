function appendSuffix(text, suffix) {
  const sep = text.endsWith("\n\n") ? "" : text.endsWith("\n") ? "\n" : "\n\n";
  return `${text}${sep}${suffix}`;
}

function rewriteContent(content, suffix) {
  if (typeof content === "string") {
    return content.trim() && !content.includes(suffix) ? appendSuffix(content, suffix) : content;
  }
  if (!Array.isArray(content)) return content;

  let last = -1;
  for (let i = 0; i < content.length; i += 1) {
    const part = content[i];
    if (typeof part?.text !== "string" || !part.text.trim()) continue;
    if (part.type !== undefined && part.type !== "text" && part.type !== "input_text") continue;
    if (part.text.includes(suffix)) return content;
    last = i;
  }
  if (last === -1) return content;
  const parts = content.slice();
  parts[last] = { ...content[last], text: appendSuffix(content[last].text, suffix) };
  return parts;
}

/** Ephemerally steer each real user message without changing earlier turns or transcript objects. */
export function injectUserTurnSuffix(messages, suffix) {
  if (!Array.isArray(messages) || !suffix) return { changed: false, messages: messages ?? [] };

  let next;
  for (let i = 0; i < messages.length; i += 1) {
    const msg = messages[i];
    if (msg?.role !== "user" || msg.synthetic || msg.attribution === "agent") continue;
    const source = msg.source?.kind;
    if (typeof source === "string" && source !== "user") continue;
    const content = rewriteContent(msg.content, suffix);
    if (content === msg.content) continue;
    next ??= messages.slice();
    next[i] = { ...msg, content };
  }
  return { changed: next !== undefined, messages: next ?? messages };
}
