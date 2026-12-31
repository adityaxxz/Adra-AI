"""How often does code search bring back the right files?

    python -m evals.search_eval                # all 50 questions. The first run makes about 730 Google embeddings, later ones none
    python -m evals.search_eval --meaning-only # without putting exact names first (agent/repository/exact_names.py)
    python -m evals.search_eval --k 5          # with another number of pieces
    python -m evals.search_eval --details      # what each question got, except the held-out ones

No answers are written, so it uses no Groq quota, and it needs no Qdrant. The questions are in evals/datasets/search.yaml. The two
repositories are fixed copies in evals/search_repos/, cut into pieces by the app's own code. The search is the app's too: the same
embeddings, compared by cosine. For collections this small Qdrant compares every piece, as this does.

Two scores: "search" is the search alone; "ask" is what Ask really reads, where a file the question names comes first in full.
Embeddings are kept in evals/reports/search_embeddings.sqlite, so a run stopped by a limit continues where it left off.
"""
import argparse
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import time
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np
import yaml

from agent.prompts import files_as_data
from agent.repository.chunker import chunk_repository
from agent.repository.exact_names import code_names, holds, names_first
from agent.repository.models import DEFAULT_RETRIEVAL_K, SearchResult
from agent.repository.named_files import named_files
from agent.repository.scanner import scan_repository
from evals.evaluators.retrieval import retrieval_metrics

ROOT = Path(__file__).resolve().parent.parent
REPOS = ROOT / "evals" / "search_repos"
CACHE = ROOT / "evals" / "reports" / "search_embeddings.sqlite"
KINDS = {"meaning": "by what the code does", "name": "by an exact name", "several": "needs several files", "text": "a message or setting"}
SECONDS_APART = 0.65      # the free tier allows 100 embeddings a minute


def load_questions() -> list[dict]:
    return yaml.safe_load((ROOT / "evals" / "datasets" / "search.yaml").read_text(encoding="utf-8"))


def repo_files(repo: str) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO((REPOS / f"{repo}.zip").read_bytes())) as z:
        return {name: z.read(name).decode("utf-8") for name in z.namelist()}


def pieces(repo: str) -> list[dict]:
    """[{path, content}] as the app would index them."""
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(REPOS / f"{repo}.zip") as z:
            z.extractall(folder)
        files = sorted(scan_repository(folder), key=lambda f: f.path)
    return [{"path": c.file_path.replace("\\", "/"), "content": c.content} for c in chunk_repository(files)]


class Embeddings:
    """The app's embeddings, each made once and kept."""

    def __init__(self, path=CACHE, embed=None):
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, vector BLOB)")
        self.embed, self.made = embed, 0

    def _new(self, text: str, task: str) -> list[float]:
        if self.embed is None:
            from agent.repository.embeddings import embed_text   # reads the key when imported
            self.embed = embed_text
        time.sleep(SECONDS_APART if self.made else 0)
        self.made += 1
        return self.embed(text, task_type=task)

    def get(self, texts: list[str], task: str) -> np.ndarray:
        rows = []
        for text in texts:
            key = hashlib.sha256(f"{task}\n{text}".encode()).hexdigest()
            found = self.db.execute("SELECT vector FROM vectors WHERE key = ?", (key,)).fetchone()
            if found is None:
                found = (np.asarray(self._new(text, task), dtype=np.float32).tobytes(),)
                self.db.execute("INSERT INTO vectors VALUES (?, ?)", (key, found[0]))
                self.db.commit()
                if self.made % 50 == 0:
                    print(f"  {self.made} embeddings made", flush=True)
            rows.append(np.frombuffer(found[0], dtype=np.float32))
        matrix = np.stack(rows)
        return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def search(question: np.ndarray, vectors: np.ndarray, k: int) -> list[int]:
    """The best k pieces, best first."""
    return [int(i) for i in np.argsort(-(vectors @ question), kind="stable")[:k]]


def find(question: str, vector: np.ndarray, vectors: np.ndarray, parts: list[dict], k: int, meaning_only: bool = False) -> list[dict]:
    """What `retrieve` in agent/repository/retriever.py returns, without Qdrant."""
    ranked = [SearchResult(chunk_id=str(i), file_path=parts[i]["path"], language="", content=parts[i]["content"], score=0)
              for i in search(vector, vectors, len(parts))]
    exact = [] if meaning_only else [r for name in code_names(question) for r in ranked if holds(r.content, name)]
    return [{"path": r.file_path, "content": r.content} for r in names_first(exact, ranked[:k], k)]


