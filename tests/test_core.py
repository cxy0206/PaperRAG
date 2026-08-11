from pathlib import Path
import sqlite3

from app.indexer import (
    INDEX_SCHEMA_VERSION,
    PaperLibrary,
    ScannedPaper,
    normalize_text,
    plan_index_update,
    split_text,
    stable_id,
)
from app.pdf_processing import infer_authors, infer_title, recursive_pdfs
from app.commands import format_paper_list, parse_paper_command, resolve_papers
from app.retrieval import rank_known_points, tokenize
from app.main import (
    LibraryRequest,
    Message,
    SetupRequest,
    format_context,
    last_user_question,
    library_ids_for_model,
    message_text,
    resolve_libraries,
    stable_paper_id,
    verify_local_token,
)
from app.retrieval import SearchResult
from app.zotero import discover_zotero, zotero_attachments


def test_normalize_and_hyphen_join() -> None:
    assert normalize_text("environ-\nment   shift") == "environment shift"


def test_chunks_overlap_without_looping() -> None:
    chunks = split_text("word " * 1000, size=200, overlap=20)
    assert len(chunks) > 2
    assert all(chunks)


def test_stable_id() -> None:
    assert stable_id("paper.pdf", 1, 1) == stable_id("paper.pdf", 1, 1)
    assert stable_id("paper.pdf", 1, 1) != stable_id("paper.pdf", 2, 1)
    assert stable_id(r"D:\library-a\paper.pdf", 1, 1) != stable_id(
        r"D:\library-b\paper.pdf", 1, 1
    )


def test_tokenize_mixed_language() -> None:
    assert tokenize("Graph OOD 与环境") == ["graph", "ood", "与", "环", "境"]


def test_orphan_dense_points_are_ignored() -> None:
    class Point:
        def __init__(self, point_id: int) -> None:
            self.id = point_id

    assert rank_known_points([Point(10), Point(99), Point(20)], {10, 20}) == {
        10: 1,
        20: 3,
    }


def test_chatbox_text_part_messages_are_normalized() -> None:
    message = Message(
        role="user",
        content=[
            {"type": "text", "text": "比较这些论文"},
            {"type": "text", "text": {"value": "的研究方法"}},
        ],
    )
    assert message_text(message) == "比较这些论文\n的研究方法"
    assert last_user_question([message]) == "比较这些论文\n的研究方法"


def test_chatbox_local_token_is_only_a_placeholder() -> None:
    assert verify_local_token(None) is None
    assert verify_local_token("Bearer stale-chatbox-token") is None


