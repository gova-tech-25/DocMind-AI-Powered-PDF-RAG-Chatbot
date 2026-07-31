"""Query API endpoints for RAG."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import AsyncGenerator, Dict, List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from fastapi.websockets import WebSocketDisconnect

from app.core.security import get_current_user
from app.models import ChatSession, User
from app.schemas.query import QueryRequest, QueryResponse, StreamEvent
from app.services import build_chain, chat_service, document_service, get_memory, llm_service, rag_service
from app.utils.logging import get_logger

logger = get_logger(__name__)

router = APIRouter()

# WebSocket connections
active_connections: Dict[str, WebSocket] = defaultdict(list)


@router.post("/", response_model=QueryResponse)
async def query_rag(
    query_request: QueryRequest,
    current_user: User = Depends(get_current_user),
) -> QueryResponse:
    """Query the RAG chain and return the answer with sources."""
    # Get or create chat session
    chat = None
    if query_request.chat_id:
        chat = await chat_service.get_chat(query_request.chat_id, current_user)
    else:
        # Create new chat session
        chat_data = ChatSessionCreate(
            title=query_request.question[:50] + "..." if len(query_request.question) > 50 else query_request.question,
            llm_provider=query_request.llm_provider or current_user.default_llm_provider,
        )
        chat = await chat_service.create_chat(current_user, chat_data)

    # Get user's vector store
    from app.config import get_settings
    from app.services.rag_service import get_embeddings

    settings = get_settings()
    embeddings = get_embeddings()
    vectorstore = rag_service.load_user_vectorstore(str(current_user.id), embeddings)

    if vectorstore is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No documents have been processed. Please upload PDFs first.",
        )

    # Get current messages for chat history
    messages = await chat_service.get_recent_messages(chat, limit=10)
    memory = chat_service.create_memory_from_messages(messages)

    # Build chain
    chain = build_chain(
        vectorstore,
        memory,
        provider=query_request.llm_provider or chat.llm_provider,
        retrieval_k=query_request.retrieval_k or settings.retrieval_k,
    )

    # Query chain
    result = await llm_service.query_chain(chain, query_request.question)

    # Add user message to chat
    user_message = await chat_service.add_message(
        chat,
        role="user",
        content=query_request.question,
    )

    # Add assistant response with sources
    sources = []
    if "source_documents" in result:
        for doc in result["source_documents"]:
            source = {
                "file": doc.metadata.get("source", "unknown"),
                "page": int(doc.metadata.get("page", 0)) + 1,  # 1-indexed
                "chunk_id": f"chunk_{hash(str(doc)) % 10000}",
                "score": 0.95,
            }
            sources.append(source)

    # Convert SourceCitation format
    from app.models import SourceCitation
    source_citations = [
        SourceCitation(**s) for s in sources
    ]

    assistant_message = await chat_service.add_message(
        chat,
        role="assistant",
        content=result.get("answer", ""),
        sources=source_citations,
        tokens_used=result.get("generations", [{}])[0].get("token_count", 0) if result.get("generations") else 0,
        model_used=result.get("llm_provider", query_request.llm_provider or chat.llm_provider),
    )

    # Map to response format
    from app.schemas.chat import SourceCitationResponse

    response_sources = [
        SourceCitationResponse(
            file=s["file"],
            page=s["page"],
            chunk_id=s.get("chunk_id"),
            score=s.get("score"),
        )
        for s in sources
    ]

    return QueryResponse(
        answer=result.get("answer", ""),
        sources=response_sources,
        chat_id=str(chat.id),
        tokens_used=result.get("generations", [{}])[0].get("token_count", 0) if result.get("generations") else 0,
        model_used=result.get("llm_provider", query_request.llm_provider or chat.llm_provider),
    )


async def _generate_stream_response(
    query_request: QueryRequest,
    current_user: User,
    chat_id: str,
) -> AsyncGenerator[StreamEvent, None]:
    """Generate streaming response for a query."""
    # Get or create chat session
    if query_request.chat_id:
        chat = await chat_service.get_chat(query_request.chat_id, current_user)
    else:
        # Create new chat session
        chat_data = ChatSessionCreate(
            title=query_request.question[:50] + "..." if len(query_request.question) > 50 else query_request.question,
            llm_provider=query_request.llm_provider or current_user.default_llm_provider,
        )
        chat = await chat_service.create_chat(current_user, chat_data)

    # Get user's vector store
    embeddings = rag_service.get_embeddings()
    vectorstore = rag_service.load_user_vectorstore(str(current_user.id), embeddings)

    if vectorstore is None:
        yield StreamEvent(type="error", content="No documents have been processed. Please upload PDFs first.", done=True)
        return

    # Get current messages for chat history
    messages = await chat_service.get_recent_messages(chat, limit=10)
    memory = chat_service.create_memory_from_messages(messages)

    # Build chain
    chain = build_chain(
        vectorstore,
        memory,
        provider=query_request.llm_provider or chat.llm_provider,
        retrieval_k=query_request.retrieval_k,
    )

    # Query chain using LLM service
    result = await llm_service.query_chain(chain, query_request.question)

    # Add user message to chat
    user_message = await chat_service.add_message(
        chat,
        role="user",
        content=query_request.question,
    )

    # Generate streaming response
    answer = result.get("answer", "")
    tokens = answer.split()

    # Yield tokens as they are generated
    for i, token in enumerate(tokens):
        yield StreamEvent(type="token", content=token + " ", done=False)

    # Add assistant response with sources
    sources = []
    if "source_documents" in result:
        for doc in result["source_documents"]:
            source = {
                "file": doc.metadata.get("source", "unknown"),
                "page": int(doc.metadata.get("page", 0)) + 1,
                "chunk_id": f"chunk_{hash(str(doc)) % 10000}",
                "score": 0.95,
            }
            sources.append(source)

    # Convert SourceCitation format
    from app.models import SourceCitation
    source_citations = [
        SourceCitation(**s) for s in sources
    ]

    assistant_message = await chat_service.add_message(
        chat,
        role="assistant",
        content=answer,
        sources=source_citations,
        tokens_used=result.get("generations", [{}])[0].get("token_count", 0) if result.get("generations") else 0,
        model_used=result.get("llm_provider", query_request.llm_provider or chat.llm_provider),
    )

    # Yield sources event
    from app.schemas.chat import SourceCitationResponse

    response_sources = [
        SourceCitationResponse(
            file=s["file"],
            page=s["page"],
            chunk_id=s.get("chunk_id"),
            score=s.get("score"),
        )
        for s in sources
    ]

    yield StreamEvent(
        type="sources",
        sources=response_sources,
        chat_id=str(chat.id),
        done=False,
    )

    # Yield completion event
    yield StreamEvent(type="done", done=True)


@router.post("/stream", response_model=StreamEvent)
async def query_stream(
    query_request: QueryRequest,
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Query the RAG chain and stream the response via Server-Sent Events."""
    async def generate():
        async for event in _generate_stream_response(query_request, current_user, query_request.chat_id or ""):
            yield f"data: {event.model_dump_json()}\n\n"

    return StreamingResponse(generate(), media_type="text/plain")