def score(question: dict, found: list[dict]) -> dict:
    """`found` is what the AI would read, in order."""
    answer = question["answer"]
    m = retrieval_metrics([f["path"] for f in found], list(answer), k=len(found))
    right = [path for path, lines in answer.items()
             if any(f["path"] == path and any(line in f["content"] for line in lines) for f in found)]
    return {
        "recall": m["recall"], "all_files": m["recall"] == 1.0, "mrr": m["mrr"],
        "right_part": len(right) / len(answer),                     # the function itself, not just some piece of its file
        "tokens": len(files_as_data(found)) // 4,                   # roughly, as Ask sends them
        "missed": sorted(set(answer) - {f["path"] for f in found}),
    }


def as_ask_reads(question: str, files: dict[str, str], found: list[dict]) -> list[dict]:
    """The same steps as `repository_agent` in agent/graph.py."""
    named = named_files(question, files)
    in_full = {f["path"] for f in named if f["whole"]}
    return [{"path": f["path"], "content": f["content"]} for f in named] + [f for f in found if f["path"] not in in_full]


def totals(rows: list[dict]) -> dict:
    return {"questions": len(rows), **{name: round(sum(r[name] for r in rows) / len(rows), 3)
                                       for name in ("recall", "all_files", "right_part", "mrr", "tokens")}}


def run(questions: list[dict], embeddings: Embeddings, k: int, meaning_only: bool = False) -> list[dict]:
    rows = []
    for repo in sorted({q["repo"] for q in questions}):
        parts, files = pieces(repo), repo_files(repo)
        print(f"{repo}: {len(parts)} pieces", flush=True)
        vectors = embeddings.get([p["content"] for p in parts], "RETRIEVAL_DOCUMENT")
        asked = [q for q in questions if q["repo"] == repo]
        for q, vector in zip(asked, embeddings.get([q["question"] for q in asked], "RETRIEVAL_QUERY")):
            found = find(q["question"], vector, vectors, parts, k, meaning_only)
            for how, read in (("search", found), ("ask", as_ask_reads(q["question"], files, found))):
                rows.append({"id": q["id"], "repo": repo, "kind": q["kind"], "held_out": bool(q.get("held_out")), "how": how, **score(q, read)})
    return rows


def summary(rows: list[dict]) -> dict:
    groups = defaultdict(list)
    for r in rows:
        for name in ("all", KINDS[r["kind"]], r["repo"], "held out" if r["held_out"] else "to work with"):
            groups[r["how"], name].append(r)
    return {how: {name: totals(g) for (h, name), g in groups.items() if h == how} for how in ("search", "ask")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--k", type=int, default=DEFAULT_RETRIEVAL_K, help="how many pieces search returns (default: the app's)")
    parser.add_argument("--meaning-only", action="store_true", help="don't put pieces with an exact name first")
    parser.add_argument("--details", action="store_true", help="show each question that isn't held out")
    parser.add_argument("--out", help="save the numbers as JSON")
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    from evals.keys import use_test_keys
    use_test_keys()
    CACHE.parent.mkdir(exist_ok=True)

    embeddings = Embeddings()
    rows = run(load_questions(), embeddings, args.k, args.meaning_only)
    result = summary(rows)
    for how, groups in result.items():
        print(f"\n{how}, {args.k} pieces{'':14}questions  right files  all files  right part  MRR   ~tokens")
        for name, t in groups.items():
            print(f"  {name:28}{t['questions']:9}  {t['recall']:11.0%}  {t['all_files']:9.0%}  {t['right_part']:10.0%}  {t['mrr']:.2f}  {t['tokens']:7.0f}")
    if args.details:
        texts = {q["id"]: q["question"] for q in load_questions()}
        for r in rows:
            if r["how"] == "search" and not r["held_out"] and (r["recall"] < 1 or r["right_part"] < 1):
                print(f"\n{r['id']} {texts[r['id']]}\n  files {r['recall']:.0%}, right part {r['right_part']:.0%}, missed {r['missed']}")
    if args.out:
        shown = [r for r in rows if not r["held_out"]]
        Path(args.out).write_text(json.dumps({"k": args.k, "meaning_only": args.meaning_only, "summary": result, "questions": shown}, indent=1), encoding="utf-8")
    print(f"\n{embeddings.made} embeddings made this time")
    return 0


if __name__ == "__main__":
    sys.exit(main())
