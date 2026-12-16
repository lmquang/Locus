import Foundation
import idevice

enum LocationEngineError: LocalizedError {
    case invalidIP
    case pairingRead
    case tunnelCreate
    case remoteServer
    case simulationCreate
    case locationSet
    case locationClear
    case notActive
    case libraryFailure(stage: String, code: Int32, subcode: Int32)

    var errorDescription: String? {
        switch self {
        case .invalidIP: return "Tunnel IP is invalid. Check Settings → Tunnel IP (usually 10.7.0.1)."
        case .pairingRead: return "Could not read the RPPairing file. Generate one with idevice_pair in RPPairing mode."
        case .tunnelCreate: return "Could not open the developer tunnel. Check the configured endpoint, transport, and developer pairing."
        case .remoteServer: return "Connected to the tunnel but RemoteXPC handshake failed."
        case .simulationCreate: return "Could not open Apple’s location simulation service."
        case .locationSet: return "Failed to set simulated coordinates."
        case .locationClear: return "Failed to clear simulated location."
        case .notActive: return "No active simulation session."
        case .libraryFailure(let stage, let code, let subcode):
            return "Developer connection failed at \(stage). idevice code=\(code), subcode=\(subcode). Check the configured endpoint and transport; this does not prove LocalDevVPN is required. Diagnostic build NB10."
        }
    }

    /// Match only fixed, bounded ASCII prefixes; unknown messages stay opaque.
    static func diagnosticStage(_ stage: String, message: UnsafePointer<CChar>?) -> String {
        guard stage == "rppairing-tunnel-create", let message else { return stage }
        // Parse only a bounded numeric port after a known fixed relay prefix.
        for (prefix, label) in [
            ("InternalError(\"relay-port-denied:", "relay-port-denied"),
            ("InternalError(\"relay-upstream-failed:", "relay-upstream-failed"),
        ] {
            var matches = true
            for (offset, byte) in prefix.utf8.enumerated() {
                let actual = message[offset]
                if actual == 0 || UInt8(bitPattern: actual) != byte {
                    matches = false
                    break
                }
            }
            if !matches { continue }
            var port = 0
            var digits = 0
            for offset in prefix.utf8.count..<(prefix.utf8.count + 6) {
                let byte = message[offset]
                if byte == 34, digits > 0, port > 0, port <= 65535 {
                    return "\(label) (port \(port))"
                }
                guard byte >= 48, byte <= 57, digits < 5 else { return stage }
                port = port * 10 + Int(byte - 48)
                digits += 1
            }
            return stage
        }
        let selfPrefixes = ["refused", "denied", "network", "timeout", "none"].map { category in
            let label = "secondary-self:\(category)"
            return ("InternalError(\"\(label)\")", label)
        }
        let loopbackPrefixes = ["refused", "denied", "network", "timeout"].flatMap { v6 in
            ["refused", "denied", "network", "timeout"].map { v4 in
                let label = "secondary-loopback:v6-\(v6),v4-\(v4)"
                return ("InternalError(\"\(label)\")", label)
            }
        }
        let prefixes = selfPrefixes + loopbackPrefixes + [
            ("InternalError(\"secondary-tls-handshake\")", "secondary-tls-handshake"),
            ("InternalError(\"secondary-rsd-connect\")", "secondary-rsd-connect"),
            ("InternalError(\"secondary-rsd-handshake\")", "secondary-rsd-handshake"),
            ("InternalError(\"relay-connect\")", "relay-connect"),
            ("InternalError(\"relay-write\")", "relay-write"),
            ("InternalError(\"relay-status\")", "relay-status"),
            ("InternalError(\"relay-timeout\")", "relay-timeout"),
            ("InternalError(\"relay-invalid-status\")", "relay-invalid-status"),
            ("InternalError(\"secondary-loopback-connect", "secondary-loopback-connect"),
            ("TLS tunnel:", "secondary-tunnel-connect"),
            ("connect:", "initial-tcp-connect"),
            // ffi_err! uses Rust Debug formatting, not Display formatting.
            ("InternalError(\"TLS tunnel:", "secondary-tunnel-connect"),
            ("InternalError(\"connect:", "initial-tcp-connect"),
        ]
        for (prefix, label) in prefixes {
            var matches = true
            for (offset, byte) in prefix.utf8.enumerated() {
                let actual = message[offset]
                if actual == 0 || UInt8(bitPattern: actual) != byte {
                    matches = false
                    break
                }
            }
            if matches { return label }
        }
        return stage
    }

    static func from(code: Int32) -> LocationEngineError {
        switch code {
        case 1: return .invalidIP
        case 2: return .pairingRead
        case 3: return .tunnelCreate
        case 9: return .remoteServer
        case 10: return .simulationCreate
        case 11: return .locationSet
        case 12: return .locationClear
        default: return .locationSet
        }
    }
}

/// Thin Swift wrapper around idevice’s DVT location simulation (injects into locationd).
enum LocationEngine {
    private static let queue = DispatchQueue(label: "com.chrismack.locus.location", qos: .userInitiated)

