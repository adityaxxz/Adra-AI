"""How often does the repair step really fix a broken project?

    python -m evals.repair_eval                 # all 20 (about 30,000 Groq tokens)
    python -m evals.repair_eval --only 3 --only 7

Takes working projects from the golden dataset, breaks each in one way, and lets the agents' own verify -> repair -> verify
steps work on it. A project counts as repaired only if the dataset case's checks pass again, including the ones that RUN the
code (`ran` in the output): "agent/checks.py finds nothing any more" alone would be the agents marking their own homework.
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from evals import dataset as D
from evals.evaluators import evaluate as E

ROOT = Path(__file__).resolve().parent.parent

BLOG, WORDS, BANK, CSV = "gen-03-blog-api", "gen-04-wordfreq", "gen-05-bank-account", "gen-07-csv-to-json"
TODO, TEXT, COUNTER = "edit-01-todo-delete", "edit-04-truncate-bug", "edit-07-counter-reset"

# (what went wrong, dataset case, file, text in the working file, what it becomes)
FAULTS = [
    ("missing colon", BLOG, "main.py", "def get_db():", "def get_db()"),
    ("bracket never closed", BLOG, "main.py", "body=data.body)", "body=data.body"),
    ("package not listed", BLOG, "requirements.txt", "sqlalchemy\n", ""),
    ("JavaScript's false in Python", BLOG, "main.py", "String(200), nullable=False", "String(200), nullable=false"),
    ("function left as a TODO", BLOG, "main.py", "    db.delete(_get_or_404(db, post_id))\n    db.commit()\n", "    # TODO: delete the post\n    pass\n"),
    ("string never closed", WORDS, "wordfreq.py", '{count}")', "{count})"),
    ("imports a class by the wrong name", BANK, "test_bank.py", "from bank import BankAccount", "from bank import Account"),
    ("class named differently than its users expect", BANK, "bank.py", "class BankAccount:", "class Account:"),
    ("method left as a TODO", BANK, "bank.py", '            raise ValueError("insufficient funds")\n        self._balance -= amount\n',
     '            raise ValueError("insufficient funds")\n        # TODO: take the amount off the balance\n'),
    ("list never closed", CSV, "csv2json.py", "csv.DictReader(f)]", "csv.DictReader(f)"),
    ("imports a model by the wrong name", TODO, "main.py", "from models import Todo, TodoCreate", "from models import Todo, TodoIn"),
    ("imports a module that does not exist", TODO, "main.py", "import storage\n", "import storages as storage\n"),
    ("model missing its colon", TODO, "models.py", "class TodoCreate(BaseModel):", "class TodoCreate(BaseModel)"),
    ("model named differently than its users expect", TODO, "models.py", "class Todo(BaseModel):", "class TodoItem(BaseModel):"),
    ("imports a function by the wrong name", TEXT, "cli.py", "from strings import slugify\n", "from strings import make_slug\n"),
    ("quote missing", TEXT, "strings.py", '.strip("-")', '.strip("-)'),
    ("page loads a script that does not exist", COUNTER, "index.html", 'src="app.js"', 'src="script.js"'),
    ("page loads a stylesheet that does not exist", COUNTER, "index.html", 'href="style.css"', 'href="styles.css"'),
    ("button id differs from the script", COUNTER, "index.html", 'id="reset"', 'id="reset-btn"'),
    ("callback never closed", COUNTER, "app.js", "  count = 0;\n  save();\n  render();\n});", "  count = 0;\n  save();\n  render();\n"),
]


def working_project(case: dict) -> dict:
    return {**(D.fixture_files(case["fixture"]) if case.get("fixture") else {}), **case["solution"]}


def broken_project(fault: tuple, cases: dict) -> dict:
    _, case_id, path, old, new = fault
    files = working_project(cases[case_id])
    assert files[path].count(old) == 1, f"{path} of {case_id} must hold this once: {old!r}"
    return {**files, path: files[path].replace(old, new)}


def failures(case: dict, files: dict) -> tuple[list[str], bool]:
    """(the case's checks this project fails, whether some of them ran the code)"""
    before = D.fixture_files(case["fixture"]) if case.get("fixture") else None
    # "unmodified" is about how an edit was made, not about whether the project works
    case = {**case, "expect": {k: v for k, v in case["expect"].items() if k != "unmodified"}}
    outcomes = E.evaluate_project({**case, "expect": {**case["expect"], "declared_dependencies": True}}, files, before, run_exec=True)
    failing = [f"{o.name}: {o.detail[:150]}" for o in outcomes if o.required and o.passed is False]
    # Deleting the link to a missing file also makes the checks pass, but the page has lost its script or its styling
    failing += [f"index.html no longer loads {name}" for name in ("app.js", "style.css") if name in files and name not in files.get("index.html", name)]
    return failing, any(o.kind == "exec" and o.passed is not None for o in outcomes)


def repair(files: dict) -> dict:
    """Run the pipeline's last steps on these files, as if a build had just written them."""
    from langgraph.graph import START, StateGraph

    from agent import graph as G
    from agent.observability import get_current_run, start_run
    from agent.state import Architect, CoderState, TaskPlan
    from agent.tools import set_project_root

    steps = StateGraph(dict)
    steps.add_node("integrator", lambda state: state)       # the files are given, so there is nothing to integrate
    steps.add_edge(START, "integrator")
    G._add_verify_and_repair(steps)
    plan = TaskPlan(steps=[Architect(filepath=p, task_description="") for p in files])
    with tempfile.TemporaryDirectory() as folder:
        for path, text in files.items():
            (Path(folder) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(folder) / path).write_text(text, encoding="utf-8", newline="\n")
        set_project_root(folder)
        start_run(session_id="repair-eval")
        try:
            state = steps.compile().invoke({"coder_state": CoderState(task_plan=plan, current_step_idx=len(files))})
            used = get_current_run().snapshot()
        finally:
            set_project_root(None)
        return {"files": D.read_tree(Path(folder)), "found": [str(p) for p in state["problems"]], "left": state["problems_left"],
                "tokens": used["input_tokens"] + used["output_tokens"], "calls": used["llm_calls"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", type=int, action="append", help="number of a fault, from 1 (repeatable)")
    ap.add_argument("--min-interval", default="20", help="seconds between AI calls (Groq allows 8,000 tokens a minute)")
    ap.add_argument("--out", default=str(ROOT / "evals" / "reports" / "repair.json"))
    args = ap.parse_args(argv)

    os.environ["LLM_MIN_INTERVAL_SEC"] = args.min_interval
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    from evals.keys import use_test_keys
    use_test_keys()

    cases, rows = {c["id"]: c for c in D.load_cases()}, []
    for number, fault in enumerate(FAULTS, 1):
        if args.only and number not in args.only:
            continue
        result = repair(broken_project(fault, cases))
        failing, ran = failures(cases[fault[1]], result["files"])
        # No AI call means the repair never got its chance (the provider was down): not a result
        status = "no answer" if not result["calls"] else "failed" if failing else "repaired"
        rows.append({"fault": fault[0], "case": fault[1], "file": fault[2], "status": status, "ran": ran, "still_failing": failing, **result})
        Path(args.out).write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[{number}] {status:<9} {'ran' if ran else '   '} {result['tokens']:>5} tokens  {fault[0]} ({fault[1]})  {'; '.join(failing)[:200]}", flush=True)
    count = {s: sum(r["status"] == s for r in rows) for s in ("repaired", "failed", "no answer")}
    ran = [r for r in rows if r["ran"]]
    print(f"\nrepaired {count['repaired']} of {count['repaired'] + count['failed']}, no answer {count['no answer']}; "
          f"of those checked by running the code: {sum(r['status'] == 'repaired' for r in ran)} of {len(ran)}; {sum(r['tokens'] for r in rows)} tokens")
    return 0


if __name__ == "__main__":
    sys.exit(main())
