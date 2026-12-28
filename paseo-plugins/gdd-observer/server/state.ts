import {
  ACTIVITY_LIMIT,
  RUN_STATES,
  type RunEvent,
  type RunLiveness,
  type RunState,
  type RunSummary,
  type RunWarning,
} from "../shared/runs";
import type { PidVerdict } from "./liveness";

export type RunStateFile = { present: boolean; readable: boolean; values: Record<string, unknown> };
export type RunLock = {
  pid: number | null;
  agentPid: number | null;
};
export type RunFinalized = { present: boolean; exitCode: number | null };
export type RunAnswer = { exists: boolean; bytes: number | null };

export type RunFiles = {
  dir: string;
  date: string;
  slug: string;
  lineage?: RunSummary["lineage"];
  state: RunStateFile;
  lock: RunLock | null;
  finalized: RunFinalized;
  answer: RunAnswer;
  sessionIdFromFile: string | null;
  dirModifiedAt: string | null;
};

export type RunInputs = {
  files: RunFiles;
  verdicts: Map<number, PidVerdict>;
};

export function mapRun(inputs: RunInputs, nowMs: number): RunSummary {
  const { files, verdicts } = inputs;
  const values = files.state.values;
  const pids = pidsOf(values, files.lock);
  const liveness = livenessOf(files.finalized, pids, verdicts);
  const state = stateOf(values, files.finalized);
  const hasCounters = asNumber(values.turns) !== null ||
    asNumber(values.tool_calls) !== null ||
    asNumber(values.cost_usd) !== null;
  const countersPartial = hasCounters &&
    (values.turns_partial === true || values.tool_calls_partial === true || values.cost_partial === true);
  const startedAt = asString(values.started);
  const durationS = asNumber(values.duration_s) ?? elapsedFromTimestamps(startedAt, asString(values.ended));
  const warnings: RunWarning[] = [];
  if (!files.state.present) warnings.push("state-missing");
  else if (!files.state.readable) warnings.push("state-unreadable");
  if (pids.length === 0) warnings.push(values.pid === undefined ? "no-pids" : "no-lock");
  if (liveness === "unknown" && !files.finalized.present) warnings.push("liveness-unknown");
  const stateErrorList = stateErrors(values);
  const openTool = asRecord(values.current_tool);
  const currentTool = files.finalized.present || !openTool ? null : openTool;

  return {
    id: `${files.date}/${files.slug}`,
    ...(files.lineage ? { lineage: files.lineage } : {}),
    date: files.date,
    slug: files.slug,
    runDir: files.dir,
    name: asString(values.name) ?? files.slug,
    state,
    liveness,
    finalized: files.finalized.present,
    exitCode: files.finalized.exitCode ?? asNumber(values.exit),
    startedAt,
    endedAt: asString(values.ended),
    durationS,
    elapsedS:
      liveness === "running" && startedAt
        ? elapsedFromTimestamps(startedAt, new Date(nowMs).toISOString())
        : durationS,
    model: modelOf(values),
    maxTime: asString(values.max_time),
    sessionId: asString(values.session_id) ?? files.sessionIdFromFile,
    turns: asNumber(values.turns),
    toolCalls: asNumber(values.tool_calls),
    costUsd: asNumber(values.cost_usd),
    countersFrom: hasCounters ? "state" : "none",
    countersPartial,
    currentTool: currentTool ? asString(currentTool.name) : null,
    currentToolIntent: currentTool ? asString(currentTool.detail) : null,
    lastError: stateErrorList[stateErrorList.length - 1] ?? null,
    errorCount: stateErrorList.length,
    answerChars: asNumber(values.answer_chars) ?? files.answer.bytes,
    hasAnswer: files.answer.exists,
    pids: { pid: pids[0] ?? null, agentPid: pids[1] ?? null },
    livePids: pids.filter((pid) => verdicts.get(pid) === "alive"),
    lastEventAt: asString(values.last_event_at),
    dirModifiedAt: files.dirModifiedAt,
    warnings,
  };
}

