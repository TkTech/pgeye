use std::collections::HashSet;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result};
use deadpool_postgres::{Manager, ManagerConfig, Pool, RecyclingMethod, Runtime};
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::{ClientConfig, DigitallySignedStruct, RootCertStore, SignatureScheme};
use tokio_postgres_rustls::MakeRustlsConnect;
use tracing::warn;

use crate::config::ServerConfig;

/// Create a pool for the requested database using the server’s TLS settings.
pub fn build_pool(
    base: &tokio_postgres::Config,
    dbname: Option<&str>,
    tls: &MakeRustlsConnect,
) -> Result<Pool> {
    let mut cfg = base.clone();
    if let Some(db) = dbname {
        cfg.dbname(db);
    }
    if cfg.get_connect_timeout().is_none() {
        cfg.connect_timeout(Duration::from_secs(5));
    }
    if cfg.get_application_name().is_none() {
        cfg.application_name("pgeye-agent");
    }
    // Bound a blackholed connection at the socket level. connect_timeout only
    // covers the connect; once established, a silently-dropped path (dead NAT,
    // firewall drop, hung host) would hang a query read forever. Keepalive
    // probes catch a peer that vanished mid-wait; tcp_user_timeout caps how
    // long sent-but-unacked bytes linger. Detection lands in ~60s, so at most
    // one collection cycle stalls before the pool recycles the connection.
    cfg.keepalives(true);
    cfg.keepalives_idle(Duration::from_secs(30));
    cfg.keepalives_interval(Duration::from_secs(10));
    cfg.keepalives_retries(3);
    cfg.tcp_user_timeout(Duration::from_secs(60));
    let mgr_cfg = ManagerConfig {
        recycling_method: RecyclingMethod::Verified,
    };
    let mgr = Manager::from_config(cfg, tls.clone(), mgr_cfg);
    Pool::builder(mgr)
        .max_size(4)
        .runtime(Runtime::Tokio1)
        .create_timeout(Some(Duration::from_secs(5)))
        .wait_timeout(Some(Duration::from_secs(10)))
        .recycle_timeout(Some(Duration::from_secs(5)))
        .build()
        .context("building connection pool")
}

/// Use the bundled trust roots and any CA certificates supplied for this server.
pub fn build_tls(cfg: &ServerConfig) -> Result<MakeRustlsConnect> {
    let mut roots = RootCertStore::empty();
    roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());

    if let Some(path) = &cfg.tls_ca_file {
        add_ca_file(&mut roots, path)?;
    }

    let config = if cfg.tls_accept_invalid_certs {
        warn!(
            server = %cfg.name,
            "tls_accept_invalid_certs=true; TLS certificate verification is DISABLED"
        );
        ClientConfig::builder()
            .dangerous()
            .with_custom_certificate_verifier(Arc::new(NoCertVerification))
            .with_no_client_auth()
    } else {
        ClientConfig::builder()
            .with_root_certificates(roots)
            .with_no_client_auth()
    };

    Ok(MakeRustlsConnect::new(config))
}

/// Load the PEM bundle into the trust store and reject an empty bundle.
fn add_ca_file(roots: &mut RootCertStore, path: &Path) -> Result<()> {
    let pem =
        std::fs::read(path).with_context(|| format!("reading tls_ca_file: {}", path.display()))?;
    let initial_count = roots.len();
    for cert in CertificateDer::pem_slice_iter(&pem) {
        let cert =
            cert.with_context(|| format!("parsing PEM certificate in {}", path.display()))?;
        roots
            .add(cert)
            .with_context(|| format!("adding cert from {} to root store", path.display()))?;
    }
    if roots.len() == initial_count {
        anyhow::bail!(
            "tls_ca_file {} contained no PEM certificates",
            path.display()
        );
    }
    Ok(())
}

/// Disables certificate verification entirely. Used only when the operator
/// has explicitly set `tls_accept_invalid_certs = true`. Logs a warning at
/// construction time.
#[derive(Debug)]
struct NoCertVerification;

impl ServerCertVerifier for NoCertVerification {
    fn verify_server_cert(
        &self,
        _end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        _message: &[u8],
        _cert: &CertificateDer<'_>,
        _dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        Ok(HandshakeSignatureValid::assertion())
    }

