# NetBird GPS Location Simulation Solution (NB10)

Updated: 2026-12-16.

## Summary

Locus can perform real iOS GPS location simulation (Teleport and Clear) on a physical iPhone while NetBird VPN stays enabled and LocalDevVPN stays disabled. The working architecture (diagnostic build **NB10**) uses an opt-in `LCR1` TCP relay on a single NetBird router peer to carry both the initial RPPairing connection (TCP `49152`) and the immediate secondary TLS-PSK tunnel connection on the ephemeral port allocated by iOS `remoted`.

## Why Previous Approaches Failed

Apple's `remoted` / `RPPairing` developer tunnel requires two sequential TCP connections:

1. Initial pairing on TCP `49152`, which calls `createListener` and returns a dynamic ephemeral TCP port (`49152–65535`).
2. A secondary TLS-PSK connection to that dynamic port, followed by CDTunnel, RSD, RemoteXPC, and DVT location simulation.

Controlled device experiments isolated why simpler transports failed:

| Build | Secondary target | Observed result | Conclusion |
|---|---|---|---|
| **NB4** | Fixed-49152 relay | `secondary-tunnel-connect` (code 16/0) | Fixed-port relay cannot carry the dynamic secondary port. |
| **NB6** | Router -> iPhone overlay IP after manual ACL approval (~20–40s) | `upstream connect failed: refused` | `remoted`'s dynamic listener expired during manual dashboard edit and network-map propagation. |
| **NB8** | On-device `::1` and `127.0.0.1` (0ms delay) | `secondary-loopback:v6-refused,v4-refused` | `remoted` does not bind the secondary listener to loopback (`::1` / `127.0.0.1`). |
| **NB9** | On-device self-connect to iPhone's own NetBird overlay IP (0ms delay) | `secondary-self:timeout` | NetBird's iOS `utun` (`NEPacketTunnelProvider`) blackholes self-destined packets rather than reflecting them like LocalDevVPN. |
| **NB10** | Immediate (0ms delay) `LCR1` relay with pre-authorized unidirectional `49152–65535` ACL | **Teleport and Clear succeeded** | Immediate inbound connection from the router peer reaches `remoted`'s listener before expiry and completes TLS-PSK, RSD, RemoteXPC, and DVT location simulation. |

## Working Architecture (NB10)

```text
Locus on iPhone (<iphone-overlay-ip>)
  |--[1] TCP -> <router-overlay-ip>:49152  (LCR1 + 49152)  --> NetBird Router Relay --> <iphone-overlay-ip>:49152 (remoted RPPairing)
  |                                                                                       |-> createListener() -> dynamic port P
  |--[2] TCP -> <router-overlay-ip>:49152  (LCR1 + P)      --> NetBird Router Relay --> <iphone-overlay-ip>:P     (remoted TLS-PSK/CDTunnel/RSD/DVT)
```

### 1. Opt-in iOS Client Connector (`LOCUS_NETBIRD_RELAY`)

- **Source patch**: `scripts/patch-idevice-relay.py` applies an additive `tunnel_create_rppairing_relay` entry point to pinned upstream `idevice` (`49e95846aede47a819177fcd51fcfbf92f1087a1`). The vendored `Vendor/idevice` archive and the direct `tunnel_create_rppairing` ABI remain unchanged.
- **Wire framing (`LCR1`)**: Each logical connection sends a 6-byte header (`b"LCR1"` + big-endian `u16` destination port) to the configured relay endpoint (`<router-overlay-ip>:49152`) and reads a 1-byte status (`0` connected, `1` denied, `2` upstream failed) before exchanging protocol bytes.
- **Immediate secondary connect**: Right after `rpc.create_tcp_listener()` returns `tunnel_port`, `finish_tunnel_transport` calls `relay_connect(relay, tunnel_port)` with zero manual-approval wait (15-second connect deadline).
- **Bounded diagnostics**: `Locus/Engine/LocationEngine.swift` classifies only fixed, allowlisted ASCII prefixes (including `relay-*`, `secondary-tls-handshake`, `secondary-rsd-connect`, and `secondary-rsd-handshake`). Raw FFI error strings and pairing material are never copied, logged, or displayed.

### 2. Bounded Router-Side Relay

- **Implementation**: `scripts/netbird_tcp_relay.py` (covered by `scripts/test_netbird_tcp_relay.py`).
- **Deployment**: Runs in the NetBird router Pod's network namespace as a short-lived ephemeral `python:3.12-alpine` container with a restricted security context (`runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `RuntimeDefault` seccomp).
- **Runtime config for NB10**:
  - `bind="<router-overlay-ip>"`, `port=49152`
  - `source="<iphone-overlay-ip>"`, `upstream="<iphone-overlay-ip>"` (server-side fixed; client cannot choose host)
  - `connect_by_port=True`, `allowed_ports=frozenset(range(49152, 65536))`
  - `max_connections=4`, `idle_timeout=180`, `connection_lifetime=600`, `service_lifetime=900` (auto-expiry)
  - Zero payload logging; pairing files and private keys remain on the iPhone. (Note: RPPairing handshake bytes transit the relay, even though each NetBird leg is encrypted in transit.)

### 3. Scoped NetBird Access Control Policies

Both policies apply strictly between the single NetBird router peer group (`<router-group>`) and the single iPhone peer group (`<iphone-group>`):

1. **Pairing policy**: **Bidirectional** TCP `49152` (iPhone -> router relay, and router relay -> iPhone `remoted`).
2. **Secondary tunnel policy**: **Unidirectional** (router -> iPhone only) TCP `49152–65535` (router relay -> iPhone dynamic TLS-PSK listener).

## Build and Verification

```sh
# 1. Patch and build pinned external idevice checkout (HEAD 49e95846aede47a819177fcd51fcfbf92f1087a1)
python3 scripts/patch-idevice-relay.py /absolute/path/to/idevice
cd /absolute/path/to/idevice
cargo +nightly build --locked --release --target aarch64-apple-ios -p idevice-ffi --no-default-features --features full,ring

# 2. Verify Swift diagnostic classifier and build isolated unsigned NB10 IPA (from Locus repo root)
python3 scripts/build-netbird-relay-ipa.py /absolute/path/to/idevice
python3 -m unittest discover -s scripts -p test_netbird_tcp_relay.py -v
git diff --check
```

NB10 build artifact: `outputs/Locus-NetBird-Relay-NB10.ipa` (unsigned, re-sign with Sideloadly).
Patched `libidevice_ffi.a` SHA-256: `0a8b559c4b691f8999467f9fdd2ab87ae5329308de3bf76a725891463dc224b6`.

## Operational & Cleanup Rules

1. Always clear any active simulated location in Locus (tap **Stop**) **before** stopping the relay or disabling NetBird ACLs. Note: Apple Maps may cache the last simulated coordinate briefly until iOS acquires a fresh GPS/Wi-Fi fix.
2. Disable temporary NetBird ACL policies and send `SIGTERM` to the ephemeral relay container when finished.
3. Do not restart the router Deployment to clear terminated ephemeral container records.
