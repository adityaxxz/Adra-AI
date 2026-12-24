"""Languages and folders that get indexed, search failures, edits that overlap, and light list endpoints."""
import asyncio

import httpx
import pytest
from sqlalchemy import event

import agent.graph as G
import agent.repository.service as S
import backend.main as M
from agent.repository import vector_store as V
from agent.repository.chunker import chunk_repository
from agent.repository.scanner import scan_repository
from backend.db_models import Project, Repository, Session, SessionMode, User

# ---------------------------------------------------------------- what gets indexed

def _scanned(root):
    return sorted(f.path.replace("\\", "/") for f in scan_repository(str(root)))


def test_common_languages_and_key_files_are_indexed(make_repo):
    wanted = ["A.java", "b.cpp", "b.h", "c.cs", "d.rs", "e.rb", "f.php", "g.kt", "h.swift", "i.yml", "j.sql", "k.sh", "l.toml",
              "m.vue", "n.mjs", "Dockerfile", "requirements.txt"]
    root = make_repo({**{name: "x" for name in wanted}, "notes.txt": "x", "photo.png": "x"})
    assert _scanned(root) == sorted(wanted)


def test_lib_is_source_but_dependencies_and_build_output_are_not(make_repo, tmp_path):
    root = make_repo({f"{d}/a.py": "x = 1" for d in (
        "lib", "src/lib", "node_modules/p", "env/Lib/site-packages/p", "vendor/p", "target/p", "dist")})
    assert _scanned(root) == ["lib/a.py", "src/lib/a.py"]


def test_the_repositorys_own_folder_name_is_not_a_reason_to_skip_it(tmp_path):
    root = tmp_path / "build"
    root.mkdir()
    (root / "a.py").write_text("x = 1")
    assert _scanned(root) == ["a.py"]


JAVA = "package a;\n\n" + "\n\n".join(
    f"public class C{i} {{\n" + "\n".join(f"    int f{i}_{j}() {{ return {j}; }}" for j in range(12)) + "\n}" for i in range(6))


def test_a_language_without_its_own_parser_is_cut_between_classes(make_repo):
    chunks = [c.content for c in chunk_repository(scan_repository(str(make_repo({"A.java": JAVA}))))]
    assert len(chunks) > 1
    for i in range(6):
        assert any(f"class C{i} " in c and f"f{i}_0(" in c and f"f{i}_11(" in c for c in chunks), f"C{i} was cut in the middle"


def test_generated_files_are_kept_but_not_embedded(make_repo):
    root = make_repo({"package-lock.json": '{"packages": {}}', "pnpm-lock.yaml": "a: 1", "app.min.js": "var a=1", "app.js": "var a=1"})
    assert {c.file_path for c in chunk_repository(scan_repository(str(root)))} == {"app.js"}
    assert "package-lock.json" in S.snapshot_repo_files(str(root)), "it is still part of the user's repository"


def test_a_repository_with_nothing_to_index_says_so(make_repo, monkeypatch):
    from backend.background_tasks import _indexing_message
    monkeypatch.setattr(S, "get_file_hashes", lambda c: {})
    monkeypatch.setattr(S, "get_files_in_collection", lambda c: set())
    with pytest.raises(ValueError) as empty:
        S.index_repository(str(make_repo({"photo.png": "x"})), "c")
    assert _indexing_message(empty.value) == "No supported code files were found in this repository."


# ---------------------------------------------------------------- search failures

@pytest.fixture
def answered(monkeypatch):
    prompts = []
    monkeypatch.setattr(G, "simple_invoke", lambda prompt, **kw: prompts.append(prompt) or "an answer")
    return prompts


def _ask():
    return G.question_answering_agent.invoke({"user_prompt": "how does login work?", "collection_name": "c", "session_id": "s"})


def test_a_question_fails_when_the_code_cannot_be_searched(monkeypatch, answered):
    def down(*a, **kw):
        raise ConnectionError("qdrant is down")
    monkeypatch.setattr(G, "search_repository", down)
    with pytest.raises(ConnectionError):
        _ask()
    assert answered == [], "it used to answer without having seen any code"


