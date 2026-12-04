from __future__ import annotations

import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from threading import Thread
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("second_server", "accept", "success"),
    [(False, True, True), (True, True, False), (False, False, False)],
)
def test_once_waits_for_delivery_and_reports_failures(
    tmp_path: Path, second_server: bool, accept: bool, success: bool
) -> None:
    """Control the ingest response to distinguish completed delivery from a failed one-shot run."""
    agent = os.environ.get("PGEYE_TEST_AGENT")
    dsn = os.environ.get("PGEYE_TEST_DSN")
    if not agent or not dsn:
        pytest.skip("set PGEYE_TEST_AGENT and PGEYE_TEST_DSN to exercise the CLI")

    received = []

    class Ingest(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            """Record the upload and control the response returned to the one-shot agent."""
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            self.send_response(200 if accept else 403)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"accepted_sequence": len(received), "server_time_unix_micros": 0}
                ).encode()
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Ingest) as ingest:
        config = tmp_path / "agent.toml"
        config.write_text(
            f'endpoint = "http://127.0.0.1:{ingest.server_port}/ingest"\n'
            f'[[server]]\nname = "healthy"\ndsn = {json.dumps(dsn)}\ntoken = "test"\n'
            + (
                '[[server]]\nname = "offline"\ndsn = "invalid dsn"\ntoken = "test"\n'
                if second_server
                else ""
            )
        )
        thread = Thread(target=ingest.serve_forever)
        thread.start()
        try:
            proc = subprocess.run(
                [agent, "--config", config, "--once"], capture_output=True, timeout=90
            )
        finally:
            ingest.shutdown()
            thread.join()
    assert received, "the healthy server must finish sending its sample"
    assert (proc.returncode == 0) == success


def test_running_agent_reports_failed_initial_connection(tmp_path: Path) -> None:
    """Observe a connection failure through the running agent's real ingest request."""
    import socket

    import zstandard

    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope

    agent = os.environ.get("PGEYE_TEST_AGENT")
    if not agent:
        pytest.skip("set PGEYE_TEST_AGENT to exercise the CLI")
    received = []

    class Ingest(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            """Decode the submitted envelope and capture the initial connection result."""
            body = self.rfile.read(int(self.headers["Content-Length"]))
            raw = zstandard.ZstdDecompressor().decompress(body, max_output_size=1024**2)
            received.append(IngestEnvelope.FromString(raw))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"accepted_sequence": received[-1].sequence, "server_time_unix_micros": 0}
                ).encode()
            )

    with socket.socket() as unavailable, HTTPServer(("127.0.0.1", 0), Ingest) as ingest:
        unavailable.bind(("127.0.0.1", 0))
        config = tmp_path / "outage.toml"
        config.write_text(
            f'endpoint="http://127.0.0.1:{ingest.server_port}/ingest"\n'
            f'[[server]]\nname="offline"\ndsn="postgresql://monitor@127.0.0.1:{unavailable.getsockname()[1]}/postgres?connect_timeout=1"\ntoken="demo"\n'
        )
        ingest.timeout = 30
        process = subprocess.Popen(
            [agent, "--config", config], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            ingest.handle_request()
        finally:
            process.terminate()
            process.wait(timeout=10)
    assert process.returncode == 0, "SIGTERM should finish the pending probe and exit cleanly"
    (envelope,) = received
    assert envelope.HasField("connection_probe") and not envelope.connection_probe.reachable
    assert envelope.connection_probe.sampled_at_unix_micros > 0
    assert envelope.scan_part_count == 1 and not envelope.HasField("database_inventory")


def test_running_agent_samples_activity_while_full_upload_waits_and_retries(tmp_path: Path) -> None:
    """Hold a full upload open while observing independent activity samples and retries."""
    from threading import Event

    import zstandard

    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope

    agent = os.environ.get("PGEYE_TEST_AGENT")
    dsn = os.environ.get("PGEYE_TEST_PLAIN_DSN")
    if not agent or not dsn:
        pytest.skip("set PGEYE_TEST_AGENT and PGEYE_TEST_PLAIN_DSN to exercise the scheduler")

    full_started, activity_seen, full_retried = Event(), Event(), Event()
    first_sequence = None

    class Ingest(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            """Hold or reject the full scan while allowing activity envelopes to complete."""
            nonlocal first_sequence
            body = self.rfile.read(int(self.headers["Content-Length"]))
            raw = zstandard.ZstdDecompressor().decompress(body, max_output_size=8 * 1024**2)
            env = IngestEnvelope.FromString(raw)
            status = 200
            if env.HasField("database_inventory"):
                if first_sequence is None:
                    first_sequence = env.sequence
                    full_started.set()
                    activity_seen.wait(14)
                    status = 403
                elif env.sequence != first_sequence:
                    full_retried.set()
            elif env.activity and full_started.is_set():
                activity_seen.set()
            self.send_response(status)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"accepted_sequence": env.sequence, "server_time_unix_micros": 0}
                ).encode()
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Ingest) as ingest:
        config = tmp_path / "scheduler.toml"
        config.write_text(
            f'endpoint="http://127.0.0.1:{ingest.server_port}/ingest"\n'
            f'[[server]]\nname="scheduler"\ndsn={json.dumps(dsn)}\ntoken="demo"\n'
        )
        thread = Thread(target=ingest.serve_forever)
        thread.start()
        proc = subprocess.Popen([agent, "--config", config], stdout=subprocess.DEVNULL)
        try:
            assert full_started.wait(30), "expected a Full scan at startup"
            assert activity_seen.wait(13), "Activity must continue during a slow Full upload"
            assert full_retried.wait(30), "a failed Full scan must retry before its next 600s tick"
        finally:
            activity_seen.set()
            proc.terminate()
            proc.wait(timeout=10)
            ingest.shutdown()
            thread.join()
