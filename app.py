"""Entry point for Bella Vista Reservation Agent.

Run:
    python app.py
    .venv/Scripts/python.exe app.py

This starts uvicorn on the host/port configured in Settings (default
127.0.0.1:8000). The URL is printed on startup.
"""
from __future__ import annotations

import uvicorn

from app.config import Settings
from app.main import create_app


def main() -> None:
    settings = Settings.from_env()  # also loads a local .env
    url = f"http://{settings.host}:{settings.port}"
    print(f"Bella Vista Reservation Agent starting at {url}")
    if settings.agent_ready:
        print(f"Conversation agent: OpenAI Responses API (model={settings.openai_model})")
    else:
        reason = settings.agent_not_ready_reason()
        print(
            "WARNING: OpenAI agent is NOT configured "
            f"(reason={reason}). The UI and /health will load, but POST /chat will "
            "return 503 until OPENAI_API_KEY is set in the server .env and you restart."
        )
    print("Press Ctrl+C to stop.")
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    main()
