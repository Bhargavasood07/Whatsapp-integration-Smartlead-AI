"""Cross-platform FastAPI launcher (ensures SelectorEventLoop on Windows for async psycopg)."""

import asyncio
import os
import sys

import uvicorn

if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    host = os.getenv("API_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.getenv("API_PORT", "8000"))
    config = uvicorn.Config("app.main:app", host=host, port=port, loop="asyncio")
    server = uvicorn.Server(config)
    asyncio.run(server.serve())
