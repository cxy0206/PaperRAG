from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from fastembed import TextEmbedding
from qdrant_client import QdrantClient, models

from app.config import settings
from app.pdf_processing import extract_paper, file_sha256, recursive_pdfs
from app.zotero import zotero_attachments


COLLECTION = "paper_chunks"
INDEX_SCHEMA_VERSION = 2
PARSER_VERSION = "2.3"
EMBEDDING_INPUT_VERSION = "2"
CHUNK_SIZE = 1800
CHUNK_OVERLAP = 250


@dataclass
class Chunk:
    id: int
    text: str
    filename: str
    title: str
    authors: str
    doi: str
    year: str
    venue: str
    url: str
    page: int
    chunk: int
    extraction_method: str
    library: str
    library_id: str
    paper_dir: str
    relative_path: str
    source_path: str
    zotero_item_key: str = ""
    zotero_attachment_key: str = ""
    zotero_library_id: str = ""
    zotero_select_uri: str = ""


@dataclass(frozen=True)
class PaperLibrary:
    id: str
    name: str
    path: Path
    source_type: str = "folder"
    external_id: str = ""


@dataclass(frozen=True)
class ScannedPaper:
    library: PaperLibrary
    path: Path
    relative_path: str
    sha256: str
    size: int
    mtime_ns: int
    metadata: dict[str, str] = field(default_factory=dict, compare=False)

    @property
    def source_path(self) -> str:
        return str(self.path.resolve())


ProgressCallback = Callable[[str, int, int, str], None]


def normalize_libraries(
    values: Path | PaperLibrary | Iterable[Path | PaperLibrary],
) -> list[PaperLibrary]:
    raw_values = [values] if isinstance(values, (Path, PaperLibrary)) else list(values)
    libraries: list[PaperLibrary] = []
    seen: set[str] = set()
    for value in raw_values:
        if isinstance(value, PaperLibrary):
            path = value.path.resolve()
            library = PaperLibrary(
                value.id, value.name, path, value.source_type, value.external_id
            )
        else:
            path = Path(value).resolve()
            library_id = hashlib.sha1(os.path.normcase(str(path)).encode()).hexdigest()[
                :10
            ]
            library = PaperLibrary(library_id, path.name, path)
        identity = f"{library.source_type}|{library.external_id}|{os.path.normcase(str(path))}"
        if identity not in seen:
            seen.add(identity)
            libraries.append(library)
    return libraries


