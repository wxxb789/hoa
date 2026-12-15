export interface CoreOptions {
  env?: Record<string, string | undefined>;
  specDir?: string;
}

export interface ShellSpan {
  quote: "none" | "single" | "double";
  raw: string;
  value: string;
  start: number;
  end: number;
  hasUnescapedBacktick: boolean;
  hasUnescapedCommandSub: boolean;
}

export interface ShellToken {
  kind: "word" | "operator" | "heredoc";
  text: string;
  value: string;
  start: number;
  end: number;
  spans: ShellSpan[];
}

export type GuardDecision =
  | { action: "allow" }
  | { action: "block"; ruleId: string; reason: string };

export function resolveSpecDir(
  specDir?: string,
  env?: Record<string, string | undefined>,
): string;

export function loadRules(
  specDir?: string,
  env?: Record<string, string | undefined>,
): Record<string, unknown>;

export function loadSpecText(
  relPath: string,
  specDir?: string,
  env?: Record<string, string | undefined>,
): string;

export function normalizeModelCandidate(
  rawModelId: string,
  tagSuffixes: Set<string>,
): string;

export function isDsv41fModel(
  modelId: string | null | undefined,
  providerId?: string | null,
  opts?: CoreOptions,
): boolean;

export function detectWorkspaceStacks(
  cwd?: string | null,
  opts?: CoreOptions,
): string[];

export function buildPromptAddon(
  cwd?: string | null,
  opts?: CoreOptions,
): string;

export function parseShellQuotes(
  command: string,
  opts?: { powershell?: boolean },
): ShellToken[];

export function inspectToolCall(
  toolName: string,
  args: unknown,
  opts?: CoreOptions,
): GuardDecision;