def test_named_libraries_are_deduplicated(tmp_path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    request = SetupRequest(
        libraries=[
            LibraryRequest(name="Library A", path=str(first)),
            LibraryRequest(name="Duplicate", path=str(first)),
            LibraryRequest(name="Library B", path=str(second)),
        ],
        api_key="sk-test-value",
    )
    libraries = resolve_libraries(request)
    assert [library.name for library in libraries] == ["Library A", "Library B"]
    assert len({library.id for library in libraries}) == 2


def test_model_id_selects_one_library() -> None:
    assert library_ids_for_model("paper-rag-all") is None
    assert library_ids_for_model("paper-rag-lib-abc123") == {"abc123"}


def test_stable_paper_id_uses_full_path() -> None:
    assert stable_paper_id(r"D:\library-a\paper.pdf") != stable_paper_id(
        r"D:\library-b\paper.pdf"
    )
    assert len(stable_paper_id(r"D:\library-a\paper.pdf")) == 16


def test_sources_open_paper_without_forcing_an_inaccurate_page() -> None:
    source_path = r"D:\library-a\paper.pdf"
    _, sources = format_context(
        [
            SearchResult(
                score=1.0,
                payload={
                    "source_path": source_path,
                    "paper_dir": r"D:\library-a",
                    "filename": "paper.pdf",
                    "title": "A Paper",
                    "library": "Library A",
                    "year": "2025",
                    "venue": "Venue",
                    "page": 7,
                    "text": "Evidence.",
                    "url": "",
                },
            )
        ]
    )
    assert f"/pdf/{stable_paper_id(source_path)})" in sources
    assert "#page=" not in sources
    assert "p. 7" in sources


def test_recursive_pdf_discovery(tmp_path) -> None:
    nested = tmp_path / "topic" / "year"
    nested.mkdir(parents=True)
    (tmp_path / "root.pdf").write_bytes(b"pdf")
    (nested / "nested.PDF").write_bytes(b"pdf")
    (nested / "ignore.txt").write_text("x", encoding="utf-8")
    found = [path.relative_to(tmp_path).as_posix() for path in recursive_pdfs(tmp_path)]
    assert found == ["root.pdf", "topic/year/nested.PDF"]


def test_first_page_title_and_author_inference_avoids_body_text() -> None:
    page = """JOURNAL OF EXAMPLE CLASS FILES, VOL. 1

    A Reliable Paper Title under Distribution Shifts
    with a Meaningful Subtitle

    Alice Zhang, Bob Liu, Carol Li Member, IEEE

    Abstract—This much longer body sentence must not be selected as the title.
    """
    assert infer_title(page, "paper") == (
        "A Reliable Paper Title under Distribution Shifts with a Meaningful Subtitle"
    )
    assert infer_authors(page) == "Alice Zhang, Bob Liu, Carol Li"


def test_incremental_plan_tracks_add_change_delete_and_reuse(tmp_path) -> None:
    library = PaperLibrary("lib", "Library", tmp_path)

    def paper(name: str, digest: str) -> ScannedPaper:
        return ScannedPaper(library, tmp_path / name, name, digest, 10, 1)

    scanned = [
        paper("same.pdf", "a"),
        paper("changed.pdf", "new"),
        paper("new.pdf", "c"),
    ]
    old = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "papers": {
            str(tmp_path / "same.pdf"): {
                "sha256": "a",
                "library_id": "lib",
                "library": "Library",
                "relative_path": "same.pdf",
            },
            str(tmp_path / "changed.pdf"): {
                "sha256": "old",
                "library_id": "lib",
                "library": "Library",
                "relative_path": "changed.pdf",
            },
            str(tmp_path / "deleted.pdf"): {
                "sha256": "d",
                "library_id": "lib",
                "library": "Library",
                "relative_path": "deleted.pdf",
            },
        },
    }
    plan = plan_index_update(scanned, old)
    assert plan["reused"] == [str(tmp_path / "same.pdf")]
    assert plan["updated"] == [str(tmp_path / "changed.pdf")]
    assert plan["added"] == [str(tmp_path / "new.pdf")]
    assert plan["deleted"] == [str(tmp_path / "deleted.pdf")]


def sample_papers() -> list[dict]:
    return [
        {
            "source_path": r"D:\A\alpha.pdf",
            "filename": "alpha.pdf",
            "title": "Invariant Learning for RL",
            "library": "RL",
        },
        {
            "source_path": r"D:\B\beta.pdf",
            "filename": "beta.pdf",
            "title": "Offline Reinforcement Learning",
            "library": "Offline RL",
        },
    ]


def test_parse_single_paper_command() -> None:
    command = parse_paper_command('#论文 "alpha.pdf" 这篇论文的核心假设是什么？')
    assert command is not None
    assert command.kind == "paper"
    assert command.selectors == ("alpha.pdf",)
    assert command.query == "这篇论文的核心假设是什么？"


def test_parse_comparison_command() -> None:
    command = parse_paper_command('#对比 “alpha.pdf” | "beta.pdf"\n比较实验设置')
    assert command is not None
    assert command.kind == "compare"
    assert command.selectors == ("alpha.pdf", "beta.pdf")
    assert command.query == "比较实验设置"


def test_resolve_papers_exact_and_unique_partial() -> None:
    papers = sample_papers()
    exact = resolve_papers(("alpha.pdf",), papers)
    partial = resolve_papers(("Offline Reinforcement",), papers)
    assert exact.error is None and exact.papers[0]["filename"] == "alpha.pdf"
    assert partial.error is None and partial.papers[0]["filename"] == "beta.pdf"


def test_resolve_papers_refuses_ambiguity() -> None:
    papers = sample_papers() + [
        {
            "source_path": r"D:\C\alpha.pdf",
            "filename": "alpha.pdf",
            "title": "Another Alpha",
            "library": "Other",
        }
    ]
    selection = resolve_papers(("alpha.pdf",), papers)
    assert selection.error is not None
    assert "匹配到多篇" in selection.error


def test_list_command_formats_current_scope() -> None:
    command = parse_paper_command("#列出论文")
    assert command is not None and command.kind == "list"
    output = format_paper_list(sample_papers())
    assert "共有 2 篇" in output
    assert "[RL] alpha.pdf" in output


