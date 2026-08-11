from __future__ import annotations

import os
import sys
import hashlib
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from app.storage import runtime_dir, store


load_dotenv()


@dataclass
class Settings:
    paper_dir: Path
    paper_dirs: list[Path]
    libraries: list[dict[str, str]]
    index_dir: Path
    embedding_model: str = os.getenv(
        "EMBEDDING_MODEL",
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    )
    embedding_cache_dir: Path | None = None
    api_key: str = ""
    local_api_token: str = "local-paper-rag"
    chatbox_install_dir: str = ""
    api_provider: str = "DeepSeek"
    api_base_url: str = "https://api.deepseek.com"
    api_model: str = "deepseek-v4-flash"
    api_thinking: str = os.getenv("DEEPSEEK_THINKING", "disabled")
    top_k: int = int(os.getenv("RAG_TOP_K", "8"))

    def reload(self) -> None:
        saved = store.load()
        self.libraries = configured_libraries(saved)
        self.paper_dirs = [Path(item["path"]) for item in self.libraries]
        self.paper_dir = self.paper_dirs[0]
        self.api_key = (
            os.getenv("LLM_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or store.load_api_key()
        )
        self.local_api_token = str(saved.get("local_api_token", "local-paper-rag"))
        self.chatbox_install_dir = str(saved.get("chatbox_install_dir", ""))
        self.api_provider = str(saved.get("api_provider", "DeepSeek"))
        self.api_base_url = str(
            saved.get(
                "api_base_url",
                os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            )
        )
        self.api_model = str(
            saved.get("api_model", os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash"))
        )

    def configure(
        self,
        libraries: list[dict[str, str]],
        api_key: str,
        chatbox_install_dir: str = "",
        api_provider: str = "DeepSeek",
        api_base_url: str = "https://api.deepseek.com",
        api_model: str = "deepseek-v4-flash",
    ) -> None:
        resolved_libraries = [
            {**item, "path": str(Path(item["path"]).resolve())} for item in libraries
        ]
        resolved_dirs = [Path(item["path"]) for item in resolved_libraries]
        self.local_api_token = store.save(
            resolved_libraries,
            api_key,
            chatbox_install_dir,
            api_provider,
            api_base_url,
            api_model,
        )
        self.libraries = resolved_libraries
        self.paper_dirs = resolved_dirs
        self.paper_dir = resolved_dirs[0]
        self.api_key = api_key
        self.chatbox_install_dir = chatbox_install_dir
        self.api_provider = api_provider
        self.api_base_url = api_base_url
        self.api_model = api_model


def configured_paper_dirs(saved: dict[str, object]) -> list[Path]:
    environment_value = os.getenv("PAPER_DIRS") or os.getenv("PAPER_DIR")
    if environment_value:
        values = [
            item.strip() for item in environment_value.split(os.pathsep) if item.strip()
        ]
    else:
        stored_values = saved.get("paper_dirs")
        if isinstance(stored_values, list):
            values = [str(item) for item in stored_values if str(item).strip()]
        else:
            values = [str(saved.get("paper_dir") or Path.home() / "Documents")]
    return [Path(value).resolve() for value in values]


def configured_libraries(saved: dict[str, object]) -> list[dict[str, str]]:
    stored_libraries = saved.get("libraries")
    if isinstance(stored_libraries, list) and stored_libraries:
        libraries = []
        for item in stored_libraries:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            path = Path(str(item["path"])).resolve()
            identity = os.path.normcase(str(path))
            libraries.append(
                {
                    "id": str(
                        item.get("id")
                        or hashlib.sha1(identity.encode()).hexdigest()[:10]
                    ),
                    "name": str(item.get("name") or path.name),
                    "path": str(path),
                    "source_type": str(item.get("source_type") or "folder"),
                    "external_id": str(item.get("external_id") or ""),
                }
            )
        if libraries:
            return libraries
    libraries = []
    for path in configured_paper_dirs(saved):
        identity = os.path.normcase(str(path))
        libraries.append(
            {
                "id": hashlib.sha1(identity.encode()).hexdigest()[:10],
                "name": path.name,
                "path": str(path),
                "source_type": "folder",
                "external_id": "",
            }
        )
    return libraries


_saved = store.load()
_libraries = configured_libraries(_saved)
_paper_dirs = [Path(item["path"]) for item in _libraries]
_default_index = (
    runtime_dir() / "index"
    if os.getenv("PAPER_RAG_PACKAGED") == "1"
    else Path("./data/index")
)
_bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
_bundled_embedding_cache = _bundle_root / "fastembed_cache"
settings = Settings(
    paper_dir=_paper_dirs[0],
    paper_dirs=_paper_dirs,
    libraries=_libraries,
    index_dir=Path(os.getenv("INDEX_DIR", str(_default_index))).resolve(),
    api_key=os.getenv("LLM_API_KEY")
    or os.getenv("DEEPSEEK_API_KEY")
    or store.load_api_key(),
    local_api_token=str(_saved.get("local_api_token", "local-paper-rag")),
    chatbox_install_dir=str(_saved.get("chatbox_install_dir", "")),
    api_provider=str(_saved.get("api_provider", "DeepSeek")),
    api_base_url=str(
        _saved.get(
            "api_base_url", os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        )
    ),
    api_model=str(
        _saved.get("api_model", os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash"))
    ),
    embedding_cache_dir=_bundled_embedding_cache
    if _bundled_embedding_cache.exists()
    else None,
)
