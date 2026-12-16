import Foundation

// Run with the LocationEngineError declaration extracted from LocationEngine.swift.
@main
struct DiagnosticChecks {
    static func main() {
        let failure = LocationEngineError.libraryFailure(
            stage: "rppairing-tunnel-create", code: 42, subcode: -7
        ).localizedDescription
        precondition(failure.contains("rppairing-tunnel-create"))
        precondition(failure.contains("code=42, subcode=-7"))
        precondition(failure.contains("NB10"))
        let stage = "rppairing-tunnel-create"
        precondition(LocationEngineError.diagnosticStage(stage, message: nil) == stage)
        for (message, expected) in [
            ("TLS tunnel: sensitive endpoint", "secondary-tunnel-connect"),
            ("connect: sensitive endpoint", "initial-tcp-connect"),
            ("InternalError(\"TLS tunnel: sensitive endpoint\")", "secondary-tunnel-connect"),
            ("InternalError(\"connect: sensitive endpoint\")", "initial-tcp-connect"),
            ("InternalError(\"unknown sensitive message\")", stage),
            ("InternalError(\"TLS", stage),
            ("InternalError(\"unrelated TLS tunnel: text\")", stage),
            ("InternalError(\"relay-port-denied:55001\")", "relay-port-denied (port 55001)"),
            ("InternalError(\"relay-upstream-failed:65535\")", "relay-upstream-failed (port 65535)"),
            ("InternalError(\"relay-port-denied:0\")", stage),
            ("InternalError(\"relay-port-denied:65536\")", stage),
            ("InternalError(\"relay-port-denied:999999\")", stage),
            ("InternalError(\"relay-port-denied:12secret\")", stage),
            ("InternalError(\"relay-port-denied:", stage),
            ("InternalError(\"secondary-loopback-connect\")", "secondary-loopback-connect"),
            ("InternalError(\"secondary-loopback:v6-refused,v4-timeout\")", "secondary-loopback:v6-refused,v4-timeout"),
            ("InternalError(\"secondary-loopback:v6-secret,v4-timeout\")", stage),
            ("InternalError(\"secondary-self:refused\")", "secondary-self:refused"),
            ("InternalError(\"secondary-self:timeout\")", "secondary-self:timeout"),
            ("InternalError(\"secondary-self:none\")", "secondary-self:none"),
            ("InternalError(\"secondary-self:secret\")", stage),
            ("InternalError(\"secondary-tls-handshake\")", "secondary-tls-handshake"),
            ("InternalError(\"secondary-rsd-connect\")", "secondary-rsd-connect"),
            ("InternalError(\"secondary-rsd-handshake\")", "secondary-rsd-handshake"),
            ("InternalError(\"relay-timeout\")", "relay-timeout"),
            ("", stage),
            ("TLS", stage),
            ("TLS tunnel", stage),
            ("unknown sensitive message", stage),
            ("prefix TLS tunnel: error", stage),
        ] {
            message.withCString { pointer in
                precondition(LocationEngineError.diagnosticStage(stage, message: pointer) == expected)
                precondition(LocationEngineError.diagnosticStage("location-set", message: pointer) == "location-set")
            }
        }
        precondition(!LocationEngineError.tunnelCreate.localizedDescription.contains("Is LocalDevVPN connected"))
        precondition(LocationEngineError.from(code: 3).localizedDescription == LocationEngineError.tunnelCreate.localizedDescription)
        precondition(LocationEngineError.from(code: 2).localizedDescription == LocationEngineError.pairingRead.localizedDescription)
        print("Location diagnostic formatting checks passed")
    }
}
