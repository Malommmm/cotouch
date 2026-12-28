use clap::Parser;
use serde::{Deserialize, Serialize};

#[derive(Debug, Parser, Serialize, Deserialize)]
#[command(
    name = "cotouch",
    version,
    about = "cotouch v5 native cross-layer contract & giant-page slicer engine"
)]
struct Cli {}

fn main() {
    let cli = Cli::parse();
    let _ = serde_json::to_string(&cli);
    if let Err(err) = cotouch_core::verify_toolchain_spike() {
        eprintln!("cotouch toolchain error: {err}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cli_bootstrap_and_tempdir() {
        let tmp = tempfile::tempdir().expect("tempdir must succeed");
        assert!(tmp.path().exists());
        let cli = Cli::try_parse_from(["cotouch"]).expect("bare cotouch CLI parse must succeed");
        let encoded = serde_json::to_string(&cli).expect("CLI serialization must succeed");
        assert_eq!(encoded, "{}");
    }
}
