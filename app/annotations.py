from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.storage import config_dir


class AnnotationStore:
    """Small, local-only sidecar store. Original PDFs are never modified."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config_dir() / "annotations.json"
        self._lock = threading.Lock()

    def _read(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _write(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(self.path)

    def list(self, paper_id: str | None = None) -> list[dict]:
        records = self._read()
        return [
            record
            for record in records
            if not paper_id or record.get("paper_id") == paper_id
        ]

    def create(self, data: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        record = {"id": uuid.uuid4().hex, "created_at": now, "updated_at": now, **data}
        with self._lock:
            records = self._read()
            records.append(record)
            self._write(records)
        return record

    def update(self, annotation_id: str, data: dict) -> dict | None:
        with self._lock:
            records = self._read()
            for record in records:
                if record.get("id") == annotation_id:
                    record.update(data)
                    record["updated_at"] = datetime.now(timezone.utc).isoformat()
                    self._write(records)
                    return record
        return None

    def delete(self, annotation_id: str) -> bool:
        with self._lock:
            records = self._read()
            filtered = [
                record for record in records if record.get("id") != annotation_id
            ]
            if len(filtered) == len(records):
                return False
            self._write(filtered)
            return True

    def export_markdown(self) -> str:
        lines = ["# PaperRAG annotations", ""]
        for record in self._read():
            lines.extend(
                [
                    f"## {record.get('paper_title') or record.get('paper_id')}",
                    "",
                    f"- Page: {record.get('page', 1)}",
                    f"- Created: {record.get('created_at', '')}",
                    "",
                    f"> {record.get('selected_text', '')}",
                    "",
                    str(record.get("note", "")),
                    "",
                ]
            )
        return "\n".join(lines)


store = AnnotationStore()
