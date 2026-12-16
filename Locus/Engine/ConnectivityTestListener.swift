import Combine
import Foundation
import Network

/// Short-lived reachability probe only: no relay, request parsing, or device services.
/// Listener callbacks and observable state are confined to the main queue.
@MainActor
final class ConnectivityTestListener: ObservableObject {
    static let port: UInt16 = 51821
    static let duration: TimeInterval = 120

    @Published private(set) var status = "Stopped"
    @Published private(set) var isStarted = false
    @Published private(set) var acceptedConnections = 0

    private var listener: NWListener?
    private var connections: [UUID: NWConnection] = [:]
    private var timeoutTask: Task<Void, Never>?
    private var generation = UUID()

    func start() {
        guard !isStarted else { return }
        let token = UUID()
        generation = token
        acceptedConnections = 0
        status = "Starting…"
        do {
            guard let port = NWEndpoint.Port(rawValue: Self.port) else { return }
            let listener = try NWListener(using: .tcp, on: port)
            self.listener = listener
            isStarted = true
            listener.stateUpdateHandler = { [weak self] state in
                Task { @MainActor [weak self] in
                    guard let self, self.generation == token else { return }
                    switch state {
                    case .ready:
                        self.status = "Listening on TCP \(Self.port)"
                    case .waiting(let error):
                        self.status = "Waiting: \(error.localizedDescription)"
                    case .failed(let error):
                        self.stop(reason: "Failed: \(error.localizedDescription)")
                    default:
                        break
                    }
                }
            }
            listener.newConnectionHandler = { [weak self] connection in
                Task { @MainActor [weak self] in
                    guard let self, self.generation == token, self.isStarted else {
                        connection.cancel()
                        return
                    }
                    self.accept(connection)
                }
            }
            listener.start(queue: .main)
            timeoutTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(Self.duration * 1_000_000_000))
                guard !Task.isCancelled, let self, self.generation == token else { return }
                self.stop(reason: "Stopped — 2-minute limit reached")
            }
        } catch {
            stop(reason: "Failed: \(error.localizedDescription)")
        }
    }

    func stop(reason: String = "Stopped") {
        generation = UUID()
        timeoutTask?.cancel()
        timeoutTask = nil
        listener?.stateUpdateHandler = nil
        listener?.newConnectionHandler = nil
        listener?.cancel()
        listener = nil
        for connection in connections.values {
            connection.stateUpdateHandler = nil
            connection.cancel()
        }
        connections.removeAll()
        isStarted = false
        status = reason
    }

    private func accept(_ connection: NWConnection) {
        guard connections.count < 4 else {
            connection.cancel()
            return
        }
        let id = UUID()
        let token = generation
        connections[id] = connection
        acceptedConnections += 1
        connection.stateUpdateHandler = { [weak self, weak connection] state in
            Task { @MainActor [weak self, weak connection] in
                guard let self, let connection, self.generation == token else { return }
                switch state {
                case .ready:
                    // Fixed, non-sensitive greeting. Never read or forward inbound bytes.
                    connection.send(content: Data("Locus connectivity test OK\n".utf8), completion: .contentProcessed { [weak self] _ in
                        Task { @MainActor [weak self] in
                            self?.close(id, generation: token)
                        }
                    })
                case .failed, .cancelled:
                    self.close(id, generation: token)
                default:
                    break
                }
            }
        }
        connection.start(queue: .main)
        // Bound lifetime even if the remote client never completes its handshake.
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            self?.close(id, generation: token)
        }
    }

    private func close(_ id: UUID, generation token: UUID) {
        guard generation == token, let connection = connections.removeValue(forKey: id) else { return }
        connection.stateUpdateHandler = nil
        connection.cancel()
    }
}
