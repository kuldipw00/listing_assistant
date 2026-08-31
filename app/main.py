import logging
import json
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import ListingRepository
from app.models import ChatRequest, ChatResponse
from app.workflow import build_chat_graph
from app.ai import generate_answer, stream_answer

settings = get_settings()
repository = ListingRepository(settings.database_path)
chat_graph = build_chat_graph(repository, settings)
LOG = logging.getLogger(__name__)
_rate_windows: dict[str, deque[float]] = defaultdict(deque)


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    repository.initialise()
    yield


app = FastAPI(title="Dar Listings Assistant", version="1.0.0", docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False, allow_methods=["GET", "POST"], allow_headers=["Content-Type"], max_age=600)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


@app.middleware("http")
async def protections(request: Request, call_next):
    if request.method == "POST" and int(request.headers.get("content-length", 0)) > settings.max_request_bytes:
        return JSONResponse({"detail": "Request body is too large."}, status_code=413)
    client = request.client.host if request.client else "unknown"
    now, window = time.monotonic(), _rate_windows[client]
    while window and window[0] <= now - 60:
        window.popleft()
    if len(window) >= 20:
        return JSONResponse({"detail": "Too many requests. Please try again shortly."}, status_code=429, headers={"Retry-After": "60"})
    window.append(now)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' https: data:; base-uri 'none'; frame-ancestors 'none'"
    return response


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/ready")
async def ready():
    try:
        return {"status": "ready", "listings": repository.count(), "sources": repository.counts_by_source(), "llm_configured": bool(settings.openrouter_api_key), "model": settings.openrouter_model}
    except Exception as error:
        raise HTTPException(status_code=503, detail="Database is unavailable") from error


@app.get("/api/listings")
async def listings(source: str = "all", limit: int = 20):
    if source not in {"all", "dar_global", "wasalt"}:
        raise HTTPException(status_code=422, detail="Unknown source")
    return repository.recent(source, max(1, min(limit, 50)))


@app.post("/api/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest):
    try:
        result = await chat_graph.ainvoke({"message": payload.message, "source": payload.source, "history": payload.history}, {"recursion_limit": 6})
        if not result["answer"]:
            result["answer"] = await generate_answer(payload.message, result["matches"], settings.openrouter_api_key or "", settings.openrouter_model, payload.history)
    except Exception as error:
        # Raw prompt text must never be included in logs because it can be sensitive.
        LOG.warning("Chat workflow failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="The AI service is temporarily unavailable. Please retry shortly.") from error
    return ChatResponse(answer=result["answer"], citations=result["citations"], grounded=result["grounded"])


def _sse(event: str, payload: object) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.post("/api/chat/stream")
async def stream_chat(payload: ChatRequest):
    try:
        result = await chat_graph.ainvoke({"message": payload.message, "source": payload.source, "history": payload.history}, {"recursion_limit": 6})
    except Exception as error:
        LOG.warning("Chat workflow preparation failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="The assistant is temporarily unavailable. Please retry shortly.") from error

    async def events():
        citations = [item.model_dump(mode="json") for item in result["citations"]]
        yield _sse("meta", {"citations": citations, "grounded": result["grounded"]})
        if result["answer"]:
            yield _sse("token", {"text": result["answer"]})
            yield _sse("done", {})
            return
        try:
            async for token in stream_answer(payload.message, result["matches"], settings.openrouter_api_key or "", settings.openrouter_model, payload.history):
                yield _sse("token", {"text": token})
        except Exception as error:
            LOG.warning("Streamed OpenRouter call failed: %s", type(error).__name__)
            yield _sse("error", {"message": "The AI service is temporarily unavailable. Please retry."})
        yield _sse("done", {})

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
