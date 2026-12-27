"""Tests for the concurrent search load-test script (P8.4)."""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "load_test.py"


def load_load_test_module():
    spec = importlib.util.spec_from_file_location("load_test", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


load_test = load_load_test_module()


def test_percentile_and_summary_status_counts():
    assert load_test.percentile([], 95) == 0.0
    assert load_test.percentile([10, 20, 30, 40], 50) == 20
    assert load_test.percentile([10, 20, 30, 40], 95) == 40
    samples = [(200, 10.0), (200, 30.0), (429, 2.0), (0, 500.0)]
    report = load_test.summarize(
        samples,
        url="http://example.test",
        collection_id="c1",
        query="x",
        mode="hybrid",
        limit=5,
        concurrency=2,
        duration_seconds=0.5,
    )
    assert report["requests"] == 4
    assert report["successful_requests"] == 2
    assert report["success_rate"] == 0.5
    assert report["status_counts"] == {"0": 1, "200": 2, "429": 1}
    assert report["throughput_rps"] == 8.0
    assert report["latency_ms"]["p50"] == 10.0
    assert report["latency_ms"]["max"] == 30.0


class Handler(BaseHTTPRequestHandler):
    calls: ClassVar[list[dict[str, Any]]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        type(self).calls.append(
            {
                "path": self.path,
                "api_key": self.headers.get("X-API-Key"),
                "body": body,
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"[]")

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture()
def server() -> Iterator[str]:
    Handler.calls = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_cli_runs_concurrent_requests_and_hides_key(tmp_path, server):
    output = tmp_path / "load.json"
    code = load_test.main(
        [
            "--url",
            server,
            "--collection-id",
            "collection-1",
            "--api-key",
            "bhk_secret_token",
            "--query",
            "رگولاتور",
            "--requests",
            "6",
            "--concurrency",
            "3",
            "--warmup",
            "1",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["requests"] == 6
    assert report["success_rate"] == 1.0
    assert report["status_counts"] == {"200": 6}
    assert report["throughput_rps"] > 0
    assert report["latency_ms"]["p95"] >= report["latency_ms"]["p50"]
    assert "bhk_secret_token" not in output.read_text(encoding="utf-8")
    assert len(Handler.calls) == 7
    assert {call["path"] for call in Handler.calls} == {
        "/collections/collection-1/search"
    }
    assert {call["api_key"] for call in Handler.calls} == {"bhk_secret_token"}
    assert Handler.calls[0]["body"] == {
        "query": "رگولاتور",
        "mode": "hybrid",
        "limit": 5,
    }
