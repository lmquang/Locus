import SwiftUI

struct WireGuardProxySection: View {
    @EnvironmentObject private var session: SpoofSession
    @AppStorage(WireGuardProxy.preferenceKey) private var enabled = false
    @State private var running = WireGuardProxy.isRunning
    @State private var configurationURL: URL?
    @State private var errorMessage: String?

    var body: some View {
        Section {
            Toggle("Use local WireGuard proxy", isOn: $enabled)
                .disabled(!WireGuardProxy.isAvailable || session.status != .idle)
                .onChange(of: enabled) { _, value in
                    do {
                        if value {
                            try WireGuardProxy.start()
                        } else {
                            try WireGuardProxy.stop()
                        }
                    } catch {
                        errorMessage = error.localizedDescription
                    }
                    running = WireGuardProxy.isRunning
                }
            LabeledContent("Library", value: WireGuardProxy.isAvailable ? "Included (AGPLv3)" : "Not in this build")
            LabeledContent("Local UDP listener", value: running ? "Bound — not verified" : "Stopped")
            if enabled {
                Button(running ? "Stop local proxy" : "Start local proxy") {
                    do {
                        if running { try WireGuardProxy.stop() } else { try WireGuardProxy.start() }
                    } catch {
                        errorMessage = error.localizedDescription
                    }
                    running = WireGuardProxy.isRunning
                }
                .disabled(session.status != .idle)
                if let configurationURL {
                    ShareLink("Export WireGuard configuration", item: configurationURL)
                }
            }
            if let errorMessage {
                Text(errorMessage)
                    .font(.footnote)
                    .foregroundStyle(LocusTheme.statusWarn)
            }
        } header: {
            Text("WireGuard (experimental)")
        } footer: {
            Text("Requires the opt-in build and the WireGuard app. Import LocusLocal.conf, disable LocalDevVPN/NetBird on this iPhone, enable the WireGuard tunnel, then return to Locus. Start the proxy here before switching apps. Target IP is fixed to 10.7.0.1 in this mode. A bound listener does not prove GPS connectivity. Public example keys are for local loopback only. See docs/wireguard-prototype.md for setup, AGPLv3 terms, and limitations.")
        }
        .onAppear {
            running = WireGuardProxy.isRunning
            do {
                configurationURL = try WireGuardProxy.exportConfiguration()
            } catch {
                errorMessage = error.localizedDescription
            }
        }
    }
}