def test_the_vector_store_reports_a_failed_search(monkeypatch):
    class Down:
        def query_points(self, **kw):
            raise ConnectionError("qdrant is down")
    monkeypatch.setattr(V, "client", Down())
    with pytest.raises(ConnectionError):
        V.search([0.1], "c")


def test_a_question_that_finds_no_code_is_not_sent_to_the_model(monkeypatch, answered):
    monkeypatch.setattr(G, "search_repository", lambda *a, **kw: [])
    assert "couldn't find any indexed code" in _ask()["answer"] and answered == []


# ---------------------------------------------------------------- database-backed

@pytest.fixture
async def client(db_session_maker, monkeypatch, tmp_path):
    async def get_db():
        async with db_session_maker() as db:
            yield db
    async with db_session_maker() as db:
        db.add(User(id="u1", email="u1@example.com", name="u1", provider="google"))
        await db.flush()
        for rid in ("r1", "r2"):
            db.add(Repository(id=rid, user_id="u1", name=rid, provider="local", local_path=str(tmp_path), collection_name=rid,
                              files={"a.py": "BIGFILE", "b.py": "BIGFILE"}))
        db.add(Project(id="p1", user_id="u1", name="p", prompt="x", files={"a.py": "BIGFILE"}))
        db.add(Session(id="s1", user_id="u1", mode=SessionMode.EDITING, repository_id="r1", result={"files": "BIGFILE"}))
        await db.commit()
    monkeypatch.setattr(M, "async_session", db_session_maker)
    M.app.dependency_overrides[M.get_db] = get_db
    M.app.dependency_overrides[M.get_current_user] = lambda: {"sub": "u1"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=M.app), base_url="http://test") as c:
            yield c
    finally:
        M.app.dependency_overrides.clear()


@pytest.mark.integration
async def test_edits_on_one_repository_take_turns(client, monkeypatch):
    running, most, order = {}, {}, []

    async def edit(session_id, repo_path, collection_name, **kw):
        running[collection_name] = running.get(collection_name, 0) + 1
        most[collection_name] = max(most.get(collection_name, 0), running[collection_name])
        most["all"] = max(most.get("all", 0), sum(running.values()))
        await asyncio.sleep(0.2)
        running[collection_name] -= 1
        order.append(session_id)
        if session_id == "e1":
            raise RuntimeError("a failed edit must let the next one run")
        return {"success": True, "edited_files": {}, "message": "ok", "metrics": None}
    monkeypatch.setattr(M.task_manager, "execute_repository_editing", edit)

    async def send(sid, repo):
        return await client.post("/generate", json={"prompt": "x", "mode": "editing", "repository_id": repo, "session_id": sid})
    replies = await asyncio.gather(send("e1", "r1"), send("e2", "r1"), send("e3", "r2"))
    assert [r.status_code for r in replies] == [200, 200, 200]
    assert sorted(order) == ["e1", "e2", "e3"]
    assert most["r1"] == 1, "two edits wrote to one repository at the same time"
    assert most["all"] == 2, "different repositories don't wait for each other"


@pytest.mark.integration
async def test_lists_do_not_load_file_contents(client, db_session_maker):
    engine = db_session_maker.kw["bind"].sync_engine
    statements = []

    def record(conn, cursor, statement, *rest):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", record)
    try:
        projects, sessions = (await client.get("/projects")).json(), (await client.get("/sessions")).json()
        heavy = [s for s in statements if "projects.files" in s or "projects.prompt" in s or "sessions.result" in s or "sessions.messages" in s]
        repos = (await client.get("/repositories")).json()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert heavy == []
    assert [p["id"] for p in projects] == ["p1"] and [s["id"] for s in sessions] == ["s1"]
    assert not any("repositories.files," in s or "repositories.files " in s.split("FROM")[0] for s in statements)
    assert sorted((r["id"], r["files_count"]) for r in repos) == [("r1", 2), ("r2", 2)]      # not indexed yet: counted from the files
