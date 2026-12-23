use std::collections::BTreeSet;
use std::error::Error;
use std::ffi::OsStr;
use std::fs;
use std::path::Path;
use std::process::Command;

use sha2::{Digest, Sha256};

pub fn fingerprint(
    cargo: impl AsRef<OsStr>,
    mut track_input: impl FnMut(&Path),
) -> Result<String, Box<dyn Error>> {
    let mut command = Command::new(cargo);
    command
        .args([
            "package",
            "--list",
            "--allow-dirty",
            "--frozen",
            "--no-metadata",
        ])
        .env("RUSTUP_AUTO_INSTALL", "0");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let outcome = command.output()?;
    if !outcome.status.success() {
        return Err(format!(
            "cargo package --list exited {}: {}",
            outcome.status,
            String::from_utf8_lossy(&outcome.stderr).trim()
        )
        .into());
    }
    let listing = String::from_utf8(outcome.stdout)?;
    // Cargo lists these synthesized archive members even when no such files exist on disk.
    let mut paths: BTreeSet<_> = listing
        .lines()
        .filter(|path| !matches!(*path, ".cargo_vcs_info.json" | "Cargo.toml.orig"))
        .map(Path::new)
        .collect();
    paths.insert(Path::new("rust-toolchain.toml"));
    for path in [".cargo/config", ".cargo/config.toml"].map(Path::new) {
        if path.try_exists()? {
            paths.insert(path);
        }
    }
    let mut digest = Sha256::new();
    for path in paths {
        track_input(path);
        for component in path.components() {
            digest.update(component.as_os_str().as_encoded_bytes());
            digest.update(b"/");
        }
        digest.update(b"\0");
        digest.update(fs::read(path)?);
        digest.update(b"\0");
    }
    Ok(format!("{:x}", digest.finalize()))
}
