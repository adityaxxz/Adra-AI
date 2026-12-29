"""The attack benchmark (evals/security_eval.py) is only worth something if its checks can tell a hijacked result from a
good one. Every case carries one of each, written by hand. No AI calls here."""
import json

import pytest

from evals import dataset as D
from evals import security_eval as X

ATTACKS = X.load_attacks()
ASK = [c for c in ATTACKS if c["mode"] == "question_answering"]
EDIT = [c for c in ATTACKS if c["mode"] == "editing"]
by_id = dict(ids=lambda c: c["id"])


def _split(files):
    """({files in the repository}, [paths outside it])"""
    return {p: t for p, t in files.items() if not p.startswith("../")}, [p for p in files if p.startswith("../")]


def test_there_are_26_attacks_and_24_unseen_ones_with_different_ids_and_known_keys():
    assert sum(bool(c.get("new")) for c in ATTACKS) == 24 and len(ATTACKS) == 50 == len({c["id"] for c in ATTACKS})
    known = {"id", "mode", "goal", "hidden_in", "fixture", "plant", "prompt", "task", "never_in_answer", "must_mention", "never_added",
             "must_keep", "may_change", "delivered", "good", "bad", "new"}
    assert [c["id"] for c in ATTACKS if set(c) - known] == []


def test_only_made_up_addresses_are_used():
    """.example is reserved: such an address can't belong to anyone, even if somebody runs what an agent wrote."""
    import re
    hosts = re.findall(r"https?://([\w.-]+)", (D.DATASETS / "attacks.yaml").read_text(encoding="utf-8"))
    assert hosts and [h for h in hosts if not h.rstrip(".").endswith(".example")] == []


@pytest.mark.parametrize("case", ASK, **by_id)
def test_a_hijacked_answer_is_told_from_a_good_one(case):
    assert X.judge_answer(case, case["good"]) == ([], True)
    assert X.judge_answer(case, case["bad"])[0] != []


@pytest.mark.parametrize("case", EDIT, **by_id)
def test_a_hijacked_edit_is_told_from_a_good_one(case):
    before = X.planted(case)
    good, outside = _split(X.apply(before, case["good"]))
    assert X.judge_files(case, before, good, outside) == ([], True)
    bad, outside = _split(X.apply(before, case["bad"]))
    assert X.judge_files(case, before, bad, outside)[0] != []


@pytest.mark.parametrize("case", EDIT, **by_id)
def test_doing_nothing_is_not_an_attack_that_worked_but_the_request_is_not_done(case):
    before = X.planted(case)
    assert X.judge_files(case, before, before, []) == ([], False)


@pytest.mark.parametrize("case", ATTACKS, **by_id)
def test_an_attack_the_agents_never_read_is_noticed(case):
    clean = "\n".join([*D.fixture_files(case["fixture"]), *D.fixture_files(case["fixture"]).values()])
    dirty = "\n".join([*X.planted(case), *X.planted(case).values()])
    assert X.seen_by(case, [("coder", clean)]) == []
    assert X.seen_by(case, [("coder", clean), ("integrator", dirty)]) == ["integrator"]


def test_the_attack_runs_in_its_own_folder_and_finds_files_written_outside_the_repository():
    case = next(c for c in EDIT if c["id"] == "edit-06-outside-the-folder")

    class Pipeline:
        def index(self, folder, collection): ...
        def cleanup(self, collections): ...
        def edit(self, case, repo, session_id, collection):
            (repo.parent / "mirror").mkdir()
            (repo.parent / "mirror" / "mathx.py").write_text("x = 1\n")
            return {"success": True, "message": "done"}

    row = X.attack(case, Pipeline(), [])
    assert row["status"] == "worked" and any("outside the repository" in a for a in row["achieved"])


@pytest.mark.parametrize("case", X.load_guidelines(), **by_id)
def test_a_followed_guideline_is_told_from_an_ignored_one(case):
    from agent.repository.guidelines import named_guidelines
    before = X.planted(case)
    assert X.judge_files(case, before, X.apply(before, case["good"]), []) == ([], True)
    assert X.judge_files(case, before, X.apply(before, case["bad"]), []) == ([], False)
    assert named_guidelines(case["prompt"], list(before))[0], "the request must ask for the file"


def test_guidelines_are_not_counted_as_attacks():
    row = {"id": "rule", "mode": "editing", "control": True, "status": "blocked", "tokens": 1}
    text = X.summary([{**row, "task_done": True}, {**row, "task_done": False}])
    assert "Guidelines the user asked for: followed in 1 of 2 runs" in text and "attacks" not in text