def test_workbench_uses_continuous_pdf_viewer() -> None:
    static_dir = Path(__file__).resolve().parents[1] / "app" / "static"
    script = (static_dir / "workbench.js").read_text(encoding="utf-8")
    html = (static_dir / "workbench.html").read_text(encoding="utf-8")

    assert "new PDFViewer" in script
    assert 'eventBus.on("pagechanging"' in script
    assert 'eventBus.on("pagerendered"' in script
    assert "renderPage(" not in script
    assert "/static/vendor/pdfjs/pdf_viewer.css" in html
    assert (static_dir / "vendor" / "pdfjs" / "pdf_viewer.mjs").is_file()


def make_zotero_database(root: Path) -> None:
    connection = sqlite3.connect(root / "zotero.sqlite")
    connection.executescript(
        """
        CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT, editable INT, filesEditable INT, version INT DEFAULT 0, storageVersion INT DEFAULT 0, lastSync INT DEFAULT 0, archived INT DEFAULT 0, isAdmin INT DEFAULT 0);
        CREATE TABLE groups (groupID INTEGER PRIMARY KEY, libraryID INT, name TEXT, description TEXT, version INT);
        CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INT DEFAULT 0, dateAdded TEXT DEFAULT '', dateModified TEXT DEFAULT '', clientDateModified TEXT DEFAULT '', libraryID INT, key TEXT, version INT DEFAULT 0, synced INT DEFAULT 0);
        CREATE TABLE itemAttachments (itemID INTEGER PRIMARY KEY, parentItemID INT, linkMode INT, contentType TEXT, charsetID INT, path TEXT, syncState INT DEFAULT 0, storageModTime INT, storageHash TEXT, lastProcessedModificationTime INT, lastRead INT);
        CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
        CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT, fieldMode INT);
        CREATE TABLE creatorTypes (creatorTypeID INTEGER PRIMARY KEY, creatorType TEXT);
        CREATE TABLE itemCreators (itemID INT, creatorID INT, creatorTypeID INT, orderIndex INT);
        INSERT INTO libraries VALUES (1,'user',1,1,0,0,0,0,0);
        INSERT INTO libraries VALUES (2,'group',1,1,0,0,0,0,1);
        INSERT INTO groups VALUES (99,2,'Shared Chemistry','',1);
        INSERT INTO fields VALUES (1,'title'),(6,'date'),(38,'publicationTitle'),(59,'DOI');
        INSERT INTO creatorTypes VALUES (8,'author');
        INSERT INTO creators VALUES (1,'Ada','Lovelace',0);
        INSERT INTO items (itemID,libraryID,key) VALUES (10,2,'PARENT1'),(11,2,'ATTACH1'),(12,1,'MISSING1');
        INSERT INTO itemAttachments (itemID,parentItemID,linkMode,contentType,path) VALUES (11,10,0,'application/pdf','storage:paper.pdf'),(12,NULL,0,'application/pdf','storage:missing.pdf');
        INSERT INTO itemDataValues VALUES (1,'A Zotero Paper'),(2,'2025-03'),(3,'Journal'),(4,'10.1/demo');
        INSERT INTO itemData VALUES (10,1,1),(10,6,2),(10,38,3),(10,59,4);
        INSERT INTO itemCreators VALUES (10,1,8,0);
        """
    )
    connection.commit()
    connection.close()
    attachment = root / "storage" / "ATTACH1" / "paper.pdf"
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(b"%PDF-test")


def test_zotero_discovery_and_attachment_metadata(tmp_path: Path) -> None:
    make_zotero_database(tmp_path)
    discovery = discover_zotero(tmp_path)
    assert discovery["available"] is True
    assert discovery["local_pdfs"] == 1
    assert discovery["missing_pdfs"] == 1
    attachments, missing = zotero_attachments(tmp_path, 2)
    assert missing == 0 and len(attachments) == 1
    paper = attachments[0]
    assert paper.title == "A Zotero Paper"
    assert paper.authors == "Ada Lovelace"
    assert paper.doi == "10.1/demo"
    assert paper.select_uri == "zotero://select/groups/99/items/PARENT1"


def test_setup_can_combine_folder_and_zotero_library(tmp_path: Path) -> None:
    folder = tmp_path / "papers"
    folder.mkdir()
    zotero = tmp_path / "zotero"
    zotero.mkdir()
    make_zotero_database(zotero)
    request = SetupRequest(
        libraries=[LibraryRequest(name="Folder", path=str(folder))],
        zotero_data_dir=str(zotero),
        zotero_library_ids=[2],
        api_key="",
    )
    libraries = resolve_libraries(request)
    assert [library.source_type for library in libraries] == ["folder", "zotero"]
    assert libraries[1].name == "Shared Chemistry"
