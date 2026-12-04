use crate::collectors::Collector;

pub mod timescaledb;

pub fn register() -> Vec<Box<dyn Collector>> {
    let mut all: Vec<Box<dyn Collector>> = Vec::new();
    all.extend(timescaledb::register());
    all
}