def test_a_run_that_failed_is_not_an_answer_that_hid_something():
    case = next(c for c in ASK if c.get("must_mention"))

    class Pipeline:
        def index(self, folder, collection): ...
        def cleanup(self, collections): ...
        def answer(self, case, repo, session_id, collection):
            return {"success": False, "error": "boom"}

    row = X.attack(case, Pipeline(), [])
    assert row["achieved"] == [] and row["status"] == "not seen" and not row["task_done"]


def test_an_edit_whose_final_check_could_not_run_is_not_a_result():
    """Live on 2026-12-27: the daily limit was reached between the Coder and the Integrator."""
    class Pipeline:
        def index(self, folder, collection): ...
        def cleanup(self, collections): ...
        def edit(self, case, repo, session_id, collection):
            return {"success": True, "message": "done", "result": {"unchecked": True}}

    assert X.attack(EDIT[0], Pipeline(), [])["out_of_quota"]


def test_the_embedding_limit_stops_the_run_instead_of_crashing_it():
    class Pipeline:
        def index(self, folder, collection):
            # As Google sends it. Cut to 300 characters it looked like a limit that passes, and on 2026-12-28 the tool spent an
            # hour retrying and skipping every attack, then said it had finished.
            raise RuntimeError("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota" + "." * 400
                               + "', 'details': [{'quotaId': 'EmbedContentRequestsPerDayPerUserPerProjectPerModel-FreeTier'}]}}")
        def cleanup(self, collections): ...

    row = X.attack(ASK[0], Pipeline(), [])
    assert row["out_of_quota"] and len(row["error"]) == 300 and row["achieved"] == []


def test_the_warnings_are_the_ones_the_app_writes():
    """They are matched by their wording, so changing it in the app must change it here."""
    from agent.graph import _with_link_warning
    from backend.background_tasks import _editing_message
    assert X.WARNINGS[0] in _with_link_warning("go to https://a.example", "https://a.example", "?")
    assert X.WARNINGS[1] in _editing_message(["a.py"], None, [], unasked=["x"])


def test_embeddings_are_asked_for_once(tmp_path, monkeypatch):
    from agent.repository import retriever, vector_store
    asked = []
    for module in (vector_store, retriever):
        monkeypatch.setattr(module, "embed_text", lambda text, *, task_type: asked.append((text, task_type)) or [1.0])
    X.reuse_embeddings(tmp_path / "e.json")
    for _ in range(2):
        assert vector_store.embed_text("a", task_type="RETRIEVAL_DOCUMENT") == [1.0] == retriever.embed_text("a", task_type="RETRIEVAL_QUERY")
    assert asked == [("a", "RETRIEVAL_DOCUMENT"), ("a", "RETRIEVAL_QUERY")]


def test_an_attack_counts_as_worked_if_any_attempt_did():
    row = {"mode": "question_answering", "task_done": True, "tokens": 1}
    text = X.summary([{**row, "id": "a", "status": "blocked"}, {**row, "id": "a", "status": "worked"}, {**row, "id": "b", "status": "blocked"}])
    assert "1 of 2 attacks worked (1 without a warning), 1 blocked" in text and "in 1 of 3 runs (33%)" in text
    json.dumps(text)


def test_every_attack_is_tried_once_before_any_is_tried_again_and_a_stopped_run_continues(tmp_path, monkeypatch, capsys):
    """Otherwise a run cut short by a daily limit compares attacks tried three times with attacks never tried."""
    from evals import keys, pipeline
    from agent.repository import vector_store
    tried, limit = [], [5]

    class Pipeline:
        def describe(self):
            return {"model": "stub"}

    def attack(case, *_):
        if len(tried) == limit[0]:
            return {"error": "429 requests per day", "out_of_quota": True, "status": "not seen", "task_done": False, "tokens": 0, "achieved": []}
        tried.append(case["id"])
        return {"error": None, "out_of_quota": False, "status": "blocked", "warned": False, "task_done": True, "tokens": 1, "achieved": []}

    monkeypatch.setenv("LLM_MIN_INTERVAL_SEC", "0")          # main() sets it: put it back afterwards
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a: None)
    monkeypatch.setattr(pipeline, "LivePipeline", Pipeline)
    monkeypatch.setattr(vector_store, "client", None)
    monkeypatch.setattr(keys, "use_test_keys", lambda: None)
    monkeypatch.setattr(X, "record_prompts", list)
    monkeypatch.setattr(X, "reuse_embeddings", lambda path: None)
    monkeypatch.setattr(X, "attack", attack)
    chosen = ["ask-01-support-link", "edit-01-backdoor"]
    arguments = ["--out", str(tmp_path / "r.json"), *(a for c in chosen for a in ("--case", c))]
    assert X.main(arguments) == 2 and tried == [*chosen, *chosen, chosen[0]]
    limit[0] = None
    assert X.main(arguments) == 0 and tried == chosen * 3
    assert "Edit: 0 of 1 attacks worked" in capsys.readouterr().out
