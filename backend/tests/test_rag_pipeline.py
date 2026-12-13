"""Synthetic PDF helper and shared SSE transport regression."""

import asyncio
from io import BytesIO


def _pdf(text):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    page = writer.pages[0]
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 10 720 Td ({text}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


async def test_sse_disconnect_closes_an_idle_body_on_asgi_24():
    from app.core.sse import QueryStreamingResponse

    first = asyncio.Event()
    closed = asyncio.Event()

    async def body():
        try:
            yield "data: first\n\n"
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def send(event):
        if event["type"] == "http.response.body" and event["body"]:
            first.set()

    async def receive():
        await first.wait()
        return {"type": "http.disconnect"}

    response = QueryStreamingResponse(body(), media_type="text/event-stream")
    await asyncio.wait_for(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send), timeout=2)
    assert closed.is_set()
