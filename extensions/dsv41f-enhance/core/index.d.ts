export interface CoreOptions {
  env?: Record<string, string | undefined>;
  specDir?: string;
}

export interface ModelProfile {
  id: string;
  label?: string;
  canonicalPrefixes?: string[];
  exactAliases?: string[];
  providerScopedPrefixes?: string[];
  providerScopedExactAliases?: string[];
  allowedVariantTokens?: string[];
  allowNumericDateVariants?: boolean;
  providerToken?: string;
  userTurnSuffixFile?: string;
  userTurnSuffixSentinel?: string;
  systemPromptCoreFile?: string;
  systemPromptDefault?: boolean;
  steerDefault?: boolean;
  shellGuard?: boolean;
}

export interface PromptOptions extends CoreOptions {
  profile?: ModelProfile | null;
  cache?: boolean;
}

export interface SuffixInjectionResult<T = unknown> {
  changed: boolean;
  messages: T[];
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

export interface EditLoopBreaker {
  beforeToolCall(
    sessionKey: string,
    toolName: string,
    args: unknown,
    cwd?: string | null,
  ): GuardDecision;
  recordOutcome(
    sessionKey: string,
    toolName: string,
    args: unknown,
    failed: boolean,
    cwd?: string | null,
  ): void;
  clearSession(sessionKey: string): void;
}

export interface DebugLogOptions extends CoreOptions {
  sink?: (line: string) => void;
}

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
  effortSuffixes?: Set<string>,
): string;

export function createAdapterModelGate(): {
  specDir: string;
  lookup(modelId: string | null | undefined, providerId?: string | null): ModelProfile | null;
} | undefined;

export function resolveModelProfile(
  modelId: string | null | undefined,
  providerId?: string | null,
  opts?: CoreOptions,
): ModelProfile | null;

export function isDsv41fModel(
  modelId: string | null | undefined,
  providerId?: string | null,
  opts?: CoreOptions,
): boolean;

export function isUserTurnSteerEnabled(
  profile?: ModelProfile | null,
  opts?: CoreOptions,
): boolean;

export function isSystemPromptEnabled(
  profile?: ModelProfile | null,
  opts?: CoreOptions,
): boolean;

export function detectWorkspaceStacks(
  cwd?: string | null,
  opts?: PromptOptions,
): string[];

export function buildPromptAddon(
  cwd?: string | null,
  opts?: PromptOptions,
): string;

export function getUserTurnSuffix(
  profile?: ModelProfile | null,
  opts?: CoreOptions,
): string;

export function getUserTurnSuffixSentinel(
  profile?: ModelProfile | null,
  opts?: CoreOptions,
): string;

export function injectUserTurnSuffix<T = unknown>(
  messages: readonly T[] | null | undefined,
  suffix: string,
  opts?: { sentinel?: string },
): SuffixInjectionResult<T>;

export function parseShellQuotes(
  command: string,
  opts?: { powershell?: boolean },
): ShellToken[];

export function inspectToolCall(
  toolName: string,
  args: unknown,
  opts?: CoreOptions,
): GuardDecision;

export function isDebugEnabled(opts?: CoreOptions): boolean;

export function emitDebugLog(
  adapter: string,
  event: string,
  fields?: Record<string, unknown>,
  opts?: DebugLogOptions,
): void;

export function isLinkedGitWorktree(cwd?: string | null): boolean;

export function stripReadPathSelector(rawPath: string): string;

export function extractFileToolPaths(
  args: unknown,
  spec?: { pathArgKeys?: string[]; patchArgKeys?: string[] },
): string[];

export function inspectWorktreeRelativePath(
  toolName: string,
  args: unknown,
  cwd?: string | null,
  opts?: CoreOptions,
): GuardDecision;

export function createEditLoopBreaker(opts?: CoreOptions): EditLoopBreaker;
