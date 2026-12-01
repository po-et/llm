"""Offline CLI/SQLite acceptance probe. Run on the hosted runner with --expect baseline|fixed."""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


CASES = {
    "cut": (False, False),
    "done": (False, True),
    "finish": (True, False),
    "both": (True, True),
}
TEXT = "The answer is forty"


def stream_bytes(case):
    finish, done = CASES[case]
    events = []

    def chunk(choices, **extra):
        payload = {"id": "chatcmpl-oracle", "object": "chat.completion.chunk",
                   "created": 1, "model": case, "choices": choices, **extra}
        events.append("data: " + json.dumps(payload) + "\n\n")

    for text in ("The answer ", "is forty"):
        chunk([{"index": 0, "delta": {"content": text}, "finish_reason": None}])
    if finish:
        chunk([{"index": 0, "delta": {}, "finish_reason": "stop"}])
        # The final SDK chunk can be usage-only, so the last choice alone is not an oracle.
        chunk([], usage={"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7})
    if done:
        events.append("data: [DONE]\n\n")
    return "".join(events).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        case = request.get("model")
        if self.path != "/v1/chat/completions" or case not in CASES or request.get("stream") is not True:
            self.send_error(400)
            return
        self.server.requests.append(case)
        body = stream_bytes(case)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        # All four HTTP bodies finish normally. Only the SSE-level ending differs.
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", choices=("baseline", "fixed"), required=True)
    args = parser.parse_args()
    home = Path(tempfile.mkdtemp(prefix="llm-chat-oracle-", dir=os.environ.get("RUNNER_TEMP")))
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LLM_USER_PATH": str(home),
           "LLM_LOAD_PLUGINS": "", "NO_PROXY": "127.0.0.1", "PYTHONUTF8": "1"}

    def cli(*argv):
        return subprocess.run([sys.executable, "-m", "llm", *argv], env=env, text=True,
                              capture_output=True, timeout=40, stdin=subprocess.DEVNULL)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.requests = []
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        # JSON is valid YAML. A custom api_base uses the SDK's local dummy credential.
        models = [{"model_id": "oracle-" + case, "model_name": case, "api_base": base_url}
                  for case in CASES]
        (home / "extra-openai-models.yaml").write_text(json.dumps(models), encoding="utf-8")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        expected_rows = {}
        try:
            for style in ("sync", "async"):
                for case in CASES:
                    prompt = f"oracle {style} {case}"
                    model = "oracle-" + case
                    before = len(server.requests)
                    result = cli("-m", model, *(["--async"] if style == "async" else []), prompt)
                    ok = args.expect == "baseline" or case != "cut"
                    assert server.requests[before:] == [case], (prompt, server.requests[before:], result.stderr)
                    assert result.stdout.strip() == TEXT, (prompt, result.stdout, result.stderr)
                    assert (result.returncode == 0) == ok, (prompt, result.returncode, result.stderr)
                    if ok:
                        expected_rows[prompt] = TEXT
                    else:
                        assert "stream" in result.stderr.lower(), (prompt, result.stderr)
                    print(f"{prompt}: exit {result.returncode}, partial text preserved", flush=True)
        finally:
            server.shutdown()
            thread.join()

    logs = cli("logs", "--json", "-n", "0")
    assert logs.returncode == 0, logs.stderr
    rows = json.loads(logs.stdout)
    assert len(rows) == len(expected_rows), (len(rows), sorted(expected_rows))
    assert {r["prompt"]: r["response"] for r in rows} == expected_rows, rows
    print(f"{args.expect}: all eight CLI cases verified, {len(rows)} successful log entries")


if __name__ == "__main__":
    main()
