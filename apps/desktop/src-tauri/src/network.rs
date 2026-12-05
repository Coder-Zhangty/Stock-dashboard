use base64::{engine::general_purpose::STANDARD, Engine};
use futures_util::{SinkExt, StreamExt};
use rustls::{
    client::{
        danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier},
        WebPkiServerVerifier,
    },
    pki_types::{CertificateDer, ServerName, UnixTime},
    ClientConfig, DigitallySignedStruct, RootCertStore, SignatureScheme,
};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
    time::Duration,
};
use tauri::{ipc::Channel, State};
use tokio::sync::mpsc;
use tokio_rustls::TlsConnector;
use tokio_util::sync::CancellationToken;
use url::Url;
use yawc::{frame::OpCode, Frame, Options, WebSocket};

#[derive(Debug)]
struct Pinned {
    web_pki: Arc<WebPkiServerVerifier>,
    pins: Vec<Vec<u8>>,
}

impl ServerCertVerifier for Pinned {
    fn verify_server_cert(
        &self,
        leaf: &CertificateDer<'_>,
        chain: &[CertificateDer<'_>],
        name: &ServerName<'_>,
        ocsp: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        let valid = self
            .web_pki
            .verify_server_cert(leaf, chain, name, ocsp, now)?;
        let (_, cert) = x509_parser::parse_x509_certificate(leaf.as_ref())
            .map_err(|_| rustls::Error::General("Invalid gateway certificate".into()))?;
        let spki = Sha256::digest(cert.tbs_certificate.subject_pki.raw);
        if self
            .pins
            .iter()
            .any(|candidate| candidate.as_slice() == spki.as_slice())
        {
            Ok(valid)
        } else {
            Err(rustls::Error::General(
                "Gateway public key pin did not match".into(),
            ))
        }
    }
    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        signature: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        self.web_pki
            .verify_tls12_signature(message, cert, signature)
    }
    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        signature: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        self.web_pki
            .verify_tls13_signature(message, cert, signature)
    }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.web_pki.supported_verify_schemes()
    }
}

pub struct Network {
    pub origin: Url,
    client: reqwest::Client,
    providers: reqwest::Client,
    tls: Arc<ClientConfig>,
    requests: Mutex<HashMap<String, CancellationToken>>,
    sockets: Mutex<HashMap<String, mpsc::Sender<Frame>>>,
}

pub fn configure() -> Result<Network, Box<dyn std::error::Error>> {
    let origin =
        Url::parse(option_env!("FIN_GATEWAY_ORIGIN").unwrap_or("https://trading.hyeroomy.com"))?;
    if origin.scheme() != "https"
        || origin.host_str().is_none()
        || origin.path() != "/"
        || !origin.username().is_empty()
        || origin.password().is_some()
        || origin.query().is_some()
        || origin.fragment().is_some()
    {
        return Err("The API gateway must be an HTTPS origin".into());
    }
    let pins = option_env!("FIN_GATEWAY_SPKI_PINS")
        .unwrap_or("")
        .split(',')
        .filter(|s| !s.trim().is_empty())
        .map(|s| STANDARD.decode(s.trim()))
        .collect::<Result<Vec<_>, _>>()?;
    if pins.iter().any(|pin| pin.len() != 32)
        || (!cfg!(debug_assertions) && (pins.len() < 2 || pins.iter().all(|pin| pin == &pins[0])))
    {
        return Err(
            "Release builds require distinct primary and backup gateway SPKI SHA-256 pins".into(),
        );
    }
    let roots = RootCertStore {
        roots: webpki_roots::TLS_SERVER_ROOTS.to_vec(),
    };
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let builder = ClientConfig::builder_with_provider(provider.clone())
        .with_safe_default_protocol_versions()?;
    let tls = if pins.is_empty() {
        builder.with_root_certificates(roots).with_no_client_auth()
    } else {
        let web_pki =
            WebPkiServerVerifier::builder_with_provider(Arc::new(roots), provider).build()?;
        builder
            .dangerous()
            .with_custom_certificate_verifier(Arc::new(Pinned { web_pki, pins }))
            .with_no_client_auth()
    };
    let client = reqwest::Client::builder()
        .use_preconfigured_tls(tls.clone())
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(100))
        .build()?;
    let providers = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(90))
        .build()?;
    Ok(Network {
        origin,
        client,
        providers,
        tls: Arc::new(tls),
        requests: Mutex::new(HashMap::new()),
        sockets: Mutex::new(HashMap::new()),
    })
}

