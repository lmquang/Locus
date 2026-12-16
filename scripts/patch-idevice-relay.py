#!/usr/bin/env python3
"""Apply additive relay FFI support to the pinned, external idevice checkout.

Usage: python3 scripts/patch-idevice-relay.py /absolute/path/to/idevice
The vendored archive/header are never modified by this script.
"""
from pathlib import Path
import subprocess
import sys

REVISION = "49e95846aede47a819177fcd51fcfbf92f1087a1"
root = Path(sys.argv[1]).resolve()
revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
if revision != REVISION:
    raise SystemExit("Unexpected upstream revision; refusing to patch")
path = root / "ffi/src/tunnel_provider.rs"
source = path.read_text()
if "tunnel_create_rppairing_relay" in source:
    raise SystemExit("Relay patch already present")
old = '''    use idevice::remote_pairing::connect_tls_psk_tunnel_native;

    let tunnel_port = rpc.create_tcp_listener().await?;'''
new = '''    finish_tunnel_transport(rpc, connect_addr, None).await
}

// The direct ABI and its transport remain unchanged.
async fn finish_tunnel_transport(
    rpc: &mut RemotePairingClient<impl idevice::remote_pairing::RpPairingSocketProvider>,
    connect_addr: std::net::SocketAddr,
    relay_addr: Option<std::net::SocketAddr>,
) -> Result<(idevice::tcp::handle::AdapterHandle, RsdHandshake), IdeviceError> {
    use idevice::remote_pairing::connect_tls_psk_tunnel_native;

    let tunnel_port = rpc.create_tcp_listener().await?;'''
assert source.count(old) == 1
source = source.replace(old, new)
old = '''    let tunnel_stream = run_global_timeout(|| tokio::net::TcpStream::connect(tunnel_addr))
        .await
        .map_err(|e| IdeviceError::InternalError(format!("TLS tunnel: {e}")))?;
    let tunnel = connect_tls_psk_tunnel_native(tunnel_stream, rpc.encryption_key()).await?;

    let client_ip: std::net::IpAddr = tunnel
        .info
        .client_address
        .parse()
        .map_err(|e| IdeviceError::InternalError(format!("{e}")))?;
    let server_ip: std::net::IpAddr = tunnel
        .info
        .server_address
        .parse()
        .map_err(|e| IdeviceError::InternalError(format!("{e}")))?;
    let mtu = tunnel.info.mtu as usize;
    let rsd_port = tunnel.info.server_rsd_port;

    let raw = tunnel.into_inner();
    let mut adapter = idevice::tcp::adapter::Adapter::new(Box::new(raw), client_ip, server_ip);
    adapter.set_mss(mtu.min(8192) - 60);
    let mut adapter = adapter.to_async_handle();

    let rsd_stream = adapter
        .connect(rsd_port)
        .await
        .map_err(|e| IdeviceError::InternalError(format!("{e}")))?;
    let handshake = RsdHandshake::new(rsd_stream).await?;'''
new = '''    let is_relay = relay_addr.is_some();
    let tunnel_stream = if let Some(relay) = relay_addr {
        // Connect immediately to the dynamic listener through the LCR1 relay (0ms wait).
        relay_connect(relay, tunnel_port).await?
    } else {
        run_global_timeout(|| tokio::net::TcpStream::connect(tunnel_addr))
            .await
            .map_err(|e| IdeviceError::InternalError(format!("TLS tunnel: {e}")))?
    };
    let tunnel = match connect_tls_psk_tunnel_native(tunnel_stream, rpc.encryption_key()).await {
        Ok(t) => t,
        Err(_) if is_relay => return Err(IdeviceError::InternalError("secondary-tls-handshake".into())),
        Err(e) => return Err(e),
    };

    let client_ip: std::net::IpAddr = tunnel
        .info
        .client_address
        .parse()
        .map_err(|e| IdeviceError::InternalError(format!("{e}")))?;
    let server_ip: std::net::IpAddr = tunnel
        .info
        .server_address
        .parse()
        .map_err(|e| IdeviceError::InternalError(format!("{e}")))?;
    let mtu = tunnel.info.mtu as usize;
    let rsd_port = tunnel.info.server_rsd_port;

    let raw = tunnel.into_inner();
    let mut adapter = idevice::tcp::adapter::Adapter::new(Box::new(raw), client_ip, server_ip);
    adapter.set_mss(mtu.min(8192) - 60);
    let mut adapter = adapter.to_async_handle();

    let rsd_stream = match adapter.connect(rsd_port).await {
        Ok(s) => s,
        Err(_) if is_relay => return Err(IdeviceError::InternalError("secondary-rsd-connect".into())),
        Err(e) => return Err(IdeviceError::InternalError(format!("{e}"))),
    };
    let handshake = match RsdHandshake::new(rsd_stream).await {
        Ok(h) => h,
        Err(_) if is_relay => return Err(IdeviceError::InternalError("secondary-rsd-handshake".into())),
        Err(e) => return Err(e),
    };'''
