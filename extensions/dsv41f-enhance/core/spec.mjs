import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const RULES = new URL("../spec/rules.json", import.meta.url);
const SUFFIX = new URL("../spec/prompts/user-turn-suffix.md", import.meta.url);

export function loadSpecForRegistration() {
  let file = RULES;
  try {
    const rules = JSON.parse(readFileSync(file, "utf8"));
    if (!Array.isArray(rules?.models) || !rules.models.every((id) => typeof id === "string")) {
      console.warn(`[dsv41f-enhance] ${fileURLToPath(file)}: invalid models; plugin disabled`);
      return;
    }
    file = SUFFIX;
    return { models: rules.models, suffix: readFileSync(file, "utf8").trim() };
  } catch (error) {
    const detail = error instanceof SyntaxError ? "invalid JSON" : `cannot read file (${error?.code ?? "unknown error"})`;
    console.warn(`[dsv41f-enhance] ${fileURLToPath(file)}: ${detail}; plugin disabled`);
  }
}
