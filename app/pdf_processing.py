from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader


DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
GENERIC_TITLES = {"", "untitled", "document", "microsoft word", "pdf"}


@dataclass
class PaperMetadata:
    title: str = ""
    authors: str = ""
    doi: str = ""
    year: str = ""
    venue: str = ""
    url: str = ""


@dataclass
class ExtractedPaper:
    metadata: PaperMetadata
    pages: list[tuple[int, str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def recursive_pdfs(root: Path) -> list[Path]:
    return sorted(
        (
            path
            for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() == ".pdf"
        ),
        key=lambda path: str(path.relative_to(root)).casefold(),
    )


def _clean_metadata(value: object) -> str:
    return " ".join(str(value or "").replace("\x00", " ").split()).strip()


def _year_from_creation_date(value: object) -> str:
    match = YEAR_RE.search(_clean_metadata(value))
    return match.group(0) if match else ""


def _looks_generic_title(value: str, filename_stem: str) -> bool:
    normalized = value.casefold().strip()
    return (
        normalized in GENERIC_TITLES
        or normalized == filename_stem.casefold().replace("_", " ")
        or len(normalized) < 5
    )


def infer_title(first_page_text: str, filename_stem: str) -> str:
    candidates: list[tuple[int, str]] = []
    for index, raw_line in enumerate(first_page_text.splitlines()[:30]):
        line = " ".join(raw_line.split()).strip(" -|_")
        if not 12 <= len(line) <= 240:
            continue
        lowered = line.casefold()
        if any(
            marker in lowered
            for marker in (
                "abstract",
                "arxiv:",
                "proceedings of",
                "doi:",
                "copyright",
                "journal of",
                "class files",
                "member, ieee",
                "senior member",
            )
        ):
            continue
        if len(line.split()) >= 3 and line.count(",") < 2 and "@" not in line:
            candidates.append((index, line))
    if candidates:
        first_index, first = candidates[0]
        continuation = next(
            (
                line
                for index, line in candidates[1:]
                if 0 < index - first_index <= 2 and len(first + " " + line) <= 240
            ),
            "",
        )
        return (first + " " + continuation).strip()
    return filename_stem.replace("_", " ")


def infer_authors(first_page_text: str) -> str:
    lines = [
        " ".join(line.split()).strip() for line in first_page_text.splitlines()[:15]
    ]
    author_lines = [
        line
        for line in lines
        if line.count(",") >= 2
        and "abstract" not in line.casefold()
        and "journal of" not in line.casefold()
        and "@" not in line
    ][:2]
    value = " ".join(author_lines)
    value = re.sub(r"\b(?:Senior\s+)?Member,?\s*IEEE,?", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+,", ",", value)
    return " ".join(value.split()).strip(" ,")


def _ocr_page(pdf_path: Path, page_number: int) -> str:
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not pdftoppm or not tesseract:
        return ""
    with tempfile.TemporaryDirectory(prefix="paper-rag-ocr-") as temp:
        prefix = str(Path(temp) / "page")
        render = subprocess.run(
            [
                pdftoppm,
                "-f",
                str(page_number),
                "-l",
                str(page_number),
                "-r",
                "220",
                "-png",
                "-singlefile",
                str(pdf_path),
                prefix,
            ],
            capture_output=True,
            check=False,
            timeout=90,
        )
        image = Path(prefix + ".png")
        if render.returncode != 0 or not image.exists():
            return ""
        ocr = subprocess.run(
            [tesseract, str(image), "stdout", "-l", "eng+chi_sim"],
            capture_output=True,
            check=False,
            timeout=90,
        )
        return ocr.stdout.decode("utf-8", "replace") if ocr.returncode == 0 else ""


def extract_paper(
    pdf_path: Path, manifest: dict[str, str] | None = None
) -> ExtractedPaper:
    manifest = manifest or {}
    reader = PdfReader(str(pdf_path), strict=False)
    raw_meta = reader.metadata or {}
    pages: list[tuple[int, str, str]] = []
    warnings: list[str] = []
    first_page_text = ""
    for page_number, page in enumerate(reader.pages, start=1):
        method = "layout"
        try:
            text = page.extract_text(extraction_mode="layout") or ""
        except Exception:
            method = "plain"
            text = page.extract_text() or ""
        if len("".join(text.split())) < 30:
            plain_text = page.extract_text() or ""
            if len("".join(plain_text.split())) > len("".join(text.split())):
                text = plain_text
                method = "plain"
        if len("".join(text.split())) < 30:
            ocr_text = _ocr_page(pdf_path, page_number)
            if ocr_text.strip():
                text = ocr_text
                method = "ocr"
            elif not text.strip():
                warnings.append(
                    f"page {page_number}: no extractable text; install Tesseract for OCR"
                )
        if page_number == 1:
            first_page_text = text
        pages.append((page_number, text, method))

    combined_head = "\n".join(text for _, text, _ in pages[:3])
    title = _clean_metadata(manifest.get("Title") or raw_meta.get("/Title"))
    normalized_head = " ".join(first_page_text.casefold().split())
    title_signature = " ".join(title.casefold().split())[:48]
    if _looks_generic_title(title, pdf_path.stem) or (
        title_signature and title_signature not in normalized_head
    ):
        title = infer_title(first_page_text, pdf_path.stem)
    authors = _clean_metadata(
        manifest.get("Authors") or manifest.get("Author") or raw_meta.get("/Author")
    )
    if not authors:
        authors = infer_authors(first_page_text)
    doi_match = DOI_RE.search(
        _clean_metadata(manifest.get("DOI")) + " " + combined_head
    )
    doi = doi_match.group(0).rstrip(".,;)") if doi_match else ""
    year = _clean_metadata(manifest.get("Year"))
    if not YEAR_RE.fullmatch(year):
        year = _year_from_creation_date(raw_meta.get("/CreationDate"))
    if not year:
        match = YEAR_RE.search(pdf_path.name + " " + combined_head[:4000])
        year = match.group(0) if match else ""
    return ExtractedPaper(
        metadata=PaperMetadata(
            title=title,
            authors=authors,
            doi=doi,
            year=year,
            venue=_clean_metadata(manifest.get("Venue")),
            url=_clean_metadata(manifest.get("Url") or manifest.get("URL")),
        ),
        pages=pages,
        warnings=warnings,
    )
