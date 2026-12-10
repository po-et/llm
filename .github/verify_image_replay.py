"""Exercise the installed LLM CLI and check the actual image sent on replay."""

import argparse
import base64
import hashlib
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def png(pixel):
    """An RGB 1x1 PNG with a valid IHDR, zlib scanline, and per-chunk CRC."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data)
        )

    return (
        bytes.fromhex("89504e470d0a1a0a")
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes([0, *pixel])))
        + chunk(b"IEND", b"")
    )


class ChatEndpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.path != "/v1/chat/completions"
                or request.get("model") != "image-oracle"
                or request.get("stream") is True):
            self.send_error(400)
            return
        self.server.requests.append(request)
        response = json.dumps({
            "id": "chatcmpl-image-oracle", "object": "chat.completion",
            "created": 1, "model": "image-oracle",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "recorded"}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def images(request):
    result = []
    for message in request["messages"]:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if part.get("type") == "image_url":
                prefix, data = part["image_url"]["url"].split(",", 1)
                assert prefix == "data:image/png;base64", prefix
                result.append(base64.b64decode(data, validate=True))
    return result


def check(mode):
    home = Path(tempfile.mkdtemp(prefix="llm-image-history-", dir=os.environ.get("RUNNER_TEMP")))
    env = {"HOME": str(home), "LLM_USER_PATH": str(home), "PATH": os.environ["PATH"],
           "LLM_LOAD_PLUGINS": "", "NO_PROXY": "127.0.0.1", "PYTHONUTF8": "1"}

    def cli(*args, stdin=b"", require_success=True):
        p = subprocess.run([sys.executable, "-m", "llm", *args], input=stdin,
                           env=env, capture_output=True, timeout=45)
        if require_success:
            assert p.returncode == 0, (args, p.stderr.decode(errors="replace")[-2000:])
        return p

    def row(data):
        with sqlite3.connect(home / "logs.db") as db:
            rows = db.execute("select content, path from attachments where id = ?",
                              (hashlib.sha256(data).hexdigest(),)).fetchall()
        assert len(rows) == 1, len(rows)
        return rows[0]

    a, b = png((220, 10, 20)), png((10, 20, 220))
    assert a != b
    file = home / "screenshot.png"
    file.write_bytes(a)
    with ThreadingHTTPServer(("127.0.0.1", 0), ChatEndpoint) as server:
        server.requests = []
        url = f"http://127.0.0.1:{server.server_port}/v1"
        (home / "extra-openai-models.yaml").write_text(json.dumps([
            {"model_id": "image-oracle", "model_name": "image-oracle", "api_base": url, "vision": True}
        ]), encoding="utf-8")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            prompt = ("-m", "image-oracle", "--no-stream")
            cli(*prompt, "--at", "-", "image/png", "Describe the piped image", stdin=a)
            assert len(server.requests) == 1 and images(server.requests[0]) == [a]
            assert row(a)[0] == a, "stdin failed to save the original BLOB"
            log = json.loads(cli("logs", "--json", "-n", "1").stdout)
            first = log[0]["conversation_id"]

            cli(*prompt, "--at", str(file), "image/png", "Describe an image from disk")
            assert len(server.requests) == 2 and images(server.requests[1]) == [a]
            second = json.loads(cli("logs", "--json", "-n", "1").stdout)[0]["conversation_id"]
            assert first and second and first != second, "both calls must be independent conversations"
            content, filename = row(a)
            if mode == "baseline":
                assert content is None and Path(filename) == file, "original BLOB was not replaced by path"
            else:
                assert content == a, "the saved stdin BLOB changed on the second write"

            file.write_bytes(b)
            cli(*prompt, "--at", str(file), "image/png", "Control using a file-only image")
            assert len(server.requests) == 3 and images(server.requests[2]) == [b]
            assert row(b) == (None, str(file)), "path-only images must remain path-backed"
            result = cli(*prompt, "--cid", first, "Recall the original image", require_success=False)
            if mode == "baseline" and result.returncode:
                stderr = result.stderr.decode(errors="replace")
                assert len(server.requests) == 3 and any(
                    word in stderr.lower() for word in ("hash", "integrity", "corrupt", "mismatch")
                ), ("unexpected replay failure", stderr[-1200:])
                outcome = "replay refused a changed attachment before sending HTTP"
            else:
                assert result.returncode == 0, result.stderr.decode(errors="replace")[-1200:]
                assert len(server.requests) == 4
                wire = server.requests[3]
                assert any(m["role"] == "assistant" and "recorded" in str(m["content"])
                           for m in wire["messages"]), "prior assistant response missing"
                expected = b if mode == "baseline" else a
                assert images(wire) == [expected], "replayed image does not match the predicted bytes"
                outcome = "replacement image sent" if mode == "baseline" else "original image sent"
            if mode == "fixed":
                cli(*prompt, "--cid", second, "Recall the image supplied by path")
                assert len(server.requests) == 5 and images(server.requests[-1]) == [b], (
                    "path-backed conversation should still read the replacement file"
                )
            print(json.dumps({"mode": mode, "distinct_conversations": True,
                              "original_stdin_blob_retained": content == a,
                              "standalone_file_stored_by_path": True, "replay": outcome,
                              "mixed_path_replay_checked": mode == "fixed",
                              "http_requests": len(server.requests)}), flush=True)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("baseline", "fixed"))
    check(parser.parse_args().mode)