def normalize_text(text: str) -> str:
    text = text.encode("utf-8", "replace").decode("utf-8")
    text = text.replace("\x00", " ").replace("\u00ad", "")
    text = re.sub(r"(?<=\w)-\n(?=\w)", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def split_text(
    text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP
) -> list[str]:
    if len(text) <= size:
        return [text] if text else []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = max(
                text.rfind(mark, start + size // 2, end)
                for mark in (". ", "; ", ": ", "。", "；")
            )
            if boundary > start:
                end = boundary + 1
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks


def stable_id(source_key: str, page: int, chunk: int) -> int:
    digest = hashlib.sha1(f"{source_key}|{page}|{chunk}".encode()).digest()[:8]
    return int.from_bytes(digest, "big") & ((1 << 63) - 1)


def load_manifest(paper_dir: Path) -> dict[str, dict[str, str]]:
    candidates = [
        paper_dir / "paper_manifest_effective39.csv",
        paper_dir / "paper_manifest.csv",
        paper_dir / "paper_manifest_addendum.csv",
    ]
    records: dict[str, dict[str, str]] = {}
    for path in candidates:
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                key = row.get("File")
                if key:
                    records[key.replace("\\", "/")] = row
    return records


def scan_libraries(libraries: list[PaperLibrary]) -> list[ScannedPaper]:
    scanned: list[ScannedPaper] = []
    for library in libraries:
        if library.source_type == "zotero":
            attachments, _ = zotero_attachments(library.path, int(library.external_id))
            for attachment in attachments:
                stat = attachment.path.stat()
                scanned.append(
                    ScannedPaper(
                        library=library,
                        path=attachment.path,
                        relative_path=attachment.path.relative_to(library.path).as_posix(),
                        sha256=file_sha256(attachment.path),
                        size=stat.st_size,
                        mtime_ns=stat.st_mtime_ns,
                        metadata={
                            "title": attachment.title,
                            "authors": attachment.authors,
                            "doi": attachment.doi,
                            "year": attachment.year,
                            "venue": attachment.venue,
                            "url": attachment.url,
                            "zotero_item_key": attachment.item_key,
                            "zotero_attachment_key": attachment.attachment_key,
                            "zotero_library_id": str(attachment.library_id),
                            "zotero_select_uri": attachment.select_uri,
                        },
                    )
                )
            continue
        for path in recursive_pdfs(library.path):
            stat = path.stat()
            scanned.append(
                ScannedPaper(
                    library=library,
                    path=path,
                    relative_path=path.relative_to(library.path).as_posix(),
                    sha256=file_sha256(path),
                    size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                )
            )
    return scanned


def load_index_manifest(index_dir: Path) -> dict:
    path = index_dir / "index_manifest.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def migration_reason(index_dir: Path) -> str:
    manifest = load_index_manifest(index_dir)
    if not manifest:
        return "旧索引没有 v2 清单，需要执行一次全量迁移"
    if manifest.get("schema_version") != INDEX_SCHEMA_VERSION:
        return "索引格式版本已变化，需要执行一次全量迁移"
    if manifest.get("parser_version") != PARSER_VERSION:
        return "PDF 解析器版本已变化，需要执行一次全量迁移"
    if manifest.get("embedding_model") != settings.embedding_model:
        return "嵌入模型已变化，需要执行一次全量迁移"
    if manifest.get("embedding_input_version") != EMBEDDING_INPUT_VERSION:
        return "向量输入格式已变化，需要执行一次全量迁移"
    return ""


def plan_index_update(
    scanned: list[ScannedPaper], old_manifest: dict
) -> dict[str, list[str]]:
    current = {paper.source_path: paper for paper in scanned}
    previous = old_manifest.get("papers", {}) if old_manifest else {}
    current_paths, previous_paths = set(current), set(previous)
    added = sorted(current_paths - previous_paths)
    deleted = sorted(previous_paths - current_paths)
    updated: list[str] = []
    reused: list[str] = []
    for source_path in sorted(current_paths & previous_paths):
        old = previous[source_path]
        paper = current[source_path]
        if (
            old.get("sha256") != paper.sha256
            or old.get("library_id") != paper.library.id
            or old.get("library") != paper.library.name
            or old.get("relative_path") != paper.relative_path
        ):
            updated.append(source_path)
        else:
            reused.append(source_path)
    return {"added": added, "updated": updated, "deleted": deleted, "reused": reused}


def extract_scanned_paper(
    paper: ScannedPaper, manifest: dict[str, str]
) -> tuple[list[Chunk], list[str]]:
    extracted = extract_paper(paper.path, manifest)
    zotero_title = paper.metadata.get("title", "")
    if zotero_title.lower().endswith(".pdf"):
        zotero_title = ""
    title = zotero_title or extracted.metadata.title
    authors = paper.metadata.get("authors") or extracted.metadata.authors
    doi = paper.metadata.get("doi") or extracted.metadata.doi
    year = paper.metadata.get("year") or extracted.metadata.year
    venue = paper.metadata.get("venue") or extracted.metadata.venue
    url = paper.metadata.get("url") or extracted.metadata.url
    chunks: list[Chunk] = []
    for page_number, raw_text, method in extracted.pages:
        text = normalize_text(raw_text)
        for chunk_number, piece in enumerate(split_text(text), start=1):
            chunks.append(
                Chunk(
                    id=stable_id(paper.source_path, page_number, chunk_number),
                    text=piece,
                    filename=paper.path.name,
                    title=title,
                    authors=authors,
                    doi=doi,
                    year=year,
                    venue=venue,
                    url=url,
                    page=page_number,
                    chunk=chunk_number,
                    extraction_method=method,
                    library=paper.library.name,
                    library_id=paper.library.id,
                    paper_dir=str(paper.library.path),
                    relative_path=paper.relative_path,
                    source_path=paper.source_path,
                    zotero_item_key=paper.metadata.get("zotero_item_key", ""),
                    zotero_attachment_key=paper.metadata.get(
                        "zotero_attachment_key", ""
                    ),
                    zotero_library_id=paper.metadata.get("zotero_library_id", ""),
                    zotero_select_uri=paper.metadata.get("zotero_select_uri", ""),
                )
            )
    return chunks, extracted.warnings


def extract_chunks(
    libraries: list[Path | PaperLibrary], progress: ProgressCallback | None = None
) -> tuple[list[Chunk], list[dict[str, str]]]:
    normalized = normalize_libraries(libraries)
    manifests = {library.id: load_manifest(library.path) for library in normalized}
    scanned = scan_libraries(normalized)
    chunks: list[Chunk] = []
    errors: list[dict[str, str]] = []
    for index, paper in enumerate(scanned, start=1):
        if progress:
            progress(
                "extracting",
                index - 1,
                len(scanned),
                f"正在解析 [{paper.library.name}] {paper.relative_path}",
            )
        manifest = (
            manifests[paper.library.id].get(paper.relative_path)
            or manifests[paper.library.id].get(paper.path.name)
            or {}
        )
        try:
            paper_chunks, warnings = extract_scanned_paper(paper, manifest)
            chunks.extend(paper_chunks)
            errors.extend(
                {
                    "filename": paper.path.name,
                    "library": paper.library.name,
                    "source_path": paper.source_path,
                    "warning": warning,
                }
                for warning in warnings
            )
        except Exception as exc:
            errors.append(
                {
                    "filename": paper.path.name,
                    "library": paper.library.name,
                    "source_path": paper.source_path,
                    "error": str(exc),
                }
            )
    if progress:
        progress("extracting", len(scanned), len(scanned), "PDF 文本解析完成")
    return chunks, errors


def batches(items: list[Chunk], size: int = 64) -> Iterable[list[Chunk]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def embedding_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text))
    return "".join(
        character if character.isprintable() or character in "\n\t" else " "
        for character in normalized
    )


def embed_batch(embedder: TextEmbedding, batch: list[Chunk]) -> list:
    texts = [
        embedding_text(
            "\n".join(
                value
                for value in (item.title, item.authors, item.doi, item.text)
                if value
            )
        )
        for item in batch
    ]
    try:
        return list(embedder.embed(texts, batch_size=16))
    except TypeError:
        vectors = []
        for item, value in zip(batch, texts, strict=True):
            try:
                vectors.append(list(embedder.embed([value], batch_size=1))[0])
            except TypeError:
                fallback = value.encode("ascii", "ignore").decode("ascii") or item.title
                vectors.append(list(embedder.embed([fallback], batch_size=1))[0])
        return vectors


def _read_chunks(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def _atomic_json(path: Path, data: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(path)


def _atomic_chunks(path: Path, chunks: list[dict]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        for chunk in chunks:
            handle.write(json.dumps(chunk, ensure_ascii=False) + "\n")
    temporary.replace(path)


def _paper_manifest_record(paper: ScannedPaper, chunks: list[Chunk]) -> dict:
    metadata = asdict(chunks[0]) if chunks else {}
    return {
        "sha256": paper.sha256,
        "size": paper.size,
        "mtime_ns": paper.mtime_ns,
        "library_id": paper.library.id,
        "library": paper.library.name,
        "relative_path": paper.relative_path,
        "source_type": paper.library.source_type,
        "external_id": paper.library.external_id,
        "chunk_ids": [chunk.id for chunk in chunks],
        "metadata": {
            key: metadata.get(key, "")
            for key in (
                "filename",
                "title",
                "authors",
                "doi",
                "year",
                "venue",
                "url",
                "zotero_item_key",
                "zotero_attachment_key",
                "zotero_library_id",
                "zotero_select_uri",
            )
        },
    }


def build_index(
    paper_dirs: Path | PaperLibrary | Iterable[Path | PaperLibrary],
    index_dir: Path,
    force: bool = False,
    progress: ProgressCallback | None = None,
) -> dict[str, object]:
    libraries = normalize_libraries(paper_dirs)
    if not libraries:
        raise FileNotFoundError("No paper directories were provided")
    for library in libraries:
        if not library.path.exists():
            raise FileNotFoundError(f"Paper directory not found: {library.path}")

    index_dir.mkdir(parents=True, exist_ok=True)
    qdrant_path = index_dir / "qdrant"
    chunks_path = index_dir / "chunks.jsonl"
    old_manifest = load_index_manifest(index_dir)
    reason = migration_reason(index_dir) if chunks_path.exists() else ""
    full_rebuild = force or bool(reason) or not qdrant_path.exists()
    scanned = scan_libraries(libraries)
    if not scanned:
        raise RuntimeError("No PDF files were found, including subfolders")
    plan = plan_index_update(scanned, {} if full_rebuild else old_manifest)
    if full_rebuild:
        plan["added"] = [paper.source_path for paper in scanned]
        plan["updated"] = []
        plan["deleted"] = list((old_manifest.get("papers") or {}).keys())
        plan["reused"] = []

    old_chunks = [] if full_rebuild else _read_chunks(chunks_path)
    reusable = set(plan["reused"])
    final_chunks: list[dict] = [
        chunk for chunk in old_chunks if chunk.get("source_path") in reusable
    ]
    scanned_by_path = {paper.source_path: paper for paper in scanned}
    manifests = {library.id: load_manifest(library.path) for library in libraries}
    changed_paths = plan["added"] + plan["updated"]
    new_chunks: list[Chunk] = []
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    for index, source_path in enumerate(changed_paths, start=1):
        paper = scanned_by_path[source_path]
        if progress:
            progress(
                "extracting",
                index - 1,
                len(changed_paths),
                f"正在解析 [{paper.library.name}] {paper.relative_path}",
            )
        row = (
            manifests[paper.library.id].get(paper.relative_path)
            or manifests[paper.library.id].get(paper.path.name)
            or {}
        )
        try:
            extracted, paper_warnings = extract_scanned_paper(paper, row)
            if not extracted:
                errors.append(
                    {
                        "filename": paper.path.name,
                        "library": paper.library.name,
                        "source_path": source_path,
                        "error": "没有可索引文本",
                    }
                )
                continue
            new_chunks.extend(extracted)
            warnings.extend(
                {
                    "filename": paper.path.name,
                    "source_path": source_path,
                    "warning": warning,
                }
                for warning in paper_warnings
            )
        except Exception as exc:
            errors.append(
                {
                    "filename": paper.path.name,
                    "library": paper.library.name,
                    "source_path": source_path,
                    "error": str(exc),
                }
            )

    build_qdrant_path = (
        index_dir / "qdrant-v2-building" if full_rebuild else qdrant_path
    )
    if full_rebuild and build_qdrant_path.exists():
        shutil.rmtree(build_qdrant_path)
    client = QdrantClient(path=str(build_qdrant_path))

    if new_chunks:
        embedder = TextEmbedding(
            model_name=settings.embedding_model,
            cache_dir=str(settings.embedding_cache_dir)
            if settings.embedding_cache_dir
            else None,
        )
        chunk_batches = list(batches(new_chunks))
        first_vectors = embed_batch(embedder, chunk_batches[0])
        if not client.collection_exists(COLLECTION):
            client.create_collection(
                collection_name=COLLECTION,
                vectors_config=models.VectorParams(
                    size=len(first_vectors[0]), distance=models.Distance.COSINE
                ),
            )
        old_ids = [
            int(chunk["id"])
            for chunk in old_chunks
            if chunk.get("source_path") in set(plan["updated"] + plan["deleted"])
        ]
        if old_ids:
            client.delete(
                collection_name=COLLECTION,
                points_selector=models.PointIdsList(points=old_ids),
                wait=True,
            )
        for batch_index, batch in enumerate(chunk_batches, start=1):
            vectors = (
                first_vectors if batch_index == 1 else embed_batch(embedder, batch)
            )
            client.upsert(
                collection_name=COLLECTION,
                points=[
                    models.PointStruct(
                        id=item.id, vector=vector.tolist(), payload=asdict(item)
                    )
                    for item, vector in zip(batch, vectors, strict=True)
                ],
                wait=True,
            )
            if progress:
                progress(
                    "embedding",
                    batch_index,
                    len(chunk_batches),
                    f"正在更新向量索引 {batch_index}/{len(chunk_batches)}",
                )
    elif not client.collection_exists(COLLECTION):
        client.close()
        raise RuntimeError("No extractable PDF text was found")

    if not full_rebuild:
        delete_ids = [
            int(chunk["id"])
            for chunk in old_chunks
            if chunk.get("source_path") in set(plan["deleted"])
        ]
        if delete_ids:
            client.delete(
                collection_name=COLLECTION,
                points_selector=models.PointIdsList(points=delete_ids),
                wait=True,
            )
    client.close()
    final_chunks.extend(asdict(chunk) for chunk in new_chunks)

    chunks_by_source: dict[str, list[Chunk]] = {}
    for chunk in new_chunks:
        chunks_by_source.setdefault(chunk.source_path, []).append(chunk)
    old_papers = old_manifest.get("papers", {}) if old_manifest else {}
    paper_records: dict[str, dict] = {}
    for paper in scanned:
        if paper.source_path in reusable:
            record = dict(old_papers[paper.source_path])
            record.update(
                library_id=paper.library.id,
                library=paper.library.name,
                relative_path=paper.relative_path,
            )
            paper_records[paper.source_path] = record
        elif paper.source_path in chunks_by_source:
            paper_records[paper.source_path] = _paper_manifest_record(
                paper, chunks_by_source[paper.source_path]
            )

    manifest = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "parser_version": PARSER_VERSION,
        "embedding_model": settings.embedding_model,
        "embedding_input_version": EMBEDDING_INPUT_VERSION,
        "papers": paper_records,
    }
    summary = {
        "index_schema_version": INDEX_SCHEMA_VERSION,
        "papers": len(paper_records),
        "libraries": len(libraries),
        "library_specs": [
            {
                "id": library.id,
                "name": library.name,
                "path": str(library.path),
                "source_type": library.source_type,
                "external_id": library.external_id,
            }
            for library in libraries
        ],
        "chunks": len(final_chunks),
        "added": len(plan["added"]),
        "updated": len(plan["updated"]),
        "deleted": len(plan["deleted"]),
        "reused": len(plan["reused"]),
        "full_rebuild": full_rebuild,
        "migration_reason": reason if full_rebuild else "",
        "errors": errors,
        "warnings": warnings,
        "embedding_model": settings.embedding_model,
        "paper_dir": str(libraries[0].path),
        "paper_dirs": [str(library.path) for library in libraries],
    }
    if full_rebuild:
        backup_path = index_dir / "qdrant-v1-backup"
        if backup_path.exists():
            shutil.rmtree(backup_path)
        if qdrant_path.exists():
            qdrant_path.replace(backup_path)
        try:
            build_qdrant_path.replace(qdrant_path)
        except Exception:
            if backup_path.exists() and not qdrant_path.exists():
                backup_path.replace(qdrant_path)
            raise
        if backup_path.exists():
            shutil.rmtree(backup_path)
    _atomic_chunks(chunks_path, final_chunks)
    _atomic_json(index_dir / "index_manifest.json", manifest)
    _atomic_json(index_dir / "summary.json", summary)
    if progress:
        progress(
            "ready",
            1,
            1,
            f"索引完成：新增 {summary['added']}、更新 {summary['updated']}、删除 {summary['deleted']}、复用 {summary['reused']}",
        )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build or incrementally update the local literature index"
    )
    parser.add_argument(
        "--paper-dir",
        type=Path,
        action="append",
        help="Paper folder; repeat for multiple folders",
    )
    parser.add_argument("--index-dir", type=Path, default=settings.index_dir)
    parser.add_argument(
        "--force", action="store_true", help="Force a full migration/rebuild"
    )
    args = parser.parse_args()
    result = build_index(
        args.paper_dir or settings.paper_dirs, args.index_dir.resolve(), args.force
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
