<!-- index: areas=software-development; targets=repo-only; summary="require authoritative structured evidence for gates, verification and lint, with fail-closed controls"; summary_zh="要求门禁、验证和 lint 使用权威结构化证据，并测试失败分支" -->

# Native validation evidence

1. **Authority.** Name the fact each gate, checker, verification step, or lint rule protects. Use
   the format or runtime's own linter, parser, lexer, semantic API, exit status, or structured
   producer output. Prefer the standard library or an existing mature dependency. Remove a
   redundant check rather than maintaining a second implementation of its rules.
2. **Decision.** Decode the documented protocol; validate required fields, types, identities,
   completeness, and terminal states before using them. Use the process status separately from
   its output. Missing, malformed, truncated, stale, or unsupported evidence fails explicitly.
   A valid empty result is evidence only when the producer proves the query ran to completion and
   the contract permits an empty set.
3. **Paths.** Use native filesystem APIs for file types, resolved identity, containment, ownership,
   and rollback. Parse declared foreign path formats with their lexical path API; do not infer
   a format from string fragments. Lexical containment is not proof of filesystem identity.
4. **No text heuristics.** Do not use regex or ad hoc string operations to decide a guard, even
   for a seemingly complete match. Do not infer intent from prose, rendered diagnostics,
   free-form commands, or path substrings. A parser's own token kinds, documented record
   delimiters, and typed fields are evidence; matching raw text in place of parsing is not.
   Supply explicit declarations or producer evidence when intent was previously implicit. This
   rule governs checks, not normal application string manipulation or human-readable reporting.
5. **Controls.** Exercise affected callers with a known-good case and a must-fail case per refusal
   class. Include equivalent formatting, misleading comments or strings, and missing or
   malformed evidence where relevant. Assert parsed fields, native outcomes, or exit status;
   distinguish the intended refusal from an unrelated crash. Do not test this rule by scanning
   source text for regexes or string methods.