fn valid_id(id: &str) -> Result<(), String> {
    if uuid::Uuid::parse_str(id).is_err() {
        return Err("Invalid network request ID".into());
    }
    Ok(())
}

fn at_gateway(url: &Url, origin: &Url, socket: bool) -> bool {
    url.scheme() == if socket { "wss" } else { "https" }
        && url.host_str() == origin.host_str()
        && url.port_or_known_default() == origin.port_or_known_default()
        && url.username().is_empty()
        && url.password().is_none()
        && url.fragment().is_none()
        && if socket {
            url.path() == "/ws" && url.query().is_none()
        } else {
            url.path().starts_with("/api/")
        }
}

#[derive(Clone, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum HttpEvent {
    Headers {
        status: u16,
        headers: Vec<(String, String)>,
    },
    Data {
        data: String,
    },
    End,
}

#[tauri::command]
pub async fn gateway_request(
    net: State<'_, Network>,
    id: String,
    url: String,
    method: String,
    headers: Vec<(String, String)>,
    body: Option<String>,
    provider: Option<bool>,
    channel: Channel<HttpEvent>,
) -> Result<(), String> {
    valid_id(&id)?;
    let address = Url::parse(&url).map_err(|_| "Invalid gateway URL")?;
    let provider = provider.unwrap_or(false);
    let allowed = if provider {
        let http_loopback = address.scheme() == "http"
            && matches!(
                address.host_str(),
                Some("localhost" | "127.0.0.1" | "[::1]")
            );
        address.host_str().is_some()
            && (address.scheme() == "https" || http_loopback)
            && address.username().is_empty()
            && address.password().is_none()
            && address.fragment().is_none()
            && matches!(method.as_str(), "GET" | "POST")
    } else {
        at_gateway(&address, &net.origin, false)
            && matches!(
                method.as_str(),
                "HEAD" | "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
            )
    };
    let limit = if provider { 2_000_000 } else { 48_000_000 };
    if !allowed
        || headers.len() > 40
        || body
            .as_ref()
            .is_some_and(|item| item.len() > (if provider { 2_666_668 } else { 28_000_000 }))
    {
        return Err("Invalid gateway request".into());
    }
    let client = if provider && address.origin() != net.origin.origin() {
        &net.providers
    } else {
        &net.client
    };
    let mut request = client.request(
        method
            .parse::<reqwest::Method>()
            .map_err(|_| "Invalid method")?,
        address,
    );
    for (name, value) in headers {
        let canonical = name.to_ascii_lowercase();
        if [
            "host",
            "connection",
            "content-length",
            "transfer-encoding",
            "cookie",
        ]
        .contains(&canonical.as_str())
            || canonical.starts_with("proxy-")
            || provider && ["origin", "referer"].contains(&canonical.as_str())
        {
            continue;
        }
        request = request.header(name, value);
    }
    if let Some(body) = body {
        request = request.body(STANDARD.decode(body).map_err(|_| "Invalid request body")?);
    }
    let cancel = CancellationToken::new();
    {
        let mut requests = net.requests.lock().map_err(|_| "Gateway is busy")?;
        if requests.len() >= 96 || requests.contains_key(&id) {
            return Err("Gateway is busy".into());
        }
        requests.insert(id.clone(), cancel.clone());
    }
    let transfer = async {
        let response = request
            .send()
            .await
            .map_err(|_| "Could not reach the pinned gateway")?;
        let headers = response
            .headers()
            .iter()
            .filter_map(|(name, value)| {
                value
                    .to_str()
                    .ok()
                    .map(|value| (name.to_string(), value.to_string()))
            })
            .collect();
        channel
            .send(HttpEvent::Headers {
                status: response.status().as_u16(),
                headers,
            })
            .map_err(|_| "Client disconnected")?;
        let mut body = response.bytes_stream();
        let mut size = 0;
        while let Some(part) = body.next().await {
            let bytes = part.map_err(|_| "Gateway stream was interrupted")?;
            size += bytes.len();
            if size > limit {
                return Err("Response is too large");
            }
            channel
                .send(HttpEvent::Data {
                    data: STANDARD.encode(bytes),
                })
                .map_err(|_| "Client disconnected")?;
        }
        channel
            .send(HttpEvent::End)
            .map_err(|_| "Client disconnected")
    };
    let result = tokio::select! { result = transfer => result, _ = cancel.cancelled() => Err("Request cancelled") };
    if let Ok(mut requests) = net.requests.lock() {
        requests.remove(&id);
    }
    result.map_err(String::from)
}

