//! Dev helper for feedback loops: build a QVD from a Parquet file with the
//! `qvd` crate's own writer, so large realistic QVDs can be produced from
//! public datasets. Not shipped. Loads the whole table in memory.
//!
//!     cargo run --release --example parquet2qvd -- <in.parquet> <out.qvd>
use std::env;

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() != 3 {
        eprintln!("usage: {} <in.parquet> <out.qvd>", args[0]);
        std::process::exit(2);
    }
    if let Err(e) = qvd::parquet_to_qvd(&args[1], &args[2]) {
        eprintln!("parquet2qvd: {e}");
        std::process::exit(1);
    }
}
