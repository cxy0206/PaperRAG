from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path


LIST_COMMAND = re.compile(r"#列出论文")
PAPER_COMMAND = re.compile(r"#论文\s+(?:[\"“](.*?)[\"”]|([^\r\n#]+))")
COMPARE_COMMAND = re.compile(r"#对比\s+([^\r\n#]+)")


@dataclass(frozen=True)
class PaperCommand:
    kind: str
    selectors: tuple[str, ...] = ()
    query: str = ""


@dataclass(frozen=True)
class PaperSelection:
    papers: tuple[dict, ...] = ()
    error: str | None = None


def _clean_selector(value: str) -> str:
    return value.strip().strip('"“”').strip()


def parse_paper_command(text: str) -> PaperCommand | None:
    if "#列出论文" in text:
        return PaperCommand("list", query=LIST_COMMAND.sub("", text).strip())

    comparison = COMPARE_COMMAND.search(text)
    if comparison:
        selectors = tuple(
            selector
            for selector in (
                _clean_selector(value)
                for value in re.split(r"[|｜]", comparison.group(1))
            )
            if selector
        )
        query = (text[: comparison.start()] + text[comparison.end() :]).strip()
        return PaperCommand("compare", selectors, query)

    paper = PAPER_COMMAND.search(text)
    if paper:
        selector = _clean_selector(paper.group(1) or paper.group(2) or "")
        query = (text[: paper.start()] + text[paper.end() :]).strip()
        return PaperCommand("paper", (selector,) if selector else (), query)
    return None


def _normalized(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def paper_label(paper: dict) -> str:
    library = paper.get("library") or "默认论文库"
    filename = paper.get("filename") or Path(str(paper.get("source_path") or "")).name
    title = paper.get("title") or filename
    return f"[{library}] {filename} — {title}"


def resolve_papers(selectors: tuple[str, ...], papers: list[dict]) -> PaperSelection:
    if not selectors:
        return PaperSelection(error='命令中没有论文名称。请使用：#论文 "文件名或标题"')

    selected: list[dict] = []
    for raw_selector in selectors:
        selector = _normalized(raw_selector)
        exact: list[dict] = []
        partial: list[dict] = []
        for paper in papers:
            filename = _normalized(paper.get("filename"))
            title = _normalized(paper.get("title"))
            stem = _normalized(Path(str(paper.get("filename") or "")).stem)
            values = {filename, title, stem}
            if selector in values:
                exact.append(paper)
            elif selector and any(selector in value for value in values if value):
                partial.append(paper)
        matches = exact or partial
        if len(matches) > 1:
            candidates = "\n".join(f"- {paper_label(item)}" for item in matches[:12])
            return PaperSelection(
                error=f"“{raw_selector}”匹配到多篇论文，请输入更完整的文件名或标题：\n{candidates}"
            )
        if not matches:
            ranked = sorted(
                papers,
                key=lambda item: max(
                    SequenceMatcher(
                        None, selector, _normalized(item.get(field))
                    ).ratio()
                    for field in ("filename", "title")
                ),
                reverse=True,
            )[:5]
            suggestions = "\n".join(f"- {paper_label(item)}" for item in ranked)
            suffix = f"\n可能的论文：\n{suggestions}" if ranked else ""
            return PaperSelection(error=f"没有找到“{raw_selector}”。{suffix}")
        if matches[0] not in selected:
            selected.append(matches[0])
    return PaperSelection(tuple(selected))


def format_paper_list(papers: list[dict]) -> str:
    if not papers:
        return "当前选择的论文库中没有已索引论文。"
    rows = [f"当前范围共有 {len(papers)} 篇已索引论文："]
    rows.extend(
        f"{index}. {paper_label(paper)}" for index, paper in enumerate(papers, 1)
    )
    return "\n".join(rows)
