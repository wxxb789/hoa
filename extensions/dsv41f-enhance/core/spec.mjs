import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const RULES = new URL("../spec/rules.json", import.meta.url);
const SUFFIX = new URL("../spec/prompts/user-turn-suffix.md", import.meta.url);

const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const strings = (value) => Array.isArray(value) && value.every((item) => typeof item === "string");

export function loadSpecForRegistration() {
  let file = RULES;
  try {
    const rules = JSON.parse(readFileSync(file, "utf8"));
    for (const [name, valid] of [
      ["models", strings(rules?.models)],
      ...["L27", "L28", "L34"].map((id) => [
        `guard.rules.${id}`, object(rules?.guard?.rules?.[id]),
      ]),
      ["guard.shellTools", strings(rules?.guard?.shellTools)],
      ["guard.commandArgKeys", strings(rules?.guard?.commandArgKeys)],
      ["guard.nullTargets", strings(rules?.guard?.nullTargets)],
    ]) {
      if (!valid) {
        console.warn(`[dsv41f-enhance] ${fileURLToPath(file)}: invalid ${name}; plugin disabled`);
        return;
      }
    }
    file = SUFFIX;
    return { ...rules, suffix: readFileSync(file, "utf8").trim() };
  } catch (error) {
    const detail = error instanceof SyntaxError ? "invalid JSON" : `cannot read file (${error?.code ?? "unknown error"})`;
    console.warn(`[dsv41f-enhance] ${fileURLToPath(file)}: ${detail}; plugin disabled`);
  }
}