    private static var adapter: OpaquePointer?
    private static var handshake: OpaquePointer?
    private static var remoteServer: OpaquePointer?
    private static var locationSimulation: OpaquePointer?

    // Accessed only on queue; never retain raw FFI messages or pairing data.
    private static var operationFailure: LocationEngineError?

    private static func consumeError(_ error: UnsafeMutablePointer<IdeviceFfiError>, stage: String) {
        // Classify known FFI prefixes locally. Never copy, display or log the raw message.
        let diagnosticStage = LocationEngineError.diagnosticStage(
            stage, message: error.pointee.message
        )
        operationFailure = .libraryFailure(
            stage: diagnosticStage, code: error.pointee.code, subcode: error.pointee.sub_code
        )
        idevice_error_free(error)
    }

    private static let ok: Int32 = 0
    private static let invalidIP: Int32 = 1
    private static let pairingRead: Int32 = 2
    private static let tunnelCreate: Int32 = 3
    private static let remoteServerCode: Int32 = 9
    private static let simulationCreate: Int32 = 10
    private static let locationSet: Int32 = 11
    private static let locationClear: Int32 = 12

    static var isSessionActive: Bool { locationSimulation != nil }

    static func set(latitude: Double, longitude: Double, pairingPath: String, deviceIP: String) -> Result<Void, LocationEngineError> {
        var result: Result<Void, LocationEngineError> = .failure(.locationSet)
        queue.sync {
            operationFailure = nil
            let code = setLocked(latitude: latitude, longitude: longitude, pairingPath: pairingPath, deviceIP: deviceIP)
            result = code == ok ? .success(()) : .failure(operationFailure ?? .from(code: code))
            operationFailure = nil
        }
        return result
    }

    static func clear() -> Result<Void, LocationEngineError> {
        var result: Result<Void, LocationEngineError> = .failure(.notActive)
        queue.sync {
            operationFailure = nil
            let code = clearLocked()
            result = code == ok ? .success(()) : .failure(operationFailure ?? .from(code: code))
            operationFailure = nil
        }
        return result
    }

    private static func cleanup() {
        if let locationSimulation {
            location_simulation_free(locationSimulation)
            self.locationSimulation = nil
        }
        if let remoteServer {
            remote_server_free(remoteServer)
            self.remoteServer = nil
        }
        if let handshake {
            rsd_handshake_free(handshake)
            self.handshake = nil
        }
        if let adapter {
            adapter_free(adapter)
            self.adapter = nil
        }
    }

    private static func setLocked(latitude: Double, longitude: Double, pairingPath: String, deviceIP: String) -> Int32 {
        if let locationSimulation {
            if let err = location_simulation_set(locationSimulation, latitude, longitude) {
                consumeError(err, stage: "location-update")
                cleanup()
            } else {
                return ok
            }
        }
        // A failed update may retry with a fresh session; report the new attempt only.
        operationFailure = nil

        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = in_port_t(49152).bigEndian
        let inetResult = deviceIP.withCString { inet_pton(AF_INET, $0, &address.sin_addr) }
        guard inetResult == 1 else { return invalidIP }

        var pairingHandle: OpaquePointer?
        if let pairingError = pairingPath.withCString({ rp_pairing_file_read($0, &pairingHandle) }) {
            consumeError(pairingError, stage: "pairing-file-read")
            return pairingRead
        }
        guard let pairingHandle else { return pairingRead }
        defer { rp_pairing_file_free(pairingHandle) }

        let providerError = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                #if LOCUS_NETBIRD_RELAY
                tunnel_create_rppairing_relay(
                    $0,
                    socklen_t(MemoryLayout<sockaddr_in>.stride),
                    "LocusLocation",
                    pairingHandle,
                    nil,
                    nil,
                    &adapter,
                    &handshake
                )
                #else
                tunnel_create_rppairing(
                    $0,
                    socklen_t(MemoryLayout<sockaddr_in>.stride),
                    "LocusLocation",
                    pairingHandle,
                    nil,
                    nil,
                    &adapter,
                    &handshake
                )
                #endif
            }
        }
        if let providerError {
            consumeError(providerError, stage: "rppairing-tunnel-create")
            cleanup()
            return tunnelCreate
        }

        if let remoteServerError = remote_server_connect_rsd(adapter, handshake, &remoteServer) {
            consumeError(remoteServerError, stage: "remotexpc-connect")
            cleanup()
            return remoteServerCode
        }

        if let simError = location_simulation_new(remoteServer, &locationSimulation) {
            consumeError(simError, stage: "location-service-create")
            cleanup()
            return simulationCreate
        }
        // location_simulation_new consumes/owns remote server lifecycle alongside handle
        remoteServer = nil

        if let setError = location_simulation_set(locationSimulation, latitude, longitude) {
            consumeError(setError, stage: "location-set")
            cleanup()
            return locationSet
        }
        return ok
    }

    private static func clearLocked() -> Int32 {
        guard let locationSimulation else { return locationClear }
        let err = location_simulation_clear(locationSimulation)
        cleanup()
        if let err {
            consumeError(err, stage: "location-clear")
            return locationClear
        }
        return ok
    }
}