assert source.count(old) == 1
source = source.replace(old, new)
source += '''

// One TCP connection per logical stream, fixed host configured server-side.
// Only destination port is sent before forwarding; no pairing or key logging.
async fn relay_connect(
    endpoint: std::net::SocketAddr,
    port: u16,
) -> Result<tokio::net::TcpStream, IdeviceError> {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let operation = async {
        let mut stream = tokio::net::TcpStream::connect(endpoint).await
            .map_err(|_| IdeviceError::InternalError("relay-connect".into()))?;
        let mut header = [0u8; 6];
        header[..4].copy_from_slice(b"LCR1");
        header[4..].copy_from_slice(&port.to_be_bytes());
        stream.write_all(&header).await
            .map_err(|_| IdeviceError::InternalError("relay-write".into()))?;
        let status = stream.read_u8().await
            .map_err(|_| IdeviceError::InternalError("relay-status".into()))?;
        match status {
            0 => Ok(stream),
            // The only dynamic diagnostic is a u16 port, never raw protocol data.
            1 => Err(IdeviceError::InternalError(format!("relay-port-denied:{port}"))),
            2 => Err(IdeviceError::InternalError(format!("relay-upstream-failed:{port}"))),
            _ => Err(IdeviceError::InternalError("relay-invalid-status".into())),
        }
    };
    tokio::time::timeout(std::time::Duration::from_secs(15), operation).await
        .map_err(|_| IdeviceError::InternalError("relay-timeout".into()))?
}

/// Creates an RPPairing tunnel through an explicitly selected Locus relay.
/// Existing direct entry points and ownership are unchanged.
///
/// # Safety
/// All non-optional pointers must be valid, as in tunnel_create_rppairing.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn tunnel_create_rppairing_relay(
    addr: *const idevice_sockaddr,
    addr_len: idevice_socklen_t,
    hostname: *const c_char,
    pairing_file: *mut RpPairingFileHandle,
    pin_callback: Option<extern "C" fn(context: *mut c_void) -> *const c_char>,
    pin_context: *mut c_void,
    out_adapter: *mut *mut AdapterHandle,
    out_handshake: *mut *mut RsdHandshakeHandle,
) -> *mut IdeviceFfiError {
    if addr.is_null() || hostname.is_null() || pairing_file.is_null()
        || out_adapter.is_null() || out_handshake.is_null() {
        return ffi_err!(IdeviceError::FfiInvalidArg);
    }
    let endpoint = match crate::util::c_socket_to_rust(addr as *const SockAddr, addr_len) {
        Ok(value) => value,
        Err(error) => return ffi_err!(error),
    };
    let host = match unsafe { CStr::from_ptr(hostname) }.to_str() {
        Ok(value) => value.to_owned(),
        Err(_) => return ffi_err!(IdeviceError::FfiInvalidString),
    };
    let pairing = unsafe { &mut (*pairing_file).0 };
    let context = PinCtx(pin_context);
    let result = run_sync_local(async {
        let stream = relay_connect(endpoint, 49152).await?;
        let mut rpc = RemotePairingClient::new(RpPairingSocket::new(stream), &host);
        rpc.connect(pairing, async || get_pin(pin_callback, &context)).await?;
        finish_tunnel_transport(&mut rpc, endpoint, Some(endpoint)).await
    });
    match result {
        Ok((adapter, handshake)) => {
            write_result(adapter, handshake, out_adapter, out_handshake);
            null_mut()
        }
        Err(error) => ffi_err!(error),
    }
}
'''
path.write_text(source)
print("Applied additive relay connector; no vendor artifacts changed")
