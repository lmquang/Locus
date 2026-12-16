#!/usr/bin/env python3
"""Bounded fixed-target TCP relay; never logs payloads or reads pairing files."""

import asyncio
import contextlib
import signal
import time
from pathlib import Path
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    """Explicit single-peer transport limits."""

    bind: str = "100.64.0.1"
    port: int = 49152
    source: str = "100.64.0.2"
    upstream: str = "100.64.0.2"
    upstream_port: int = 49152
    connect_by_port: bool = False
    allowed_ports: frozenset[int] = frozenset({49152})
    approval_directory: str | None = None
    operator_signal_approval: bool = False
    approval_timeout: float = 150
    connect_timeout: float = 5
    idle_timeout: float = 30
    connection_lifetime: float = 120
    service_lifetime: float = 900
    max_connections: int = 4


class Relay:
    """Forward bytes with backpressure, shared idle deadline and half-close."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.tasks: set[asyncio.Task[None]] = set()
        self.server: asyncio.Server | None = None
        self.stop = asyncio.Event()
        self.pending_ports: set[int] = set()
        self.pending_approvals: dict[int, asyncio.Event] = {}

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Reject unapproved sources before opening the fixed upstream."""
        task = asyncio.current_task()
        assert task is not None
        peer = writer.get_extra_info("peername")
        upstream_writer: asyncio.StreamWriter | None = None
        pumps: list[asyncio.Task[None]] = []
        if not peer or peer[0] != self.config.source or len(self.tasks) >= self.config.max_connections:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            return
        self.tasks.add(task)
        last_activity = time.monotonic()

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            nonlocal last_activity
            while data := await src.read(65536):
                last_activity = time.monotonic()
                dst.write(data)
                await dst.drain()
                last_activity = time.monotonic()
            if dst.can_write_eof():
                dst.write_eof()
                await dst.drain()

        try:
            target_port = self.config.upstream_port
            if self.config.connect_by_port:
                # LCR1 + big-endian u16. No client-selected host is accepted.
                header = await asyncio.wait_for(reader.readexactly(6), self.config.connect_timeout)
                target_port = int.from_bytes(header[4:6], "big")
                if header[:4] != b"LCR1" or target_port == 0:
                    writer.write(b"\x01")
                    await writer.drain()
                    return
                if target_port not in self.config.allowed_ports:
                    if not await self.await_approval(target_port):
                        writer.write(b"\x01")
                        await writer.drain()
                        return
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(self.config.upstream, target_port),
                    self.config.connect_timeout,
                )
            except (OSError, TimeoutError) as error:
                # Fixed categories only: never render the exception or payload.
                if isinstance(error, TimeoutError):
                    category = "timeout"
                elif isinstance(error, ConnectionRefusedError):
                    category = "refused"
                else:
                    category = "network-error"
                print(f"upstream connect failed: {category}", flush=True)
                if self.config.connect_by_port:
                    writer.write(b"\x02")
                    await writer.drain()
                raise
            if self.config.connect_by_port:
                writer.write(b"\x00")
                await writer.drain()
            last_activity = time.monotonic()
            pumps = [
                asyncio.create_task(pump(reader, upstream_writer)),
                asyncio.create_task(pump(upstream_reader, writer)),
            ]
            deadline = time.monotonic() + self.config.connection_lifetime
            pending = set(pumps)
            while pending:
                remaining = min(
                    deadline - time.monotonic(),
                    self.config.idle_timeout - (time.monotonic() - last_activity),
                )
                if remaining <= 0:
                    break
                done, pending = await asyncio.wait(
                    pending, timeout=min(remaining, 1), return_when=asyncio.FIRST_COMPLETED
                )
                for finished in done:
                    finished.result()
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            # Deliberately omit exception messages, endpoints and payloads.
            print("connection ended: transport error", flush=True)
        finally:
            self.tasks.discard(task)
            for stream in (writer, upstream_writer):
                if stream is not None:
                    stream.close()
                    # Bound teardown even if the peer does not finish TCP close.
                    stream.transport.abort()
            for pump_task in pumps:
                pump_task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)

    async def await_approval(self, port: int) -> bool:
        """Pause this live request; only a local operator can approve its exact port.

        The request marker contains a port number only. The directory is ephemeral,
        not exposed through the relay protocol or a network management endpoint.
        """
        if self.config.operator_signal_approval:
            # SIGUSR1 is issued only by the operator after verifying the sole
            # pending port and applying its exact ACL. Ambiguous requests fail closed.
            if self.pending_approvals:
                return False
            event = asyncio.Event()
            self.pending_approvals[port] = event
            print(f"pending secondary port {port}; waiting for local approval", flush=True)
            try:
                await asyncio.wait_for(event.wait(), self.config.approval_timeout)
                return True
            except TimeoutError:
                return False
            finally:
                self.pending_approvals.pop(port, None)
        if self.config.approval_directory is None or port in self.pending_ports:
            return False
        self.pending_ports.add(port)
        directory = Path(self.config.approval_directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        request = directory / f"request-{port}"
        approval = directory / f"approve-{port}"
        # Never reuse an approval from a previous session.
        approval.unlink(missing_ok=True)
        request.write_text(str(port))
        print(f"pending secondary port {port}; waiting for local approval", flush=True)
        deadline = time.monotonic() + self.config.approval_timeout
        try:
            while time.monotonic() < deadline:
                if approval.exists():
                    approval.unlink(missing_ok=True)
                    return True
                await asyncio.sleep(0.1)
            return False
        finally:
            self.pending_ports.discard(port)
            request.unlink(missing_ok=True)
            approval.unlink(missing_ok=True)

    def approve_pending(self) -> None:
        """Approve only a sole live request; signals cannot pre-authorize ports."""
        if len(self.pending_approvals) == 1:
            next(iter(self.pending_approvals.values())).set()

    async def run(self) -> None:
        """Stop accepting and cancel active connections at service expiry."""
        self.server = await asyncio.start_server(
            self.handle, self.config.bind, self.config.port, limit=65536
        )
        print("relay ready; automatic expiry enabled; payload logging disabled", flush=True)
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), self.config.service_lifetime)
        finally:
            self.server.close()
            await self.server.wait_closed()
            active = list(self.tasks)
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)
            print("relay stopped", flush=True)


async def main() -> None:
    """Run the production fixed-target configuration without CLI overrides."""
    relay = Relay(Config())
    loop = asyncio.get_running_loop()
    if relay.config.operator_signal_approval:
        loop.add_signal_handler(signal.SIGUSR1, relay.approve_pending)
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, relay.stop.set)
    await relay.run()


if __name__ == "__main__":
    asyncio.run(main())
