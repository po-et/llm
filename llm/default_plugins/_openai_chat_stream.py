"""Distinguish an interrupted chat stream from a compatible endpoint's [DONE]."""

from openai import AsyncStream, Stream
from openai.types.chat import ChatCompletionChunk

from llm.errors import ModelError


# The SDK consumes [DONE] before yielding typed chunks. Observe its decoded
# SSE events so that providers which send only [DONE] still work.
class _ChatStream(Stream[ChatCompletionChunk]):
    saw_done = False

    def _iter_events(self):
        for event in super()._iter_events():
            if event.data.startswith("[DONE]"):
                self.saw_done = True
            yield event


class _AsyncChatStream(AsyncStream[ChatCompletionChunk]):
    saw_done = False

    async def _iter_events(self):
        async for event in super()._iter_events():
            if event.data.startswith("[DONE]"):
                self.saw_done = True
            yield event


def _check_end(saw_finish_reason, saw_done):
    if not saw_finish_reason and not saw_done:
        raise ModelError("Chat stream ended without a finish reason or [DONE]")


def chat_chunks(request):
    with request as raw:
        stream = raw.parse(to=_ChatStream)
        finished = False
        for chunk in stream:
            if chunk.choices and chunk.choices[0].finish_reason is not None:
                finished = True
            yield chunk
        _check_end(finished, stream.saw_done)


async def async_chat_chunks(request):
    async with request as raw:
        stream = await raw.parse(to=_AsyncChatStream)
        finished = False
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].finish_reason is not None:
                finished = True
            yield chunk
        _check_end(finished, stream.saw_done)