    fn verify_tls13_signature(
        &self,
        _message: &[u8],
        _cert: &CertificateDer<'_>,
        _dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        Ok(HandshakeSignatureValid::assertion())
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![
            SignatureScheme::RSA_PKCS1_SHA256,
            SignatureScheme::RSA_PKCS1_SHA384,
            SignatureScheme::RSA_PKCS1_SHA512,
            SignatureScheme::ECDSA_NISTP256_SHA256,
            SignatureScheme::ECDSA_NISTP384_SHA384,
            SignatureScheme::ECDSA_NISTP521_SHA512,
            SignatureScheme::RSA_PSS_SHA256,
            SignatureScheme::RSA_PSS_SHA384,
            SignatureScheme::RSA_PSS_SHA512,
            SignatureScheme::ED25519,
        ]
    }
}

/// Which databases to monitor - either an explicit allow-list or
/// auto-discovery minus an exclude set.
#[derive(Clone)]
pub enum DbFilter {
    AutoExcept(HashSet<String>),
    Explicit(HashSet<String>),
}

impl DbFilter {
    pub fn from(cfg: &ServerConfig) -> Self {
        if let Some(allow) = &cfg.databases {
            DbFilter::Explicit(allow.iter().cloned().collect())
        } else {
            DbFilter::AutoExcept(cfg.databases_exclude.iter().cloned().collect())
        }
    }

    pub fn keep(&self, name: &str) -> bool {
        match self {
            DbFilter::Explicit(s) => s.contains(name),
            DbFilter::AutoExcept(s) => !s.contains(name),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // A self-signed test CA. Loading trust anchors does not check their expiry.
    const CERT: &str = "-----BEGIN CERTIFICATE-----
MIIBezCCASCgAwIBAgIUENTd0i6AD5oXbH+aApc2cG1UZ+UwCgYIKoZIzj0EAwIw
GzEZMBcGA1UEAwwQcGdleWUgdGVzdCBleHRyYTAeFw0yNjEyMDIxNzI2MDZaFw0y
NjEyMDQxNzI2MDZaMBsxGTAXBgNVBAMMEHBnZXllIHRlc3QgZXh0cmEwWTATBgcq
hkjOPQIBBggqhkjOPQMBBwNCAATDRY5BQxOZj12Dg6oJSUKnfNTsRqlSeUla1U3w
w9GfrBH3H3sbk5xeH/dxwZD3T6LxpbpPVk3Hw/1btPacauO5o0IwQDAdBgNVHQ4E
FgQU934y2VWEuVf9AL7EqXXW5nVnGgEwDwYDVR0TAQH/BAUwAwEB/zAOBgNVHQ8B
Af8EBAMCAgQwCgYIKoZIzj0EAwIDSQAwRgIhANzIUG5dmYOSjY9Jwxfv7Vs+mhQK
LvdzAEu7GlpThtZaAiEAr0xtz+fwtJCzauAbBdzpieSIbseHvdcV1Voba9sPE5g=
-----END CERTIFICATE-----
";

    fn load_bundle(contents: &str) -> Result<RootCertStore> {
        let path = std::env::temp_dir().join(format!("pgeye-{}.pem", uuid::Uuid::new_v4()));
        std::fs::write(&path, contents).unwrap();
        let mut roots = RootCertStore::empty();
        let result = add_ca_file(&mut roots, &path);
        std::fs::remove_file(path).unwrap();
        result.map(|()| roots)
    }

    #[test]
    fn loads_every_certificate_in_a_bundle() {
        let roots = load_bundle(&[CERT, CERT].concat()).unwrap();
        assert_eq!(roots.len(), 2);
    }
    /// Distinguish an unusable certificate bundle from one containing a trusted root.
    #[test]
    fn rejects_empty_bundles_and_corrupt_certificates() {
        for (bundle, error) in [
            (String::new(), "contained no PEM certificates"),
            (
                format!("{CERT}-----BEGIN CERTIFICATE-----\n!\n-----END CERTIFICATE-----\n"),
                "parsing PEM certificate",
            ),
            (
                format!("{CERT}-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n"),
                "to root store",
            ),
        ] {
            assert!(load_bundle(&bundle)
                .unwrap_err()
                .to_string()
                .contains(error));
        }
    }
}
