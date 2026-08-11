from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.retrieval import HybridRetriever


def score_cases(retriever: HybridRetriever, dataset: dict) -> dict:
    rows = []
    reciprocal_ranks = []
    for case in dataset["cases"]:
        results = retriever.search(case["query"], top_k=int(dataset.get("top_k", 8)))
        filenames = [str(result.payload.get("filename", "")) for result in results]
        expected = set(case["expected_filenames"])
        rank = next(
            (index for index, name in enumerate(filenames, 1) if name in expected), None
        )
        reciprocal_ranks.append(1 / rank if rank else 0)
        rows.append(
            {
                "id": case["id"],
                "hit": rank is not None,
                "rank": rank,
                "returned": filenames,
            }
        )
    hit_rate = sum(row["hit"] for row in rows) / max(1, len(rows))
    return {
        "hit_rate": hit_rate,
        "mrr": sum(reciprocal_ranks) / max(1, len(rows)),
        "cases": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the PaperRAG golden retrieval evaluation"
    )
    parser.add_argument(
        "--dataset", type=Path, default=Path("evals/golden_retrieval.json")
    )
    parser.add_argument("--index-dir", type=Path)
    parser.add_argument("--report", type=Path, default=Path("evals/latest-report.json"))
    args = parser.parse_args()
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    retriever = HybridRetriever(args.index_dir)
    try:
        report = score_cases(retriever, dataset)
    finally:
        retriever.close()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["hit_rate"] < float(dataset.get("minimum_hit_rate", 0.8)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