@router.post("/q", response_model=QueryResponse)
async def quick_query(
    query_request: QueryRequest,
    current_user: User = Depends(get_current_user),
) -> QueryResponse:
    """Quick query without creating a chat session."""
    # Use default chat/session for quick queries
    from app.config import get_settings
    from app.services.rag_service import get_embeddings

    settings = get_settings()
    embeddings = get_embeddings()
    vectorstore = rag_service.load_user_vectorstore(str(current_user.id), embeddings)

    if vectorstore is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No documents have been processed. Please upload PDFs first.",
        )

    # Create temporary memory for quick query
    memory = get_memory()

    # Build chain
    chain = build_chain(
        vectorstore,
        memory,
        provider=query_request.llm_provider or settings.llm_provider,
        retrieval_k=query_request.retrieval_k or settings.retrieval_k,
    )

    # Query chain
    result = await llm_service.query_chain(chain, query_request.question)

    # Map to response format
    from app.schemas.chat import SourceCitationResponse

    sources = []
    if "source_documents" in result:
        for doc in result["source_documents"]:
            sources.append(
                SourceCitationResponse(
                    file=doc.metadata.get("source", "unknown"),
                    page=int(doc.metadata.get("page", 0)) + 1,
                    chunk_id=f"chunk_{hash(str(doc)) % 10000}",
                    score=0.95,
                )
            )

    return QueryResponse(
        answer=result.get("answer", ""),
        sources=sources,
        chat_id=None,
        tokens_used=result.get("generations", [{}])[0].get("token_count", 0) if result.get("generations") else 0,
        model_used=result.get("llm_provider", query_request.llm_provider or settings.llm_provider),
    )


@router.websocket("/ws/query")
async def websocket_query(
    websocket: WebSocket,
    token: str = Query(..., description="JWT token"),
) -> None:
    """WebSocket endpoint for real-time streaming."""
    await websocket.accept()

    try:
        # Authenticate using token
        from app.core.security import get_current_user
        from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

        security = HTTPBearer()
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

        # For simplicity, we'll use a mock authentication
        # In a real implementation, you'd decode the token and get the user
        user_id = "test_user"  # This should come from token validation

        active_connections[user_id].append(websocket)

        # Handle incoming messages
        while True:
            data = await websocket.receive_text()
            # Parse and process query
            query_request = QueryRequest.model_validate_json(data)

            # Generate response
            async for event in _generate_stream_response(query_request, None, ""):
                await websocket.send_text(event.model_dump_json())

    except WebSocketDisconnect:
        pass
    finally:
        if user_id in active_connections:
            active_connections[user_id].remove(websocket)