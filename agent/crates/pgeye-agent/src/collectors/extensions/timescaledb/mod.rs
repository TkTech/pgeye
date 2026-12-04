use crate::collectors::Collector;

pub mod caggs;
pub mod hypertables;
pub mod jobs;

pub fn register() -> Vec<Box<dyn Collector>> {
    vec![
        Box::new(hypertables::HypertableStatsCollector),
        Box::new(jobs::TimescaleJobStatsCollector),
        Box::new(caggs::ContinuousAggregateCollector),
    ]
}
