# Stack Overlay: .NET (C# / F#)

- Classify failures via typed exceptions (e.g. `FsiCompilationException`), not stderr substrings; use `EvalInteractionNonThrowing` where `#load`/runtime throws apply.
- Windows `dotnet build`/`publish`/`pack`: pass `-nr:false -p:UseSharedCompilation=false` (never `-nr:false` to `dotnet test`).
- Fail closed on delegate/ALC depth bounds; keep Windows pipe/endpoint hashing case-insensitive with Windows 8.3 short-path normalization.
- Sync concurrent tests on queue-insertion/eviction witnesses after blocking state; verify `packages.lock.json` has no private/non-public registry URLs or `sha1-` hashes and run `dotnet restore --locked-mode -p:NETCoreSdkPortableRuntimeIdentifier=<rid>` for all shipped RIDs before push.
- Strip ANSI CSI sequences before parsing Microsoft.Testing.Platform `total:`/`failed:` summaries; use `--result-file` over stdout pipes for large JSON.
- `FakeTimeProvider` tests: register `Task.Delay(..., timeProvider)` before `Advance()`; use `new CancellationTokenSource(timeout, timeProvider)`.
- Use `<RollForward>Major</RollForward>` (not `LatestMajor`) on dual-SDK hosts; enforce loopback-only HTTP in tests.