#[tauri::command]
pub fn cancel_gateway_request(net: State<Network>, id: String) {
    if let Ok(requests) = net.requests.lock() {
        if let Some(token) = requests.get(&id) {
            token.cancel();
        }
    }
}

#[derive(Clone, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum SocketEvent {
    Open,
    Data { data: String },
    Close { code: u16 },
}

#[tauri::command]
pub async fn connect_gateway_socket(
    net: State<'_, Network>,
    id: String,
    url: String,
    channel: Channel<SocketEvent>,
) -> Result<(), String> {
    valid_id(&id)?;
    let address = Url::parse(&url).map_err(|_| "Invalid gateway URL")?;
    if !at_gateway(&address, &net.origin, true) {
        return Err("Invalid gateway address".into());
    }
    let (output, mut incoming) = mpsc::channel(32);
    {
        let mut sockets = net.sockets.lock().map_err(|_| "Gateway is busy")?;
        if sockets.len() >= 16 || sockets.contains_key(&id) {
            return Err("Gateway is busy".into());
        }
        sockets.insert(id.clone(), output);
    }
    let run = async {
        let connector = TlsConnector::from(net.tls.clone());
        let connection = WebSocket::connect(address)
            .with_connector(connector)
            .with_options(
                Options::default()
                    .with_balanced_compression()
                    .with_max_payload_read(16_000_000),
            );
        let stream = tokio::time::timeout(Duration::from_secs(10), connection)
            .await
            .map_err(|_| "Gateway timed out")?
            .map_err(|_| "Pinned WebSocket connection failed")?;
        let (mut writer, mut reader) = stream.split();
        channel
            .send(SocketEvent::Open)
            .map_err(|_| "Client disconnected")?;
        loop {
            tokio::select! {
                output = incoming.recv() => match output {
                    Some(message) => {
                        let closing = message.opcode() == OpCode::Close;
                        writer.send(message).await.map_err(|_| "Gateway disconnected")?;
                        if closing { return Ok(1000); }
                    }
                    None => return Ok(1000)
                },
                input = reader.next() => {
                    let Some(frame) = input else { return Ok(1012); };
                    match frame.opcode() {
                        OpCode::Binary => {
                            channel.send(SocketEvent::Data { data: STANDARD.encode(frame.payload()) }).map_err(|_| "Client disconnected")?;
                        }
                        OpCode::Close => {
                            let code = frame.payload().get(..2).map(|value| u16::from_be_bytes([value[0], value[1]]));
                            return Ok(code.unwrap_or(1000));
                        }
                        _ => {}
                    }
                }
            }
        }
    };
    let code: Result<u16, &str> = run.await;
    if let Ok(mut sockets) = net.sockets.lock() {
        sockets.remove(&id);
    }
    channel
        .send(SocketEvent::Close {
            code: code.unwrap_or(1013),
        })
        .map_err(|_| "Client disconnected".into())
}

#[tauri::command]
pub fn write_gateway_socket(
    net: State<Network>,
    id: String,
    data: Option<String>,
    code: Option<u16>,
) -> Result<(), String> {
    let message = if let Some(data) = data {
        if data.len() > 24_000 {
            return Err("Gateway command is too large".into());
        }
        Frame::binary(STANDARD.decode(data).map_err(|_| "Invalid gateway frame")?)
    } else {
        let code = code.unwrap_or(1000);
        let code = if code == 1000 || (3000..5000).contains(&code) {
            code
        } else {
            1000
        };
        Frame::close(code.into(), "")
    };
    let sockets = net.sockets.lock().map_err(|_| "Gateway is busy")?;
    sockets
        .get(&id)
        .ok_or("Gateway is not open")?
        .try_send(message)
        .map_err(|_| "Gateway is busy".into())
}
