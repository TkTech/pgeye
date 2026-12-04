use prost::Message;
use rand::Rng;
use reqwest::{Client, StatusCode};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tokio::time::sleep;
use tracing::{info, warn};

use crate::proto;

pub struct Sender {
    client: Client,
    shutdown: tokio::sync::watch::Receiver<bool>,
    endpoint: String,
    token: String,
    next_allowed_send: Mutex<Option<Instant>>,
}

#[derive(Debug, thiserror::Error)]
pub enum SendError {
    #[error("http error: {0}")]
    Http(#[from] reqwest::Error),
    #[error("shutdown interrupted an ingest retry")]
    Shutdown,
    #[error("invalid ingest acknowledgement: {0}")]
    InvalidAck(String),
    #[error("server rejected batch with status {0}: {1}")]
    Rejected(StatusCode, String),
    #[error("ingest rate limited for {0:?}")]
    RateLimited(Duration),
}

const MAX_SERVER_BACKOFF: Duration = Duration::from_secs(60);
const MAX_ATTEMPTS: u32 = 5;
const INITIAL_BACKOFF: Duration = Duration::from_secs(1);
const MAX_BACKOFF: Duration = Duration::from_secs(30);

impl Sender {
    /// Build an ingest client that refuses redirects so credentials stay at the configured
    /// endpoint.
    pub fn new(
        endpoint: String,
        token: String,
        shutdown: tokio::sync::watch::Receiver<bool>,
    ) -> anyhow::Result<Self> {
        let client = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(15))
            .user_agent(concat!("pgeye-agent/", env!("CARGO_PKG_VERSION")))
            .build()?;
        Ok(Self {
            client,
            shutdown,
            endpoint,
            token,
            next_allowed_send: Mutex::new(None),
        })
    }

    /// Compress the envelope once and retry eligible failures until delivery or shutdown.
    pub async fn send(
        &self,
        envelope: &proto::IngestEnvelope,
    ) -> Result<proto::IngestAck, SendError> {
        let raw = envelope.encode_to_vec();
        let body = zstd::stream::encode_all(raw.as_slice(), 3).map_err(|e| {
            SendError::Rejected(
                StatusCode::INTERNAL_SERVER_ERROR,
                format!("zstd encode failed: {e}"),
            )
        })?;

        let mut attempt: u32 = 0;
        let mut shutdown = self.shutdown.clone();
        loop {
            tokio::select! {
                biased;
                _ = self.wait_for_backpressure() => {},
                _ = shutdown.wait_for(|stop| *stop) => return Err(SendError::Shutdown),
            }
            attempt += 1;
            match self.send_once(&body, envelope.sequence).await {
                Ok(ack) => {
                    if ack.retry_after_ms > 0 {
                        self.set_backpressure(Duration::from_millis(ack.retry_after_ms as u64));
                    }
                    return Ok(ack);
                }
                Err(err) => {
                    if let SendError::RateLimited(wait) = &err {
                        self.set_backpressure(*wait);
                    }
                    let retriable = is_retriable(&err);
                    if !retriable || attempt >= MAX_ATTEMPTS {
                        return Err(err);
                    }
                    let delay = backoff_with_jitter(attempt);
                    warn!(
                        attempt,
                        max_attempts = MAX_ATTEMPTS,
                        delay_ms = delay.as_millis() as u64,
                        error = %err,
                        "ingest send failed; retrying",
                    );
                    tokio::select! {
                        _ = shutdown.wait_for(|stop| *stop) => return Err(err),
                        _ = sleep(delay) => {},
                    }
                }
            }
        }
    }

    /// Block until the server's last requested backoff window has elapsed.
    /// No-op when no backpressure is pending or the window is already past.
    async fn wait_for_backpressure(&self) {
        loop {
            let deadline = *self
                .next_allowed_send
                .lock()
                .expect("sender mutex poisoned");
            let Some(wait) = deadline.and_then(|t| t.checked_duration_since(Instant::now())) else {
                break;
            };
            sleep(wait).await;
        }
    }

    /// Extend the shared send deadline when this response requests a longer delay.
    fn set_backpressure(&self, delay: Duration) {
        let mut guard = self
            .next_allowed_send
            .lock()
            .expect("sender mutex poisoned");
        let delay = delay.min(MAX_SERVER_BACKOFF);
        info!(?delay, "honoring server backpressure");
        let deadline = Instant::now() + delay;
        *guard = Some(guard.map_or(deadline, |old| old.max(deadline)));
    }

    /// Send one compressed envelope and validate the acknowledgement against its sequence number.
    async fn send_once(&self, body: &[u8], sequence: u64) -> Result<proto::IngestAck, SendError> {
        let res = self
            .client
            .post(&self.endpoint)
            .bearer_auth(&self.token)
            .header("Content-Type", "application/x-protobuf")
            .header("Content-Encoding", "zstd")
            .header("X-Pgeye-Clock-Micros", crate::clock::now_micros())
            .body(body.to_vec())
            .send()
            .await?;

        let status = res.status();
        if !status.is_success() {
            if status == StatusCode::TOO_MANY_REQUESTS {
                if let Some(delay) = retry_after(res.headers()) {
                    return Err(SendError::RateLimited(delay));
                }
            }
            let text = res.text().await.unwrap_or_default();
            if !is_retriable_status(status) {
                warn!(%status, body = %text, "server rejected ingest batch");
            }
            return Err(SendError::Rejected(status, text));
        }
        decode_ack(&res.bytes().await?, sequence)
    }
}

