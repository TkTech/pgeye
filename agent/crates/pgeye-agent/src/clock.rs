use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_micros() -> i64 {
    unix_micros(SystemTime::now())
}

/// Round down to whole microseconds, including for times before the Unix epoch.
pub fn unix_micros(at: SystemTime) -> i64 {
    let nanos = match at.duration_since(UNIX_EPOCH) {
        Ok(elapsed) => elapsed.as_nanos() as i128,
        Err(before_epoch) => -(before_epoch.duration().as_nanos() as i128),
    };
    i64::try_from(nanos.div_euclid(1_000)).expect("timestamp fits in signed microseconds")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn rounds_down_to_signed_unix_microseconds() {
        assert_eq!(unix_micros(UNIX_EPOCH), 0);
        assert_eq!(unix_micros(UNIX_EPOCH + Duration::from_nanos(1_999)), 1);
        assert_eq!(unix_micros(UNIX_EPOCH - Duration::from_nanos(1_001)), -2);
    }
}
