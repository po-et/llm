"""Record what an actual sync or async echo response delivers to hooks and tools."""
import asyncio
import sys

import llm


async def check(is_async):
    records = {}
    before = []
    after = []
    captured = {}
    def store(key: str, llm_tool_call: llm.ToolCall) -> str:
        records[llm_tool_call.tool_call_id] = key
        captured[key] = llm_tool_call.tool_call_id
        return key

    def start(tool, call):
        before.append(call.tool_call_id)

    def finish(tool, call, result):
        assert call.tool_call_id == result.tool_call_id
        after.append(call.tool_call_id)

    model = (llm.get_async_model if is_async else llm.get_model)("echo")
    resp = model.prompt("keep the records separate", tools=[store])
    calls = [
        llm.ToolCall("store", {"key":"alpha"}),
        llm.ToolCall("store", {"key":"beta"}, tool_call_id=None),
        llm.ToolCall("store", {"key":"gamma"}, tool_call_id="given"),
    ]
    results = resp.execute_tool_calls(tool_calls_list=calls, before_call=start, after_call=finish)
    if is_async:
        results = await results
    assert [r.output for r in results] == ["alpha", "beta", "gamma"], results
    ids = [r.tool_call_id for r in results]
    assert ids == before == after == [captured[k] for k in ("alpha","beta","gamma")]
    assert ids[-1] == "given"
    assert [c.tool_call_id for c in calls] == [None,None,"given"]
    print("BATCH", "async" if is_async else "sync", "missing",ids.count(None),
          "writes",len(results),"stored",len(records),"values",sorted(records.values()))
    if sys.argv[1]=="base":
        assert ids[:2] == [None,None] and sorted(records.values()) == ["beta","gamma"]
    else:
        assert all(i and i.startswith("tc_") for i in ids[:2])
        assert len(set(ids)) == len(records) == 3

asyncio.run(check(False))
asyncio.run(check(True))
