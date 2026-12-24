import { appendFileSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";

export function createSuffixLogger(adapter) {
  if (process.env.HOA_DSV41F_DEBUG !== "1") return;
  const stateHome = process.env.XDG_STATE_HOME ?? "";
  const dir = join(isAbsolute(stateHome) ? stateHome : join(homedir(), ".local", "state"), "hoa", "dsv41f");
  const path = join(dir, "steering.jsonl");
  let failed = false;
  return (model) => {
    if (failed) return;
    try {
      mkdirSync(dir, { recursive: true });
      const event = { timestamp: new Date().toISOString(), event: "suffix_injected", adapter, model };
      appendFileSync(path, JSON.stringify(event) + "\n", { mode: 0o600 });
    } catch (error) {
      failed = true;
      console.warn(`[dsv41f-enhance] ${path}: debug log write failed (${error?.code ?? "unknown error"})`);
    }
  };
}
