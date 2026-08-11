from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ZoteroLibraryInfo:
    library_id: int
    name: str
    kind: str
    group_id: int | None
    local_pdfs: int
    missing_pdfs: int


@dataclass(frozen=True)
class ZoteroAttachment:
    path: Path
    library_id: int
    library_name: str
    attachment_key: str
    item_key: str
    title: str
    authors: str
    doi: str
    year: str
    venue: str
    url: str
    select_uri: str


def default_zotero_data_dir() -> Path | None:
    candidates = [
        Path.home() / "Zotero",
        Path(os.getenv("APPDATA", "")) / "Zotero",
    ]
    return next((path.resolve() for path in candidates if (path / "zotero.sqlite").is_file()), None)


def _connect(data_dir: Path) -> sqlite3.Connection:
    database = (data_dir / "zotero.sqlite").resolve()
    if not database.is_file():
        raise FileNotFoundError(f"没有找到 Zotero 数据库：{database}")
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _attachment_path(data_dir: Path, key: str, value: str) -> Path:
    if value.startswith("storage:"):
        return (data_dir / "storage" / key / value.removeprefix("storage:")).resolve()
    path = Path(value)
    return path.expanduser().resolve() if path.is_absolute() else (data_dir / path).resolve()


def _library_records(connection: sqlite3.Connection) -> dict[int, tuple[str, str, int | None]]:
    groups = {
        int(row["libraryID"]): (str(row["name"]), int(row["groupID"]))
        for row in connection.execute("SELECT libraryID, groupID, name FROM groups")
    }
    records: dict[int, tuple[str, str, int | None]] = {}
    for row in connection.execute("SELECT libraryID, type FROM libraries WHERE archived=0"):
        library_id = int(row["libraryID"])
        if str(row["type"]) == "group" and library_id in groups:
            name, group_id = groups[library_id]
            records[library_id] = (name, "group", group_id)
        else:
            records[library_id] = ("Zotero 个人库", "user", None)
    return records


def discover_zotero(data_dir: Path | None = None) -> dict[str, object]:
    root = (data_dir or default_zotero_data_dir())
    if root is None:
        return {"available": False, "data_dir": "", "libraries": []}
    root = root.resolve()
    with _connect(root) as connection:
        records = _library_records(connection)
        counts = {library_id: [0, 0] for library_id in records}
        rows = connection.execute(
            """
            SELECT i.libraryID, i.key, a.path
            FROM itemAttachments a JOIN items i ON i.itemID=a.itemID
            WHERE a.contentType='application/pdf' AND a.path IS NOT NULL
            """
        )
        for row in rows:
            library_id = int(row["libraryID"])
            if library_id not in counts:
                continue
            path = _attachment_path(root, str(row["key"]), str(row["path"]))
            counts[library_id][0 if path.is_file() else 1] += 1
        libraries = [
            ZoteroLibraryInfo(
                library_id=library_id,
                name=name,
                kind=kind,
                group_id=group_id,
                local_pdfs=counts[library_id][0],
                missing_pdfs=counts[library_id][1],
            )
            for library_id, (name, kind, group_id) in records.items()
        ]
    return {
        "available": True,
        "data_dir": str(root),
        "libraries": [item.__dict__ for item in libraries],
        "local_pdfs": sum(item.local_pdfs for item in libraries),
        "missing_pdfs": sum(item.missing_pdfs for item in libraries),
    }


def _item_metadata(connection: sqlite3.Connection, item_id: int) -> dict[str, str]:
    values = {
        str(row["fieldName"]): str(row["value"])
        for row in connection.execute(
            """
            SELECT f.fieldName, v.value
            FROM itemData d
            JOIN fields f ON f.fieldID=d.fieldID
            JOIN itemDataValues v ON v.valueID=d.valueID
            WHERE d.itemID=?
            """,
            (item_id,),
        )
    }
    authors = []
    for row in connection.execute(
        """
        SELECT c.firstName, c.lastName
        FROM itemCreators ic
        JOIN creators c ON c.creatorID=ic.creatorID
        JOIN creatorTypes ct ON ct.creatorTypeID=ic.creatorTypeID
        WHERE ic.itemID=? AND ct.creatorType='author'
        ORDER BY ic.orderIndex
        """,
        (item_id,),
    ):
        name = " ".join(part for part in (row["firstName"], row["lastName"]) if part)
        if name:
            authors.append(name)
    date = values.get("date", "")
    year_match = re.search(r"\b(?:19|20)\d{2}\b", date)
    return {
        "title": values.get("title", ""),
        "authors": "; ".join(authors),
        "doi": values.get("DOI", ""),
        "year": year_match.group(0) if year_match else "",
        "venue": values.get("publicationTitle", "") or values.get("conferenceName", ""),
        "url": values.get("url", ""),
    }


def zotero_attachments(data_dir: Path, library_id: int) -> tuple[list[ZoteroAttachment], int]:
    root = data_dir.resolve()
    attachments: list[ZoteroAttachment] = []
    missing = 0
    with _connect(root) as connection:
        records = _library_records(connection)
        if library_id not in records:
            raise ValueError(f"Zotero 库不存在：{library_id}")
        library_name, kind, group_id = records[library_id]
        rows = connection.execute(
            """
            SELECT a.itemID, a.parentItemID, a.path, i.key AS attachmentKey,
                   COALESCE(parent.key, i.key) AS itemKey
            FROM itemAttachments a
            JOIN items i ON i.itemID=a.itemID
            LEFT JOIN items parent ON parent.itemID=a.parentItemID
            WHERE i.libraryID=? AND a.contentType='application/pdf' AND a.path IS NOT NULL
            ORDER BY i.key
            """,
            (library_id,),
        ).fetchall()
        for row in rows:
            path = _attachment_path(root, str(row["attachmentKey"]), str(row["path"]))
            if not path.is_file():
                missing += 1
                continue
            metadata_id = int(row["parentItemID"] or row["itemID"])
            metadata = _item_metadata(connection, metadata_id)
            item_key = str(row["itemKey"])
            select_uri = (
                f"zotero://select/groups/{group_id}/items/{item_key}"
                if kind == "group" and group_id is not None
                else f"zotero://select/library/items/{item_key}"
            )
            attachments.append(
                ZoteroAttachment(
                    path=path,
                    library_id=library_id,
                    library_name=library_name,
                    attachment_key=str(row["attachmentKey"]),
                    item_key=item_key,
                    select_uri=select_uri,
                    **metadata,
                )
            )
    return attachments, missing
