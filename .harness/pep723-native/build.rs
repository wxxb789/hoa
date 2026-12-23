use std::{fs, io};

use sha2::{Digest, Sha256};

fn main() -> io::Result<()> {
    // Keep these byte inputs in sync with check_pep723_imports.py.
    let mut digest = Sha256::new();
    for path in [
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain.toml",
        "build.rs",
        "src/main.rs",
    ] {
        println!("cargo::rerun-if-changed={path}");
        digest.update(fs::read(path)?);
        digest.update(b"\0");
    }
    println!(
        "cargo::rustc-env=HOA_PEP723_BUILD_SHA256={:x}",
        digest.finalize()
    );
    Ok(())
}
