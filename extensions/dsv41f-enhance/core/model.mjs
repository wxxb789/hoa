import { loadSpecForRegistration } from "./spec.mjs";

const TRUE = new Set(["1", "true", "yes", "on"]);
const FALSE = new Set(["0", "false", "no", "off"]);
const EFFORT = new Set(["low", "medium", "high", "max"]);

export function createModelMatcher(models) {
  const allowlist = new Set(models);
  return (id) => {
    if (typeof id !== "string") return false;
    if (allowlist.has(id)) return true;
    const name = id.trim().toLowerCase().split("/").at(-1);
    const [base, effort, extra] = name.replace("#", ":").split(":");
    return extra === undefined && (effort === undefined || EFFORT.has(effort)) && allowlist.has(base);
  };
}

export function steeringEnabled() {
  return !FALSE.has(process.env.HOA_DSV41F_STEER?.trim().toLowerCase());
}

export function createAdapterModelGate() {
  const spec = loadSpecForRegistration();
  if (!spec) return;
  const matches = createModelMatcher(spec.models);
  return {
    guard: spec.guard,
    suffix: spec.suffix,
    lookup: (id) => !TRUE.has(process.env.HOA_DSV41F_ENHANCE_DISABLE?.trim().toLowerCase()) && matches(id),
  };
}