export function pidsOf(values: Record<string, unknown>, lock: RunLock | null): number[] {
  const pids: number[] = [];
  const push = (pid: number | null) => {
    if (pid !== null && Number.isInteger(pid) && pid > 0 && !pids.includes(pid)) pids.push(pid);
  };
  push(asNumber(values.pid));
  push(asNumber(values.agent_pid));
  push(lock?.pid ?? null);
  push(lock?.agentPid ?? null);
  return pids;
}

function livenessOf(
  finalized: RunFinalized,
  pids: number[],
  verdicts: Map<number, PidVerdict>,
): RunLiveness {
  if (finalized.present) return "settled";
  if (pids.length === 0) return "unknown";
  const verdictList = pids.map((pid) => verdicts.get(pid) ?? "unknown");
  if (verdictList.includes("alive")) return "running";
  return verdictList.every((verdict) => verdict === "dead") ? "stale" : "unknown";
}

function stateOf(values: Record<string, unknown>, finalized: RunFinalized): RunState {
  const written = asString(values.state);
  const declared = RUN_STATES.find((candidate) => candidate === written);
  if (finalized.present && (declared === undefined || declared === "running")) {
    return stateFromExit(finalized.exitCode);
  }
  return declared ?? "unknown";
}

function stateFromExit(exitCode: number | null): RunState {
  if (exitCode === null) return "unknown";
  if (exitCode === 0) return "done";
  return exitCode === 130 || exitCode === 137 || exitCode === 143 || exitCode === -2
    ? "killed"
    : "failed";
}

function stateErrors(values: Record<string, unknown>): string[] {
  const raw = values.errors;
  if (!Array.isArray(raw)) return [];
  return raw.filter((entry): entry is string => typeof entry === "string");
}

/**
 * The run's activity entries from `state.json`, newest last, at most `limit` of them. A run the
 * runner recorded no activity for (one that finished before the live view existed) has none.
 */
export function activityOf(values: Record<string, unknown>, limit: number): RunEvent[] {
  const raw = Array.isArray(values.activity) ? values.activity : [];
  const events: RunEvent[] = [];
  for (const entry of raw.slice(-Math.min(Math.max(Math.trunc(limit), 1), ACTIVITY_LIMIT))) {
    const record = asRecord(entry);
    const type = record ? asString(record.kind) : null;
    if (!record || type === null) continue;
    events.push({ type, at: asString(record.at), tool: null, intent: null, detail: asString(record.summary), role: null });
  }
  return events;
}

/**
 * Model attribution: what the launcher asked for, and what the runner observed the run using.
 * A run that recorded no `model` used the tool's own default, which the observed model then names.
 */
function modelOf(values: Record<string, unknown>): RunSummary["model"] {
  const provider = asString(values.observed_provider);
  const model = asString(values.observed_model);
  const api = asString(values.observed_api);
  const requested = asString(values.model);
  const split = requested === null || requested.startsWith("@") ? null : splitModelId(requested);
  return {
    requested,
    requestedProvider: split?.provider ?? null,
    requestedModel: split?.model ?? null,
    thinking: asString(values.thinking),
    observed: provider || model || api ? [{ provider, model, api }] : [],
  };
}

function splitModelId(value: string): { provider: string | null; model: string | null } {
  const index = value.indexOf("/");
  if (index <= 0 || index === value.length - 1) return { provider: null, model: value };
  return { provider: value.slice(0, index), model: value.slice(index + 1) };
}

function elapsedFromTimestamps(startedAt: string | null, endedAt: string | null): number | null {
  if (!startedAt || !endedAt) return null;
  const started = Date.parse(startedAt);
  const ended = Date.parse(endedAt);
  if (Number.isNaN(started) || Number.isNaN(ended)) return null;
  return Math.max(0, Math.round((ended - started) / 100) / 10);
}

export function asString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

export function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}