/// Accept protobuf or JSON acknowledgements only when the sequence matches the submitted
/// envelope.
fn decode_ack(bytes: &[u8], sequence: u64) -> Result<proto::IngestAck, SendError> {
    #[derive(serde::Deserialize)]
    struct JsonAck {
        accepted_sequence: u64,
        server_time_unix_micros: i64,
        #[serde(default)]
        retry_after_ms: u32,
    }
    if bytes.is_empty() {
        return Err(SendError::InvalidAck("empty response".into()));
    }
    let ack = match proto::IngestAck::decode(bytes) {
        Ok(ack) => ack,
        Err(_) => {
            let json: JsonAck = serde_json::from_slice(bytes)
                .map_err(|e| SendError::InvalidAck(format!("decode failed: {e}")))?;
            proto::IngestAck {
                accepted_sequence: json.accepted_sequence,
                server_time_unix_micros: json.server_time_unix_micros,
                retry_after_ms: json.retry_after_ms,
            }
        }
    };
    if ack.accepted_sequence != sequence {
        return Err(SendError::InvalidAck(format!(
            "expected sequence {sequence}, received {}",
            ack.accepted_sequence
        )));
    }
    Ok(ack)
}

/// Read a delay in seconds and cap it at the maximum server backoff.
fn retry_after(headers: &reqwest::header::HeaderMap) -> Option<Duration> {
    let seconds = headers
        .get(reqwest::header::RETRY_AFTER)?
        .to_str()
        .ok()?
        .parse::<u64>()
        .ok()?;
    Some(Duration::from_secs(seconds).min(MAX_SERVER_BACKOFF))
}

/// Retry rate limits, server errors and transient transport errors.
fn is_retriable(err: &SendError) -> bool {
    match err {
        SendError::Shutdown | SendError::InvalidAck(_) => false,
        SendError::RateLimited(_) => true,
        SendError::Rejected(status, _) => is_retriable_status(*status),
        SendError::Http(e) => e.is_timeout() || e.is_connect() || e.is_request(),
    }
}

fn is_retriable_status(status: StatusCode) -> bool {
    status == StatusCode::TOO_MANY_REQUESTS || status.is_server_error()
}

/// Randomize exponential retry delays so agents reconnect at different times.
fn backoff_with_jitter(attempt: u32) -> Duration {
    let exp = INITIAL_BACKOFF.saturating_mul(1 << (attempt - 1).min(6));
    let capped = exp.min(MAX_BACKOFF);
    let jitter: f64 = rand::thread_rng().gen_range(0.75..1.25);
    Duration::from_secs_f64(capped.as_secs_f64() * jitter)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_ingest_retry_after_seconds() {
        let mut headers = reqwest::header::HeaderMap::new();
        for (value, wait) in [("17", Some(17)), ("999", Some(60)), ("invalid", None)] {
            headers.insert(reqwest::header::RETRY_AFTER, value.parse().unwrap());
            assert_eq!(retry_after(&headers), wait.map(Duration::from_secs));
        }
    }
    /// Reject an acknowledgement that cannot confirm the uploaded sequence.
    #[test]
    fn ack_confirms_the_sent_sequence() {
        let ack = proto::IngestAck {
            accepted_sequence: 9,
            ..Default::default()
        };
        let protobuf = ack.encode_to_vec();
        let json = br#"{"accepted_sequence":9,"server_time_unix_micros":0}"#;
        for body in [protobuf.as_slice(), json.as_slice()] {
            assert_eq!(decode_ack(body, 9).unwrap().accepted_sequence, 9);
            assert!(decode_ack(body, 10).is_err());
        }
        assert!(decode_ack(&[], 0).is_err());
    }

    fn test_sender() -> Sender {
        Sender::new(
            "http://127.0.0.1:1/".to_string(),
            "tok".to_string(),
            tokio::sync::watch::channel(false).1,
        )
        .expect("sender")
    }

    #[tokio::test]
    async fn wait_for_backpressure_is_noop_without_pending_signal() {
        let sender = test_sender();
        let started = Instant::now();
        sender.wait_for_backpressure().await;
        assert!(started.elapsed() < Duration::from_millis(50));
    }
    /// Measure the delay a sender observes after the server asks it to wait.
    #[tokio::test]
    async fn set_backpressure_blocks_the_next_wait() {
        let sender = test_sender();
        sender.set_backpressure(Duration::from_millis(150));
        let started = Instant::now();
        sender.wait_for_backpressure().await;
        assert!(
            started.elapsed() >= Duration::from_millis(140),
            "expected ≥140ms wait, got {:?}",
            started.elapsed()
        );
    }
    /// Combine overlapping delays and check that the earlier deadline cannot shorten the wait.
    #[tokio::test]
    async fn concurrent_senders_observe_the_longest_backpressure_window() {
        let sender = test_sender();
        let started = Instant::now();
        sender.set_backpressure(Duration::from_millis(80));
        sender.set_backpressure(Duration::from_millis(10));
        let wait = || async {
            sender.wait_for_backpressure().await;
            assert!(started.elapsed() >= Duration::from_millis(75));
        };
        tokio::join!(wait(), wait());
    }

    #[tokio::test]
    async fn expired_backpressure_does_not_sleep() {
        let sender = test_sender();
        *sender.next_allowed_send.lock().unwrap() =
            Some(Instant::now() - Duration::from_millis(10));
        let started = Instant::now();
        sender.wait_for_backpressure().await;
        assert!(started.elapsed() < Duration::from_millis(50));
    }
}
