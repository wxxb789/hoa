use std::error::Error;

#[path = "src/build_fingerprint.rs"]
mod build_fingerprint;

fn main() -> Result<(), Box<dyn Error>> {
    println!("cargo::rerun-if-changed=src");
    let cargo = std::env::var_os("CARGO").ok_or("Cargo did not provide its executable path")?;
    let digest = build_fingerprint::fingerprint(cargo, |path| {
        println!("cargo::rerun-if-changed={}", path.display());
    })?;
    println!("cargo::rustc-env=HOA_PEP723_BUILD_SHA256={digest}");
    Ok(())
}
