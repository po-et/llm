import json
import sys

from click.testing import CliRunner
import pytest
from pytest_httpx2 import IteratorStream

from llm.cli import cli


@pytest.mark.parametrize("async_", [False, True])
@pytest.mark.parametrize("ending", ["eof", "done", "finish", "finish-and-usage"])
def test_chat_stream_end(httpx2_mock, monkeypatch, async_, ending):
    # Exercise the same user-facing error handling as the installed CLI.
    monkeypatch.delattr(sys, "_called_from_test", raising=False)
    base = {
        "id": "chat-1",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
    }

    def frame(choices, **fields):
        return (
            "data: " + json.dumps(dict(base, choices=choices, **fields)) + "\n\n"
        ).encode()

    frames = [frame([{"index": 0, "delta": {"content": "partial answer"}}])]
    if ending.startswith("finish"):
        frames.append(frame([{"index": 0, "delta": {}, "finish_reason": "length"}]))
    if ending == "finish-and-usage":
        frames.append(
            frame(
                [],
                usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
            )
        )
    if ending == "done":
        frames.append(b"data: [DONE]\n\n")
    httpx2_mock.add_response(
        method="POST",
        url="https://api.openai.com/v1/chat/completions",
        headers={"Content-Type": "text/event-stream"},
        stream=IteratorStream(frames),
    )

    runner = CliRunner()
    args = ["-m", "gpt-4.1-mini", "--key", "test", "hello"]
    result = runner.invoke(cli, ["--async", *args] if async_ else args)
    assert "partial answer" in result.stdout
    logs = runner.invoke(cli, ["logs", "--json"], catch_exceptions=False)
    rows = json.loads(logs.output)
    if ending == "eof":
        assert result.exit_code == 1
        assert "stream ended" in result.stderr.lower()
        assert rows == []
    else:
        assert result.exit_code == 0, result.output
        assert [row["response"] for row in rows] == ["partial answer"]
