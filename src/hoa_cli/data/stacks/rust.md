# Stack Overlay: Rust

- On non-host `#[cfg(target_os = ...)]` branches, verify fields/signatures in pinned crate source; gate Linux-only `memfd`/sealing with `target_os = "linux"` (not `unix`) to avoid macOS `dead_code`/sealing CI failures.
- Normalize Windows 8.3 short paths via canonical/long-path helpers before path equality or map lookups.
- Accept security-critical flags/env only via strict allowlist (unknown/extra/repeated = refusal); prove file identity from the held handle/fd, never a re-opened path.
- Keep hashing/scratch/FS verification off UI thread and revalidate source stamps at accept/present; mirror OS-gated positive/negative fixtures (`#[cfg(windows)]`-only leaves Unix unexecuted).
- Use a per-lane `CARGO_TARGET_DIR` outside shared trees; defer live GUI/RDP checks behind a preflight when `DwmFlush > 33 ms`.
- Fail closed on parser/streaming depth or truncation caps; keep `Cargo.lock` free of private/non-public registry URLs.
- On Win11 + Rust `>= 1.81`, `0xC0000409` (`STATUS_STACK_BUFFER_OVERRUN`) is usually `__fastfail` from a panic across an `extern "system"` Win32 FFI boundary, not stack overflow.
