use std::error::Error;
use std::io;

use serde_json::{Value, json};
use uv_scripts::Pep723Metadata;

mod build_fingerprint;

fn dependencies(source: &[u8], start: Option<usize>) -> Result<Value, Box<dyn Error>> {
    let Some(metadata) = Pep723Metadata::parse(source)? else {
        return Ok(Value::Null);
    };
    let start = start.ok_or("uv selected metadata outside a top-level Python comment block")?;
    let prefix = source
        .get(..start)
        .ok_or("invalid Python header byte offset")?;
    // A native parse that found this opener has no opener in the preceding bytes.
    // Check the prefix too: equal metadata would not prove equal selection.
    if !matches!(Pep723Metadata::parse(prefix), Ok(None)) {
        return Err("uv selected a different PEP 723 opener than Python tokens".into());
    }

    let dependencies: Vec<&str> = metadata
        .dependencies
        .iter()
        .map(|requirement| requirement.name.as_ref())
        .collect();
    Ok(json!(dependencies))
}

fn main() -> Result<(), Box<dyn Error>> {
    if build_fingerprint::fingerprint("cargo", |_| {})? != env!("HOA_PEP723_BUILD_SHA256") {
        return Err("stale native parser; run cargo clean -p hoa-pep723-native, then cargo build --frozen in the parser directory".into());
    }
    let input: Vec<(Option<usize>, String)> = serde_json::from_reader(io::stdin().lock())?;
    let output: Vec<Value> = input
        .into_iter()
        .map(|(start, source)| {
            dependencies(source.as_bytes(), start)
                .unwrap_or_else(|error| json!({"error": error.to_string()}))
        })
        .collect();
    serde_json::to_writer(io::stdout().lock(), &("hoa-pep723-native:v2", output))?;
    Ok(())
}
