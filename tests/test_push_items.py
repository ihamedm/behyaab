"""Tests for the CSV/XLSX push example against a fake items API."""

import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "examples" / "push_items.py"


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


def _mapping(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "external_id": "id",
                "columns": {
                    "name": {"name": "name", "searchable": True},
                    "price": {"name": "price", "type": "number"},
                    "active": {"name": "active", "type": "boolean"},
                    "shelf": {"name": "shelf", "type": "code"},
                    "added": {"name": "added", "type": "date"},
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_push_csv_in_batches_with_types(tmp_path, server):
    csv_path = tmp_path / "items.csv"
    csv_path.write_text(
        "id,name,price,active,shelf,added\n"
        'A-1,قطعه یک,"12,500",بله,B-14,2026-01-02\n'
        "A-2,قطعه دو,3000,0,C-03,\n",
        encoding="utf-8",
    )
    mapping = _mapping(tmp_path / "mapping.json")

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--file",
            str(csv_path),
            "--mapping",
            str(mapping),
            "--collection-id",
            "collection-1",
            "--url",
            server,
            "--api-key",
            "test-key",
            "--batch-size",
            "1",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"items": 2, "batches": 2, "dry_run": False}
    assert len(Handler.calls) == 2
    first, second = Handler.calls
    assert first["path"] == "/collections/collection-1/items/bulk"
    assert first["api_key"] == "test-key"
    assert first["body"] == {
        "items": [
            {
                "external_id": "A-1",
                "fields": {
                    "name": "قطعه یک",
                    "price": 12500,
                    "active": True,
                    "shelf": "B-14",
                    "added": "2026-01-02",
                },
            }
        ]
    }
    assert second["body"]["items"][0]["fields"] == {
        "name": "قطعه دو",
        "price": 3000,
        "active": False,
        "shelf": "C-03",
    }


def test_push_rejects_blank_external_id_without_leaking_row(tmp_path):
    csv_path = tmp_path / "items.csv"
    csv_path.write_text(
        "id,name,price,active,shelf,added\n"
        "A-1,first,100,true,B-1,\n"
        ",secret-name,200,false,B-2,\n",
        encoding="utf-8",
    )
    mapping = _mapping(tmp_path / "mapping.json")

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--file",
            str(csv_path),
            "--mapping",
            str(mapping),
            "--collection-id",
            "collection-1",
            "--dry-run",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )

    assert result.returncode == 1
    assert "row 3: blank external_id" in result.stderr
    assert "secret-name" not in result.stderr
    assert result.stdout == ""
