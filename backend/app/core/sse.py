"""Disconnect-aware transport for account and anonymous SSE responses."""

from anyio import CancelScope, create_task_group
from starlette.responses import StreamingResponse


class QueryStreamingResponse(StreamingResponse):
    """Monitor disconnects even when the provider has no new delta to send."""

    async def __call__(self, scope, receive, send) -> None:
        async with create_task_group() as tasks:
            async def watch_disconnect():
                await self.listen_for_disconnect(receive)
                tasks.cancel_scope.cancel()

            tasks.start_soon(watch_disconnect)
            try:
                await self.stream_response(send)
            except OSError:
                pass
            finally:
                tasks.cancel_scope.cancel()
                with CancelScope(shield=True):
                    await self.body_iterator.aclose()
