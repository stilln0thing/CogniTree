"""
main.py — FastAPI Gateway entrypoint for CogniTree backend server.
"""

import os
import sys
from contextlib import asynccontextmanager

# Make the project importable when run as `python python_backend/server/main.py`.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from python_backend.config import checkpoint_db_path, load_environment

# Load .env / config.json before any module reads os.environ.
load_environment()

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import MemorySaver

from python_backend.engine.graph import build_graph, set_compiled_graph
from python_backend.logger import setup_logger
from python_backend.server.routes.rest import router as rest_router
from python_backend.server.routes.ws import router as ws_router

logger = setup_logger("cognitree.server.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Open a durable SQLite checkpointer for the app lifetime. If the SQLite saver
    is unavailable, fall back to the in-process MemorySaver so the server still
    starts (state is then lost on restart).
    """
    db_path = checkpoint_db_path()
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    try:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            set_compiled_graph(build_graph(saver))
            app.state.checkpointer = "sqlite"
            logger.info("Durable checkpointer ready at %s", db_path)
            yield
    except Exception as exc:
        logger.error("SQLite checkpointer unavailable (%s); falling back to in-memory.", exc)
        set_compiled_graph(build_graph(MemorySaver()))
        app.state.checkpointer = "memory"
        yield


app = FastAPI(
    title="CogniTree Backend Gateway",
    description="Stateful Tree-Native Autonomous AI Agent Server",
    version="1.0.0",
    lifespan=lifespan,
)

_allowed_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    # Wildcard + credentials is rejected by browsers; only enable with explicit origins.
    allow_credentials=_allowed_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(rest_router)
app.include_router(ws_router)

web_ui_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../web_ui"))
if os.path.exists(web_ui_dir):
    app.mount("/ui", StaticFiles(directory=web_ui_dir, html=True), name="web_ui")


@app.get("/", include_in_schema=False)
async def root():
    """Redirect the bare host to the canvas UI when available."""
    if os.path.exists(web_ui_dir):
        return RedirectResponse(url="/ui")
    return {"service": "CogniTree Backend", "docs": "/docs"}


def start():
    """Launches Uvicorn development server."""
    port = int(os.getenv("PORT", "8765"))
    print(f"Starting CogniTree FastAPI server on http://localhost:{port} ...")
    print(f"Web UI Canvas available at http://localhost:{port}/ui")
    uvicorn.run("python_backend.server.main:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    start()
