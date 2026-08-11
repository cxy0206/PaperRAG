from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from fastembed import TextEmbedding
from qdrant_client import QdrantClient, models
from rank_bm25 import BM25Okapi

from app.config import settings
from app.indexer import COLLECTION


TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]*|[\u4e00-\u9fff]")
logger = logging.getLogger(__name__)


def tokenize(text: str) -> list[str]:
    return [token.lower() for token in TOKEN_RE.findall(text)]


@dataclass
class SearchResult:
    score: float
    payload: dict


def rank_known_points(points: list, known_ids: set[int]) -> dict[int, int]:
    ranked: dict[int, int] = {}
    orphan_ids: list[int] = []
    for rank, point in enumerate(points, start=1):
        point_id = int(point.id)
        if point_id in known_ids:
            ranked[point_id] = rank
        else:
            orphan_ids.append(point_id)
    if orphan_ids:
        logger.warning(
            "Ignored %s orphan vector point(s) missing from chunks.jsonl: %s",
            len(orphan_ids),
            orphan_ids[:8],
        )
    return ranked


class HybridRetriever:
    def __init__(self, index_dir: Path | None = None) -> None:
        self.index_dir = (index_dir or settings.index_dir).resolve()
        chunks_path = self.index_dir / "chunks.jsonl"
        if not chunks_path.exists():
            raise FileNotFoundError("Index missing. Run: python -m app.indexer --force")
        self.chunks = [
            json.loads(line)
            for line in chunks_path.read_text(encoding="utf-8").splitlines()
            if line
        ]
        self.by_id = {int(chunk["id"]): chunk for chunk in self.chunks}
        self.bm25 = BM25Okapi(
            [
                tokenize(
                    " ".join(
                        str(chunk.get(key) or "")
                        for key in ("title", "authors", "doi", "filename", "text")
                    )
                )
                for chunk in self.chunks
            ]
        )
        self.embedder = TextEmbedding(
            model_name=settings.embedding_model,
            cache_dir=str(settings.embedding_cache_dir)
            if settings.embedding_cache_dir
            else None,
        )
        self.client = QdrantClient(path=str(self.index_dir / "qdrant"))

    def search(
        self,
        query: str,
        top_k: int | None = None,
        library_ids: set[str] | None = None,
        source_paths: set[str] | None = None,
    ) -> list[SearchResult]:
        top_k = top_k or settings.top_k
        candidate_k = max(24, top_k * 3)
        query_vector = list(self.embedder.query_embed(query))[0]
        must_conditions = []
        if library_ids:
            must_conditions.append(
                models.FieldCondition(
                    key="library_id",
                    match=models.MatchAny(any=sorted(library_ids)),
                )
            )
        if source_paths:
            must_conditions.append(
                models.FieldCondition(
                    key="source_path",
                    match=models.MatchAny(any=sorted(source_paths)),
                )
            )
        dense = self.client.query_points(
            collection_name=COLLECTION,
            query=query_vector.tolist(),
            limit=candidate_k,
            with_payload=True,
            query_filter=models.Filter(must=must_conditions)
            if must_conditions
            else None,
        ).points

        dense_rank = rank_known_points(dense, set(self.by_id))
        bm25_scores = self.bm25.get_scores(tokenize(query))
        eligible_indices = [
            index
            for index, chunk in enumerate(self.chunks)
            if (not library_ids or chunk.get("library_id") in library_ids)
            and (not source_paths or chunk.get("source_path") in source_paths)
        ]
        lexical_indices = sorted(
            eligible_indices, key=lambda index: bm25_scores[index], reverse=True
        )[:candidate_k]
        lexical_rank = {
            int(self.chunks[index]["id"]): rank
            for rank, index in enumerate(lexical_indices, start=1)
            if bm25_scores[index] > 0
        }

        fused: dict[int, float] = {}
        for item_id, rank in dense_rank.items():
            fused[item_id] = fused.get(item_id, 0.0) + 0.65 / (60 + rank)
        for item_id, rank in lexical_rank.items():
            fused[item_id] = fused.get(item_id, 0.0) + 0.35 / (60 + rank)
        ordered: list[tuple[int, float]] = []
        per_paper: dict[str, int] = {}
        for item_id, score in sorted(
            fused.items(), key=lambda item: item[1], reverse=True
        ):
            chunk = self.by_id[item_id]
            source = str(chunk.get("source_path") or chunk.get("filename"))
            if per_paper.get(source, 0) >= 2:
                continue
            per_paper[source] = per_paper.get(source, 0) + 1
            ordered.append((item_id, score))
            if len(ordered) >= top_k:
                break
        return [
            SearchResult(score=score, payload=self.by_id[item_id])
            for item_id, score in ordered
        ]

    def list_papers(self, library_ids: set[str] | None = None) -> list[dict]:
        papers: dict[str, dict] = {}
        for chunk in self.chunks:
            if library_ids and chunk.get("library_id") not in library_ids:
                continue
            source_path = chunk.get("source_path") or chunk["filename"]
            if source_path not in papers:
                papers[source_path] = {
                    key: chunk.get(key)
                    for key in (
                        "source_path",
                        "filename",
                        "title",
                        "authors",
                        "doi",
                        "library",
                        "library_id",
                        "paper_dir",
                        "year",
                        "venue",
                        "url",
                        "relative_path",
                        "zotero_item_key",
                        "zotero_attachment_key",
                        "zotero_library_id",
                        "zotero_select_uri",
                    )
                }
        return sorted(
            papers.values(),
            key=lambda paper: (
                str(paper.get("library") or "").casefold(),
                str(paper.get("title") or paper.get("filename") or "").casefold(),
            ),
        )

    def close(self) -> None:
        self.client.close()
