import SwiftUI

struct ConnectivityTestSection: View {
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var probe = ConnectivityTestListener()

    var body: some View {
        Section {
            LabeledContent("Status", value: probe.status)
            LabeledContent("TCP port", value: String(ConnectivityTestListener.port))
            LabeledContent("Connections accepted", value: String(probe.acceptedConnections))
            Button(probe.isStarted ? "Stop test listener" : "Start test listener") {
                if probe.isStarted {
                    probe.stop()
                } else {
                    probe.start()
                }
            }
            .accessibilityIdentifier("connectivityTest.toggle")
        } header: {
            Text("NetBird connectivity test")
        } footer: {
            Text("Keep NetBird connected and this screen open. The test listens on available network interfaces, including Wi-Fi; it is not restricted to NetBird. It only returns a fixed test greeting and never accesses pairing or GPS. It stops after 2 minutes, when you leave this screen, or when the app becomes inactive. A successful test proves inbound app connectivity only, not access to the iOS developer service.")
        }
        .onDisappear { probe.stop() }
        .onChange(of: scenePhase) { _, phase in
            if phase != .active {
                probe.stop(reason: "Stopped — app is not active")
            }
        }
    }
}
