from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import (
    FileResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from app.annotations import store as annotation_store
from app.config import settings
from app.commands import (
    format_paper_list,
    paper_label,
    parse_paper_command,
    resolve_papers,
)
from app.indexer import (
    INDEX_SCHEMA_VERSION,
    PaperLibrary,
    build_index,
    load_index_manifest,
    migration_reason,
)
from app.pdf_processing import recursive_pdfs
from app.prompts import RETRIEVAL_POLICY
from app.retrieval import HybridRetriever, SearchResult
from app.storage import config_dir, runtime_dir
from app.zotero import discover_zotero, zotero_attachments


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str | list[dict[str, object]]


class ChatRequest(BaseModel):
    model: str | None = None
    messages: list[Message]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = Field(default=3000, ge=1)
    paper_ids: list[str] = Field(default_factory=list)


class SearchRequest(BaseModel):
    query: str
    top_k: int = Field(default=8, ge=1, le=30)
    library_id: str | None = None
    source_paths: list[str] = Field(default_factory=list)


class LibraryRequest(BaseModel):
    name: str = ""
    path: str


class SetupRequest(BaseModel):
    paper_dir: str = ""
    paper_dirs: list[str] = Field(default_factory=list)
    libraries: list[LibraryRequest] = Field(default_factory=list)
    zotero_data_dir: str = ""
    zotero_library_ids: list[int] = Field(default_factory=list)
    api_key: str = ""
    api_provider: str = "DeepSeek"
    api_base_url: str = "https://api.deepseek.com"
    api_model: str = "deepseek-v4-flash"
    install_chatbox: bool = True
    chatbox_install_dir: str = ""
    open_paper_folder: bool = True


class TranslationRequest(BaseModel):
    text: str = Field(min_length=1, max_length=12000)
    target_language: str = "简体中文"


class AnnotationRequest(BaseModel):
    paper_id: str
    paper_title: str = ""
    page: int = Field(default=1, ge=1)
    selected_text: str = Field(default="", max_length=30000)
    note: str = Field(default="", max_length=30000)
    color: str = "yellow"
    rects: list[dict[str, float]] = Field(default_factory=list)


class AnnotationUpdateRequest(BaseModel):
    note: str = Field(default="", max_length=30000)
    color: str = "yellow"


retriever: HybridRetriever | None = None
build_task: asyncio.Task | None = None
runtime_state: dict[str, object] = {
    "stage": "not_configured",
    "current": 0,
    "total": 1,
    "message": "请命名论文库并配置模型 API",
    "error": None,
}


def resource_path(relative: str) -> Path:
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return bundle_root / relative


def index_exists() -> bool:
    return (settings.index_dir / "chunks.jsonl").exists() and (
        settings.index_dir / "qdrant"
    ).exists()


def index_supports_named_libraries() -> bool:
    chunks_path = settings.index_dir / "chunks.jsonl"
    if not chunks_path.exists():
        return False
    try:
        with chunks_path.open("r", encoding="utf-8") as handle:
            first_chunk = json.loads(handle.readline())
        return bool(first_chunk.get("library_id"))
    except (OSError, json.JSONDecodeError):
        return False


@asynccontextmanager
async def lifespan(_: FastAPI):
    global retriever
    settings.reload()
    if index_exists():
        try:
            retriever = HybridRetriever()
            runtime_state.update(
                stage="ready",
                current=1,
                total=1,
                message="索引已就绪",
                error=None,
            )
        except Exception as exc:
            runtime_state.update(stage="error", message="索引加载失败", error=str(exc))
    yield
    if retriever is not None:
        retriever.close()


app = FastAPI(title="PaperRAG", version="0.9.0-alpha", lifespan=lifespan)
app.mount(
    "/static",
    StaticFiles(directory=str(resource_path("app/static"))),
    name="static",
)


@app.middleware("http")
async def disable_workbench_cache(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path in {"/workbench", "/setup"} or path.startswith(
        ("/static/workbench", "/static/vendor/pdfjs/")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


def get_retriever() -> HybridRetriever:
    if retriever is None:
        raise HTTPException(status_code=503, detail="索引尚未就绪，请先完成配置")
    return retriever


def verify_local_token(authorization: str | None) -> None:
    # The packaged server binds exclusively to 127.0.0.1. Chatbox's API key is
    # only a provider compatibility placeholder; PaperRAG uses the encrypted
    # upstream credential configured on its own setup page.
    return


def format_context(results: list[SearchResult]) -> tuple[str, str]:
    blocks: list[str] = []
    sources: list[str] = []
    for index, result in enumerate(results, start=1):
        item = result.payload
        label = f"S{index}"
        library = (
            item.get("library")
            or Path(item.get("paper_dir") or "").name
            or "默认论文库"
        )
        blocks.append(
            f"[{label}] library={library}; {item['title']} ({item.get('year') or 'n.d.'}), "
            f"{item.get('venue') or 'unknown venue'}, page {item['page']}\n{item['text']}"
        )
        paper_id = stable_paper_id(item.get("source_path") or item["filename"])
        source = (
            f"[{label}] [{library}] [{item['title']}](/pdf/{paper_id}) "
            f"({item.get('year') or 'n.d.'}), p. {item['page']} — `{item['filename']}`"
        )
        if item.get("url"):
            source += f" — {item['url']}"
        sources.append(source)
    return "\n\n".join(blocks), "\n".join(sources)


def message_text(message: Message) -> str:
    if isinstance(message.content, str):
        return message.content
    parts: list[str] = []
    for part in message.content:
        value = part.get("text") or part.get("content")
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, dict) and isinstance(value.get("value"), str):
            parts.append(str(value["value"]))
    return "\n".join(parts).strip()


def last_user_question(messages: list[Message]) -> str:
    for message in reversed(messages):
        if message.role == "user":
            text = message_text(message)
            if text:
                return text
    raise HTTPException(status_code=400, detail="At least one user message is required")


def llm_client(api_key: str | None = None, base_url: str | None = None) -> AsyncOpenAI:
    key = api_key or settings.api_key
    if not key:
        raise HTTPException(status_code=503, detail="模型 API Key 尚未配置")
    return AsyncOpenAI(api_key=key, base_url=base_url or settings.api_base_url)


def upstream_messages(request: ChatRequest, context: str) -> list[dict[str, str]]:
    system_prompt = RETRIEVAL_POLICY + "\n\nEVIDENCE:\n" + context
    history = [
        {"role": message.role, "content": message_text(message)}
        for message in request.messages[-8:]
        if message_text(message)
    ]
    return [{"role": "system", "content": system_prompt}, *history]


def library_ids_for_model(model: str | None) -> set[str] | None:
    prefix = "paper-rag-lib-"
    if model and model.startswith(prefix):
        return {model.removeprefix(prefix)}
    return None


def stable_paper_id(source_path: object) -> str:
    identity = os.path.normcase(str(Path(str(source_path)).resolve()))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def indexed_papers(library_ids: set[str] | None = None) -> list[dict]:
    return [
        {
            **paper,
            "paper_id": stable_paper_id(paper.get("source_path") or paper["filename"]),
        }
        for paper in get_retriever().list_papers(library_ids)
    ]


def update_progress(stage: str, current: int, total: int, message: str) -> None:
    runtime_state.update(
        stage=stage,
        current=current,
        total=max(total, 1),
        message=message,
        error=None,
    )


def resolve_libraries(request: SetupRequest) -> list[PaperLibrary]:
    if request.libraries:
        raw_values = [(item.name, item.path) for item in request.libraries]
    else:
        paths = request.paper_dirs or request.paper_dir.splitlines()
        raw_values = [("", path) for path in paths]
    libraries: list[PaperLibrary] = []
    seen: set[str] = set()
    for raw_name, raw_value in raw_values:
        value = raw_value.strip()
        if not value:
            continue
        directory = Path(value).expanduser().resolve()
        identity = os.path.normcase(str(directory))
        if identity not in seen:
            seen.add(identity)
            library_id = hashlib.sha1(identity.encode()).hexdigest()[:10]
            libraries.append(
                PaperLibrary(library_id, raw_name.strip() or directory.name, directory)
            )
    if request.zotero_library_ids:
        data_dir = Path(request.zotero_data_dir).expanduser().resolve()
        discovery = discover_zotero(data_dir)
        names = {
            int(item["library_id"]): str(item["name"])
            for item in discovery.get("libraries", [])
        }
        for zotero_library_id in request.zotero_library_ids:
            if zotero_library_id not in names:
                raise ValueError(f"Zotero 库不存在：{zotero_library_id}")
            source_identity = f"zotero|{data_dir}|{zotero_library_id}"
            library_id = "zotero-" + hashlib.sha1(source_identity.encode()).hexdigest()[:10]
            libraries.append(
                PaperLibrary(
                    library_id,
                    names[zotero_library_id],
                    data_dir,
                    "zotero",
                    str(zotero_library_id),
                )
            )
    return libraries


def count_library_pdfs(library: PaperLibrary) -> tuple[int, int]:
    if library.source_type == "zotero":
        attachments, missing = zotero_attachments(
            library.path, int(library.external_id)
        )
        return len(attachments), missing
    return len(recursive_pdfs(library.path)), 0


def chatbox_deep_link() -> str:
    port = int(os.getenv("PAPER_RAG_PORT", "8765"))
    chat_models = [
        {
            "modelId": "paper-rag-all",
            "nickname": f"全部论文库（{settings.api_provider}: {settings.api_model}）",
            "type": "chat",
            "contextWindow": 100000,
            "maxOutput": 8000,
        }
    ]
    chat_models.extend(
        {
            "modelId": f"paper-rag-lib-{library['id']}",
            "nickname": f"{library['name']}（{settings.api_provider}: {settings.api_model}）",
            "type": "chat",
            "contextWindow": 100000,
            "maxOutput": 8000,
        }
        for library in settings.libraries
    )
    provider = {
        "id": "local.paper-rag",
        "name": "本地论文 RAG",
        "type": "openai",
        "iconUrl": "https://chatboxai.app/favicon.ico",
        "urls": {"website": f"http://127.0.0.1:{port}/setup"},
        "settings": {
            "apiHost": f"http://127.0.0.1:{port}",
            "apiKey": settings.local_api_token,
            "models": chat_models,
        },
    }
    encoded = base64.b64encode(
        json.dumps(provider, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    return "chatbox://provider/import?config=" + urllib.parse.quote(encoded, safe="")


def install_and_launch_chatbox(
    paper_dirs: list[Path],
    install_chatbox: bool,
    open_folder: bool,
    chatbox_install_dir: str = "",
) -> None:
    if os.getenv("PAPER_RAG_DISABLE_EXTERNAL_LAUNCH") == "1":
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if install_chatbox:
        winget = os.getenv("LOCALAPPDATA", "") + r"\Microsoft\WindowsApps\winget.exe"
        executable = winget if Path(winget).exists() else "winget"
        try:
            command = [
                executable,
                "install",
                "--id",
                "Bin-Huang.Chatbox",
                "-e",
                "--silent",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ]
            if chatbox_install_dir.strip():
                command.extend(
                    [
                        "--location",
                        str(Path(chatbox_install_dir).expanduser().resolve()),
                    ]
                )
            subprocess.run(
                command,
                check=False,
                creationflags=flags,
                timeout=600,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if open_folder and os.name == "nt":
        for paper_dir in paper_dirs:
            try:
                os.startfile(str(paper_dir))
            except OSError:
                pass
    if os.name == "nt":
        try:
            os.startfile(chatbox_deep_link())
        except OSError:
            pass


async def rebuild_index(request: SetupRequest, libraries: list[PaperLibrary]) -> None:
    global retriever
    try:
        if retriever is not None:
            retriever.close()
            retriever = None
        summary = await asyncio.to_thread(
            build_index,
            libraries,
            settings.index_dir,
            False,
            update_progress,
        )
        retriever = await asyncio.to_thread(HybridRetriever)
        runtime_state.update(
            stage="ready",
            current=1,
            total=1,
            message=(
                f"已联合索引 {summary['libraries']} 个论文库、"
                f"{summary['papers']} 篇论文、{summary['chunks']} 个文本块"
            ),
            error=None,
            summary=summary,
        )
        await asyncio.to_thread(
            install_and_launch_chatbox,
            [library.path for library in libraries],
            request.install_chatbox,
            request.open_paper_folder,
            request.chatbox_install_dir,
        )
    except Exception as exc:
        runtime_state.update(stage="error", message="配置或索引失败", error=str(exc))


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/setup")


@app.get("/setup", include_in_schema=False)
async def setup_page():
    return FileResponse(resource_path("app/static/setup.html"))


@app.get("/workbench", include_in_schema=False)
async def workbench_page():
    return FileResponse(resource_path("app/static/workbench.html"))


@app.get("/api/setup/state")
async def setup_state() -> dict[str, object]:
    summary_path = settings.index_dir / "summary.json"
    try:
        saved_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        saved_summary = {}
    paper_count = int(
        (runtime_state.get("summary") or {}).get("papers", 0)
        if isinstance(runtime_state.get("summary"), dict)
        else saved_summary.get("papers", 0)
    )
    if not paper_count and runtime_state.get("stage") in {
        "queued",
        "extracting",
        "embedding",
    }:
        paper_count = int(runtime_state.get("total") or 0)
    return {
        **runtime_state,
        "configured": bool(
            settings.api_key
            and settings.paper_dirs
            and all(paper_dir.exists() for paper_dir in settings.paper_dirs)
        ),
        "paper_dir": str(settings.paper_dir),
        "paper_dirs": [str(paper_dir) for paper_dir in settings.paper_dirs],
        "libraries": settings.libraries,
        "library_count": len(settings.paper_dirs),
        "paper_count": paper_count,
        "api_configured": bool(settings.api_key),
        "deepseek_configured": bool(settings.api_key),
        "api_provider": settings.api_provider,
        "api_base_url": settings.api_base_url,
        "api_model": settings.api_model,
        "chatbox_install_dir": settings.chatbox_install_dir,
        "index_dir": str(settings.index_dir),
        "config_dir": str(config_dir()),
        "log_file": str(runtime_dir() / "paper-rag.log"),
        "index_schema_version": (load_index_manifest(settings.index_dir) or {}).get(
            "schema_version"
        ),
        "current_index_schema_version": INDEX_SCHEMA_VERSION,
        "migration_required": bool(
            index_exists() and migration_reason(settings.index_dir)
        ),
        "migration_reason": migration_reason(settings.index_dir)
        if index_exists()
        else "",
        "chatbox_link": chatbox_deep_link()
        if runtime_state["stage"] == "ready"
        else None,
    }


@app.get("/api/zotero/discover")
async def zotero_discover(data_dir: str = "") -> dict[str, object]:
    try:
        path = Path(data_dir).expanduser().resolve() if data_dir.strip() else None
        return discover_zotero(path)
    except (FileNotFoundError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/setup/configure", status_code=202)
async def configure(request: SetupRequest) -> dict[str, object]:
    global build_task
    if build_task is not None and not build_task.done():
        raise HTTPException(status_code=409, detail="索引任务正在运行")
    try:
        libraries = resolve_libraries(request)
    except (FileNotFoundError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not libraries:
        raise HTTPException(status_code=400, detail="请至少填写一个论文文件夹")
    missing_dirs = [
        str(library.path) for library in libraries if not library.path.is_dir()
    ]
    if missing_dirs:
        raise HTTPException(
            status_code=400,
            detail="以下论文文件夹不存在：" + "；".join(missing_dirs),
        )
    counts = [count_library_pdfs(library) for library in libraries]
    pdf_count = sum(local for local, _ in counts)
    missing_zotero_pdfs = sum(missing for _, missing in counts)
    if pdf_count == 0:
        raise HTTPException(
            status_code=400, detail="这些文件夹及其子文件夹中没有 PDF 文件"
        )
    effective_api_key = request.api_key.strip() or settings.api_key
    if not effective_api_key:
        raise HTTPException(status_code=400, detail="请填写模型 API Key")
    try:
        if not request.api_base_url.strip() or not request.api_model.strip():
            raise RuntimeError("请填写 API Base URL 和模型 ID")
        models = await llm_client(
            effective_api_key, request.api_base_url.strip()
        ).models.list()
        if not models.data:
            raise RuntimeError("模型服务未返回可用模型")
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"模型 API 配置验证失败：{exc}"
        ) from exc
    chatbox_install_dir = request.chatbox_install_dir.strip()
    if chatbox_install_dir:
        chatbox_install_dir = str(Path(chatbox_install_dir).expanduser().resolve())
        request.chatbox_install_dir = chatbox_install_dir
    library_records = [
        {
            "id": library.id,
            "name": library.name,
            "path": str(library.path),
            "source_type": library.source_type,
            "external_id": library.external_id,
        }
        for library in libraries
    ]
    settings.configure(
        library_records,
        effective_api_key,
        chatbox_install_dir,
        request.api_provider.strip() or "自定义模型",
        request.api_base_url.strip().rstrip("/"),
        request.api_model.strip(),
    )
    runtime_state.update(
        stage="queued",
        current=0,
        total=pdf_count,
        message=(
            f"正在扫描 {len(libraries)} 个论文库，共 {pdf_count} 篇本地 PDF"
            + (
                f"；Zotero 另有 {missing_zotero_pdfs} 个附件尚未下载，已跳过"
                if missing_zotero_pdfs
                else ""
            )
        ),
        error=None,
    )
    build_task = asyncio.create_task(rebuild_index(request, libraries))
    return {
        "accepted": True,
        "reindexed": True,
        "libraries": len(libraries),
        "papers": pdf_count,
        "missing_zotero_pdfs": missing_zotero_pdfs,
    }


@app.post("/api/setup/open")
async def open_apps() -> dict[str, bool]:
    if runtime_state["stage"] != "ready":
        raise HTTPException(status_code=409, detail="索引尚未完成")
    await asyncio.to_thread(
        install_and_launch_chatbox, settings.paper_dirs, False, True
    )
    return {"opened": True}


def exit_process_after_response() -> None:
    time.sleep(0.8)
    os._exit(0)


@app.post("/api/setup/shutdown")
async def shutdown_server() -> dict[str, bool]:
    global retriever
    if build_task is not None and not build_task.done():
        raise HTTPException(
            status_code=409, detail="索引任务运行中，暂时不能关闭服务器"
        )
    if retriever is not None:
        retriever.close()
        retriever = None
    threading.Thread(target=exit_process_after_response, daemon=True).start()
    return {"shutting_down": True}


@app.get("/health")
async def health() -> dict[str, object]:
    engine = get_retriever()
    return {
        "status": "ok",
        "libraries": len(
            {
                chunk.get("paper_dir", "")
                for chunk in engine.chunks
                if chunk.get("paper_dir")
            }
        )
        or len(settings.paper_dirs),
        "papers": len(
            {chunk.get("source_path") or chunk["filename"] for chunk in engine.chunks}
        ),
        "chunks": len(engine.chunks),
        "api_configured": bool(settings.api_key),
        "deepseek_configured": bool(settings.api_key),
        "provider": settings.api_provider,
        "model": settings.api_model,
    }


@app.get("/v1/models")
async def models(authorization: str | None = Header(default=None)) -> dict[str, object]:
    verify_local_token(authorization)
    model_records = [{"id": "paper-rag-all", "object": "model", "owned_by": "local"}]
    model_records.extend(
        {
            "id": f"paper-rag-lib-{library['id']}",
            "object": "model",
            "owned_by": "local",
        }
        for library in settings.libraries
    )
    return {
        "object": "list",
        "data": model_records,
    }


@app.post("/search")
async def search(request: SearchRequest) -> dict[str, object]:
    library_ids = {request.library_id} if request.library_id else None
    source_paths = set(request.source_paths) or None
    results = get_retriever().search(
        request.query, request.top_k, library_ids, source_paths
    )
    return {
        "query": request.query,
        "results": [
            {
                "score": result.score,
                **result.payload,
                "text": result.payload["text"][:700],
            }
            for result in results
        ],
    }


@app.get("/papers")
async def papers(library_id: str | None = None) -> dict[str, object]:
    library_ids = {library_id} if library_id else None
    records = indexed_papers(library_ids)
    return {"count": len(records), "papers": records}


@app.get("/pdf/{paper_id}", include_in_schema=False)
async def paper_pdf(paper_id: str):
    paper = next(
        (record for record in indexed_papers() if record["paper_id"] == paper_id),
        None,
    )
    if paper is None:
        raise HTTPException(status_code=404, detail="论文不存在或尚未建立索引")
    source = Path(str(paper.get("source_path") or ""))
    if not source.is_file() or source.suffix.lower() != ".pdf":
        raise HTTPException(status_code=404, detail="原始 PDF 文件不存在")
    safe_name = str(paper.get("filename") or source.name).replace('"', "")
    encoded_name = urllib.parse.quote(safe_name)
    return FileResponse(
        source,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f"inline; filename=\"paper.pdf\"; filename*=UTF-8''{encoded_name}"
            )
        },
    )


def local_chat_response(request: ChatRequest, completion_id: str, text: str):
    model = request.model or "paper-rag-all"
    if request.stream:

        async def event_stream() -> AsyncIterator[str]:
            payload = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {"index": 0, "delta": {"content": text}, "finish_reason": None}
                ],
            }
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            done = {
                **payload,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": None,
    }


@app.post("/v1/chat/completions")
async def chat_completions(
    request: ChatRequest, authorization: str | None = Header(default=None)
):
    verify_local_token(authorization)
    question = last_user_question(request.messages)
    library_ids = library_ids_for_model(request.model)
    engine = get_retriever()
    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    command = parse_paper_command(question)
    available_papers = indexed_papers(library_ids)
    requested_papers: list[dict] | None = None
    if request.paper_ids:
        requested_ids = set(request.paper_ids)
        requested_papers = [
            paper
            for paper in available_papers
            if paper.get("paper_id") in requested_ids
        ]
        if len(requested_papers) != len(requested_ids):
            return local_chat_response(
                request,
                completion_id,
                "有论文不在当前论文库范围内，或者已经从索引中移除。请刷新工作台后重试。",
            )
    if command and command.kind == "list":
        return local_chat_response(
            request,
            completion_id,
            format_paper_list(requested_papers or available_papers),
        )

    source_paths: set[str] | None = None
    scope_text = "检索范围：当前选择的全部论文。"
    retrieval_query = question
    top_k = settings.top_k
    if requested_papers and not command:
        source_paths = {str(paper["source_path"]) for paper in requested_papers}
        scope_text = "检索范围：" + "；".join(
            paper_label(paper) for paper in requested_papers
        )
        top_k = (
            12
            if len(requested_papers) == 1
            else min(24, max(16, len(requested_papers) * 6))
        )
    elif command:
        selection = resolve_papers(
            command.selectors, requested_papers or available_papers
        )
        if selection.error:
            return local_chat_response(request, completion_id, selection.error)
        source_paths = {
            str(paper.get("source_path") or paper.get("filename"))
            for paper in selection.papers
        }
        scope_text = "检索范围：" + "；".join(
            paper_label(paper) for paper in selection.papers
        )
        retrieval_query = command.query or "；".join(command.selectors)
        top_k = 12 if command.kind == "paper" else 16

    results = engine.search(
        retrieval_query,
        top_k=top_k,
        library_ids=library_ids,
        source_paths=source_paths,
    )
    if not results:
        return local_chat_response(
            request,
            completion_id,
            scope_text + "\n\n在该范围内没有检索到足够的相关文本，因此未调用上游模型。",
        )
    context, sources = format_context(results)
    client = llm_client()
    extra_body = (
        {"thinking": {"type": settings.api_thinking}}
        if settings.api_provider.lower() == "deepseek"
        else None
    )

    if request.stream:

        async def event_stream() -> AsyncIterator[str]:
            prefix = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": request.model or "paper-rag-all",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": scope_text + "\n\n"},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(prefix, ensure_ascii=False)}\n\n"
            request_kwargs = {
                "model": settings.api_model,
                "messages": upstream_messages(request, context),
                "max_tokens": request.max_tokens,
                "stream": True,
            }
            if extra_body:
                request_kwargs["extra_body"] = extra_body
            upstream = await client.chat.completions.create(**request_kwargs)
            async for chunk in upstream:
                content = chunk.choices[0].delta.content or ""
                if content:
                    payload = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": request.model or "paper-rag-all",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": content},
                                "finish_reason": None,
                            }
                        ],
                    }
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            source_text = "\n\n---\nSources\n" + sources
            payload = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": request.model or "paper-rag-all",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": source_text},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            done = {
                **payload,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    request_kwargs = {
        "model": settings.api_model,
        "messages": upstream_messages(request, context),
        "max_tokens": request.max_tokens,
        "stream": False,
    }
    if extra_body:
        request_kwargs["extra_body"] = extra_body
    response = await client.chat.completions.create(**request_kwargs)
    answer = (
        scope_text
        + "\n\n"
        + (response.choices[0].message.content or "")
        + "\n\n---\nSources\n"
        + sources
    )
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": request.model or "paper-rag-all",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": "stop",
            }
        ],
        "usage": getattr(response, "usage", None),
    }


