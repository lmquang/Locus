"""Local-only regression checks using the Python standard library."""

import asyncio
import unittest
import tempfile
from pathlib import Path

from netbird_tcp_relay import Config, Relay


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.upstream_calls = 0

        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self.upstream_calls += 1
            try:
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
                writer.write(b"EOF")
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        self.upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
        self.upstream_port = self.upstream.sockets[0].getsockname()[1]
        self.relays: list[Relay] = []
        self.runs: list[asyncio.Task[None]] = []

    async def asyncTearDown(self) -> None:
        for relay in self.relays:
            relay.stop.set()
        await asyncio.gather(*self.runs)
        self.upstream.close()
        await self.upstream.wait_closed()

    async def start(self, **overrides: object) -> tuple[Relay, int]:
        options = dict(bind="127.0.0.1", port=0, source="127.0.0.1",
                       upstream="127.0.0.1", upstream_port=self.upstream_port,
                       service_lifetime=5, idle_timeout=0.15)
        options.update(overrides)
        relay = Relay(Config(**options))
        self.relays.append(relay)
        self.runs.append(asyncio.create_task(relay.run()))
        while relay.server is None:
            await asyncio.sleep(0.001)
        return relay, relay.server.sockets[0].getsockname()[1]

    async def test_large_bidirectional_and_half_close(self) -> None:
        _, port = await self.start(idle_timeout=2)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        payload = bytes(range(256)) * 4096

        async def send() -> None:
            writer.write(payload)
            await writer.drain()
            writer.write_eof()

        sending = asyncio.create_task(send())
        self.assertEqual(await asyncio.wait_for(reader.readexactly(len(payload) + 3), 3), payload + b"EOF")
        await sending
        self.assertEqual(await reader.read(), b"")
        writer.close()
        await writer.wait_closed()

    async def test_source_rejected_before_upstream(self) -> None:
        _, port = await self.start(source="127.0.0.2")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        self.assertEqual(self.upstream_calls, 0)
        writer.close()
        await writer.wait_closed()

    async def test_idle_timeout(self) -> None:
        _, port = await self.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        writer.close()
        await writer.wait_closed()

    async def test_limit(self) -> None:
        relay, port = await self.start(max_connections=1, idle_timeout=2)
        first_reader, first = await asyncio.open_connection("127.0.0.1", port)
        first.write(b"hello")
        await first.drain()
        self.assertEqual(await first_reader.readexactly(5), b"hello")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        self.assertEqual(len(relay.tasks), 1)
        first.close()
        writer.close()
        await first.wait_closed()
        await writer.wait_closed()

    async def test_service_expiry_cancels_active(self) -> None:
        relay, port = await self.start(service_lifetime=0.1, idle_timeout=2)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 4), b"")
        await self.runs[-1]
        self.assertFalse(relay.tasks)
        self.assertFalse(relay.server.is_serving())
        writer.close()
        await writer.wait_closed()

    async def test_connection_lifetime(self) -> None:
        _, port = await self.start(connection_lifetime=0.1, idle_timeout=2)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        writer.close()
        await writer.wait_closed()

    async def test_connect_by_port_handshake_and_payload(self) -> None:
        _, port = await self.start(connect_by_port=True, allowed_ports=frozenset({self.upstream_port}))
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"LCR1" + self.upstream_port.to_bytes(2, "big") + b"payload")
        await writer.drain()
        self.assertEqual(await reader.readexactly(1), b"\x00")
        self.assertEqual(await reader.readexactly(7), b"payload")
        writer.close()
        await writer.wait_closed()

    async def test_connect_by_port_denies_unlisted_and_bad_version(self) -> None:
        _, port = await self.start(connect_by_port=True, allowed_ports=frozenset())
        for header in (b"LCR1\x00\x16", b"BAD!\xC0\x00"):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(header)
            await writer.drain()
            self.assertEqual(await reader.readexactly(1), b"\x01")
            writer.close()
            await writer.wait_closed()
        self.assertEqual(self.upstream_calls, 0)

    async def test_connect_by_port_upstream_status(self) -> None:
        self.upstream.close()
        await self.upstream.wait_closed()
        _, port = await self.start(connect_by_port=True, allowed_ports=frozenset({self.upstream_port}))
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"LCR1" + self.upstream_port.to_bytes(2, "big"))
        await writer.drain()
        self.assertEqual(await reader.readexactly(1), b"\x02")
        writer.close()
        await writer.wait_closed()

    async def test_pending_port_approved_for_live_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, port = await self.start(connect_by_port=True, allowed_ports=frozenset(),
                                       approval_directory=directory, approval_timeout=1)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"LCR1" + self.upstream_port.to_bytes(2, "big"))
            await writer.drain()
            request = Path(directory) / f"request-{self.upstream_port}"
            async with asyncio.timeout(1):
                while not request.exists():
                    await asyncio.sleep(0.01)
            self.assertEqual(self.upstream_calls, 0)
            (Path(directory) / f"approve-{self.upstream_port}").touch()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(1), 1), b"\x00")
            writer.write(b"ok")
            await writer.drain()
            self.assertEqual(await reader.readexactly(2), b"ok")
            writer.close()
            await writer.wait_closed()

    async def test_pending_timeout_and_stale_approval(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            approval = Path(directory) / f"approve-{self.upstream_port}"
            approval.touch()
            _, port = await self.start(connect_by_port=True, allowed_ports=frozenset(),
                                       approval_directory=directory, approval_timeout=0.1)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"LCR1" + self.upstream_port.to_bytes(2, "big"))
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(1), 1), b"\x01")
            self.assertEqual(self.upstream_calls, 0)
            self.assertFalse(approval.exists())
            self.assertFalse(list(Path(directory).iterdir()))
            writer.close()
            await writer.wait_closed()

    async def test_signal_approval_requires_live_request(self) -> None:
        relay, port = await self.start(connect_by_port=True, allowed_ports=frozenset(),
                                       operator_signal_approval=True, approval_timeout=1)
        relay.approve_pending()  # Must not pre-authorize a future request.
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"LCR1" + self.upstream_port.to_bytes(2, "big"))
        await writer.drain()
        async with asyncio.timeout(1):
            while not relay.pending_approvals:
                await asyncio.sleep(0.01)
        self.assertEqual(self.upstream_calls, 0)
        relay.approve_pending()
        self.assertEqual(await asyncio.wait_for(reader.readexactly(1), 1), b"\x00")
        writer.close()
        await writer.wait_closed()

    async def test_upstream_failure(self) -> None:
        self.upstream.close()
        await self.upstream.wait_closed()
        _, port = await self.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        writer.close()
        await writer.wait_closed()


if __name__ == "__main__":
    unittest.main()
