from __future__ import annotations

import logging
import os
import threading
import urllib.request
import webbrowser


os.environ.setdefault("PAPER_RAG_PACKAGED", "1")
os.environ.setdefault("PAPER_RAG_PORT", "8765")


def server_is_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/setup/state", timeout=1
        ):
            return True
    except Exception:
        return False


def open_setup(port: int) -> None:
    webbrowser.open(f"http://127.0.0.1:{port}/setup")


def main() -> None:
    port = int(os.getenv("PAPER_RAG_PORT", "8765"))
    if server_is_running(port):
        open_setup(port)
        return
    from app.storage import runtime_dir

    log_dir = runtime_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=log_dir / "paper-rag.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    threading.Timer(2.0, open_setup, args=(port,)).start()
    import uvicorn
    from app.main import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_config=None)


if __name__ == "__main__":
    main()
