# Stack Overlay: Go & Native Async I/O

- On moves/refactors touching `*_unix*.go` or `//go:build` files from Windows, compile-check Linux via `GOOS=linux go vet ./... && GOOS=linux go test -exec='cmd /c rem' -run='^$' ./...`.
- Native/FFI async I/O & process lifetimes: call `CancelIoEx` + blocking `GetOverlappedResult(..., TRUE)` before buffers leave scope; use per-socket `MSG_NOSIGNAL`/`SO_NOSIGPIPE` (never process-global `SIG_IGN`), keep `FD_CLOEXEC` race-free (never clear on a live shared fd; use `posix_spawn`/in-child `dup2`), reap PID 1 zombies, and forward `SIGTERM`/`SIGINT` across all phases.
- Drive streaming state machines with 1-byte reads, split-prefix chunks, and EOF with buffered bytes; use standard YAML (`yaml/v3`), never hand-formatted YAML.
- On enum/schema/store migrations, preserve persisted hash seeds (or migrate keys), audit FK `CASCADE`/`SET NULL`, and decode+rewrite encoded payloads against non-empty colliding rows.
- Fix 2-ready-channel `select` priority in product code (not test retries); test outer callers for no-dispatch consequences (not inner helpers only); preserve innermost typed errors instead of re-wrapping into generic outer errors.
