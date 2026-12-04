use std::path::PathBuf;

/// Generate the Rust bindings when the shared protobuf schema changes.
fn main() -> std::io::Result<()> {
    let proto_root: PathBuf = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("proto");
    let proto_file = proto_root.join("pgeye.proto");

    println!("cargo:rerun-if-changed={}", proto_file.display());

    prost_build::Config::new().compile_protos(&[proto_file], &[proto_root])?;
    Ok(())
}