@app.post("/api/workbench/chat")
async def workbench_chat(request: ChatRequest):
    return await chat_completions(
        request, authorization=f"Bearer {settings.local_api_token}"
    )


@app.post("/api/workbench/translate")
async def translate_selection(request: TranslationRequest) -> dict[str, str]:
    """Translate only the user's explicit selection with the configured upstream API."""
    client = llm_client()
    kwargs: dict[str, object] = {
        "model": settings.api_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are an academic translator. Translate the supplied passage into "
                    f"{request.target_language}. Preserve equations, citations, terminology, "
                    "paragraph structure, and uncertainty. Return only the translation."
                ),
            },
            {"role": "user", "content": request.text},
        ],
        "stream": False,
        "max_tokens": 4000,
    }
    if settings.api_provider.lower() == "deepseek":
        kwargs["extra_body"] = {"thinking": {"type": settings.api_thinking}}
    try:
        response = await client.chat.completions.create(**kwargs)
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=f"翻译 API 调用失败：{exc}"
        ) from exc
    return {"translation": response.choices[0].message.content or ""}


@app.get("/api/annotations")
async def list_annotations(paper_id: str | None = None) -> dict[str, object]:
    records = annotation_store.list(paper_id)
    return {"count": len(records), "annotations": records}


@app.post("/api/annotations", status_code=201)
async def create_annotation(request: AnnotationRequest) -> dict:
    if not request.selected_text.strip() and not request.note.strip():
        raise HTTPException(status_code=400, detail="批注文字和笔记不能同时为空")
    return annotation_store.create(request.model_dump())


@app.patch("/api/annotations/{annotation_id}")
async def update_annotation(
    annotation_id: str, request: AnnotationUpdateRequest
) -> dict:
    record = annotation_store.update(annotation_id, request.model_dump())
    if record is None:
        raise HTTPException(status_code=404, detail="批注不存在")
    return record


@app.delete("/api/annotations/{annotation_id}")
async def delete_annotation(annotation_id: str) -> dict[str, bool]:
    if not annotation_store.delete(annotation_id):
        raise HTTPException(status_code=404, detail="批注不存在")
    return {"deleted": True}


@app.get("/api/annotations/export")
async def export_annotations() -> PlainTextResponse:
    return PlainTextResponse(
        annotation_store.export_markdown(),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="paper-rag-annotations.md"'
        },
    )
