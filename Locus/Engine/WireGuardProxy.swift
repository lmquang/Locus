import Foundation
#if canImport(EMProxy)
import EMProxy
#endif

/// Optional experimental transport. All lifecycle operations use the same lock.
/// A bound UDP socket is not proof of a working WireGuard/developer handshake.
enum WireGuardProxy {
    static let preferenceKey = "locus.experimentalWireGuard"
    static let endpoint = "127.0.0.1:51820"
    private static let lock = NSLock()
    private static var running = false

    static var isAvailable: Bool {
        #if canImport(EMProxy)
        return true
        #else
        return false
        #endif
    }

    static var isEnabled: Bool { UserDefaults.standard.bool(forKey: preferenceKey) }

    static var isRunning: Bool {
        lock.lock()
        defer { lock.unlock() }
        return running
    }

    enum ProxyError: LocalizedError {
        case unavailable
        case start(Int32)
        case stop(Int32)

        var errorDescription: String? {
            switch self {
            case .unavailable:
                return "This build has no em_proxy library. Follow docs/wireguard-prototype.md to build the experimental variant."
            case .start(let code):
                return "Local WireGuard proxy failed to start (\(code)). Check that UDP port 51820 is free."
            case .stop(let code):
                return "Local WireGuard proxy stopped with an error (\(code)). Restart Locus before retrying."
            }
        }
    }

    static func start() throws {
        lock.lock()
        defer { lock.unlock() }
        guard !running else { return }
        #if canImport(EMProxy)
        let result = endpoint.withCString { start_emotional_damage($0) }
        guard result == 0 else { throw ProxyError.start(result) }
        running = true
        #else
        throw ProxyError.unavailable
        #endif
    }

    static func stop() throws {
        lock.lock()
        defer { lock.unlock() }
        guard running else { return }
        #if canImport(EMProxy)
        let result = stop_emotional_damage()
        running = false
        guard result == 0 else { throw ProxyError.stop(result) }
        #endif
    }

    // Public upstream example keys, matching the pinned library's compiled-in keys.
    // Not private credentials and NOT a configuration for an Internet-facing VPN.
    // No DNS override or default route: only this experimental local subnet.
    static let configuration = """
    [Interface]
    PrivateKey = AIIeeUDvk3NeAFJ9BWCQvPJize/9WZibMnGJ/0rt5k4=
    Address = 10.7.0.10/24

    [Peer]
    PublicKey = kHDoekeYhBvfW9a9UQ+UCmpbG423eejTjcjW+DT+JF0=
    AllowedIPs = 10.7.0.0/24
    Endpoint = 127.0.0.1:51820
    PersistentKeepalive = 25
    """

    static func exportConfiguration() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("LocusLocal.conf")
        try (configuration + "\n").write(to: url, atomically: true, encoding: .utf8)
        return url
    }
}
