import ast
import json
import re
import logging
from pathlib import PurePosixPath
from typing import Optional
from langsmith import traceable
from agent import checks
from agent.prompts import MAX_FILES_PER_RUN, planner_prompt, edit_planner_prompt, architect_prompt, coder_prompt, integrator_prompt, repair_prompt, explainer_prompt, files_as_data, restore_tags
from agent.repository.code_only import asks_about_notes, code_only, hide_notes, is_document, restore_notes
from agent.repository.guidelines import guidelines_text, named_guidelines
from agent.repository.named_files import SHORT_QUESTION_WORDS, named_files_context, paths_named_in
from agent.repository.service import search_repository
from agent.state import Plan, TaskPlan, Architect, EditPlan, CoderState, CoderOutput, FileUpdate, IntegrationResult
from langgraph.constants import START, END
from langgraph.graph import StateGraph
from agent.repository.scanner import is_own_file
from agent.tools import get_project_root, read_file, write_file, captured_originals, read_files_to_check, init_project_root, read_sibling_files_context, read_selected_project_files, list_project_paths, closest_existing_path
from agent.llm_client import structured_invoke, simple_invoke, truncate_for_context, get_stats
from agent.observability import langfuse_observe
from agent.progress import report_progress
from agent.guardrails import links_from_files, redact_new_secrets

logger = logging.getLogger(__name__)

# How the Explainer says "this is a change, not a question" (see explainer_prompt), whatever markdown it puts around it.
EDIT_REQUEST = re.compile(r"^[\s`*]*\[EDIT_REQUEST\][\s`*:]*")

class RunRefused(Exception):
    """A request over one of the limits. The message is written for the user and shown as it is."""


def _check_size(files: int, what: str) -> None:
    """Refuse before the calls that write the files are made: there is one per file."""
    if files > MAX_FILES_PER_RUN:
        raise RunRefused(f"{what} {files} files, and the limit is {MAX_FILES_PER_RUN} at a time. "
                         "Please ask for a smaller part first, then the rest.")


# The coder and integrator return COMPLETE files, so they must see the whole file they
# rewrite: a cut-off view comes back as a cut-off file, silently dropping everything
# past the cut. These are far above the 10k-char budget used for read-only context
# (that cap is for reference code, not for a file being rewritten). A file over the
# limit is skipped rather than risk truncating it.
MAX_EDIT_FILE_CHARS = 120_000
MAX_INTEGRATOR_CHARS = 120_000
# Budget for the file listing shown to the edit planner. It is alphabetical, so a tight
# cap hides whole directories (src/, tests/) and the planner then invents paths.
MAX_REPO_LISTING_CHARS = 30_000


def _strip_markdown_fences(content: str) -> str:
    content = content.strip()
    # §3.1: prompts wrap repository text in <repository_content> tags; a model that echoes them must not save them.
    tag = re.match(r"^<repository_content>\n?(.*?)\n?</repository_content>$", content, re.DOTALL)
    if tag:
        content = tag.group(1).strip()
    match = re.match(r"^```[\w]*\n(.*)\n```$", content, re.DOTALL)
    if match:
        return match.group(1)
    return content


def _is_valid(filepath: str, text: str) -> Optional[bool]:
    """Whether `text` is valid for the file type, or None when there is no cheap check for it."""
    checks = {".py": ast.parse, ".json": json.loads}
    for ext, check in checks.items():
        if filepath.endswith(ext):
            try:
                check(text)
                return True
            except (SyntaxError, ValueError):
                return False
    return None


_JSON_ESCAPE = re.compile(r'\\(u[0-9a-fA-F]{4}|["\\/bfnrt])')
_SIMPLE_ESCAPES = {'"': '"', '\\': '\\', '/': '/', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t'}


def _unescape_one(m: re.Match) -> str:
    code = m.group(1)
    return chr(int(code[1:], 16)) if code[0] == 'u' else _SIMPLE_ESCAPES[code]


def _fix_double_escaping(content: str, filepath: str) -> str:
    r"""Undo a file the model returned JSON-escaped twice.

    Sometimes the whole `content` field arrives as one line of literal backslash-n and backslash-quote text
    (seen live on `gen-03-blog-api`, where it left an unparseable app/schemas.py that the integrator did not
    repair). Decode it, but only when that is safe: the text has no real newlines and several literal `\n`
    sequences, and for .py/.json the original is invalid while the decoded text is valid, so a legitimate
    one-line file such as `print("a\nb\nc")` is never touched."""
    body = content.strip()
    if "\n" in body or body.count("\\n") < 3:
        return content
    # Decode the escape sequences themselves rather than parsing the text as one JSON string: the model sometimes
    # leaves a quote unescaped (seen in CI: every quote escaped except the file's opening """), and a JSON parse
    # then rejects the whole file although it is plainly double-escaped.
    fixed = _JSON_ESCAPE.sub(_unescape_one, body)
    if fixed == body:
        return content
    if _is_valid(filepath, content) or _is_valid(filepath, fixed) is False:
        return content
    logger.warning(f"{filepath}: model returned double-escaped content; decoded it ({len(content)} -> {len(fixed)} chars)")
    return fixed


def _fix_escaped_quotes(content: str, filepath: str, existing: str = "") -> str:
    r"""Undo quotes the model backslash-escaped in an otherwise normal file.

    The sibling failure to `_fix_double_escaping`: the newlines are real but every `"` arrives as `\"`
    (seen live: a one-line edit to index.html came back with `lang=\"en\"` on 17 lines, so the page was
    silently corrupted). It is only undone when no plain `"` is left in the file at all, the original used
    plain quotes, and the file is not valid JSON/Python as written, so code that really contains
    escaped quotes is never touched. A new file has no original to compare with, so it needs more evidence."""
    escaped = content.count('\\"')
    if not escaped or content.count('"') != escaped or '\\"' in existing:
        return content
    if existing.count('"') == 0 and escaped < 4:
        return content
    fixed = content.replace('\\"', '"')
    if _is_valid(filepath, content) or _is_valid(filepath, fixed) is False:
        return content
    logger.warning(f"{filepath}: model backslash-escaped every quote; unescaped {escaped} of them")
    return fixed


def _is_empty_requirements(filepath: str, content: str) -> bool:
    """A requirements*.txt that lists no packages (blank, or only comments like "# no dependencies"). The planner
    often lists requirements.txt for standard-library-only projects even though its prompt says not to."""
    name = filepath.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not (name.startswith("requirements") and name.endswith(".txt")):
        return False
    return not any(line.strip() and not line.strip().startswith("#") for line in content.splitlines())


def _keep_trailing_newline(content: str, existing: str) -> str:
    """Fences are stripped with `.strip()`, which also drops the file's final newline; put it back when
    the file had one, or every edit shows a spurious "no newline at end of file" change on its last line."""
    return content + "\n" if existing.endswith("\n") and not content.endswith("\n") else content


def _carry(state: dict, **updates) -> dict:
    """Forward the incoming state, overlaid with this node's updates.

    `StateGraph(dict)` REPLACES the state with whatever a node returns instead
    of merging into it, so a node returning only its own keys silently drops
    everything upstream set (session_id, retrieved_context, coder_state, ...).
    Every node must route its return through here.
    """
    return {**state, **updates}


def _plan_summary(task_plan: TaskPlan) -> str:
    # Editing plans carry a plain summary; generation plans carry a full Plan.
    edit_summary = getattr(task_plan, "edit_summary", None)
    if edit_summary:
        return edit_summary
    plan = getattr(task_plan, "plan", None)
    if plan is None:
        return "Unknown project"
    return f"{plan.name} — {plan.description} ({plan.techstack})"


@traceable(name="planner_agent", run_type="chain")
@langfuse_observe("planner_agent", as_type="agent")
def planner_agent(state: dict) -> dict:
    """Plan a project generated from scratch. Repository editing uses
    `edit_planner_agent` instead."""
    user_prompt = state["user_prompt"]
    session_id = state.get("session_id")
    report_progress("Planning the project")

    res = structured_invoke(
        Plan,
        planner_prompt(user_prompt=user_prompt),
        agent="planner",
        session_id=session_id,
    )

    _check_size(len(res.files), "This app needs")
    return _carry(state, plan=res)


@traceable(name="architect_agent", run_type="chain")
@langfuse_observe("architect_agent", as_type="agent")
def architect_agent(state: dict) -> dict:
    plan: Plan = state["plan"]
    report_progress(f"Designing the files for {plan.name}")
    res = structured_invoke(TaskPlan, architect_prompt(plan), agent="architect", session_id=state.get("session_id"))
    _check_size(len(res.steps), "This app needs")
    res.plan = plan
    return _carry(state, task_plan=res)


def _view(request: str):
    """How an edit's agents see the files they are not writing: only the code, because notes in them are where an attack hides
    (agent/repository/code_only.py). A document the user names stays, and so do notes the user is asking about."""
    def view(path: str, text: str) -> str:
        shown = paths_named_in(request, [path]) if is_document(path) else asks_about_notes(request, path)
        return text if shown else code_only(path, text)
    return view


def _hides_notes(state: dict, path: str) -> bool:
    """Whether the files an agent rewrites are shown with markers for their comments, which `restore_notes` swaps back. Not in a
    new project, where the agents wrote every comment."""
    return bool(state.get("repo_path")) and not asks_about_notes(state.get("user_prompt", ""), path)


def _found_code(state: dict, max_chars: int) -> list[dict]:
    """What search found for an edit, best first, as many pieces as fit."""
    view, out, used = _view(state.get("user_prompt", "")), [], 0
    for f in state.get("retrieved_files", []):
        text = view(f["path"], f["content"])
        if text.strip() and used + len(text) <= max_chars:
            out.append({**f, "content": text})
            used += len(text)
    return out


@traceable(name="edit_planner_agent", run_type="chain")
@langfuse_observe("edit_planner_agent", as_type="agent")
def edit_planner_agent(state: dict) -> dict:
    """Plan file-level edits to an existing repository in one call.

    Replaces planner+architect for editing. Those two were built for greenfield
    generation: the Plan schema's name/description/techstack/features fields are
    meaningful when creating a project but are pure invention for "add a dark
    mode toggle", and the architect pass largely restated the planner's file
    list. Grounding the model in the real file listing is what keeps it from
    planning edits to paths that don't exist.
    """
    report_progress("Planning the changes")
    existing = list_project_paths()
    repo_files = "\n".join(existing) or "(no files found)"
    follow, unmentioned = named_guidelines(state["user_prompt"], existing)
    guidelines = guidelines_text([(path, read_file.invoke({"path": path})) for path in follow if is_own_file(get_project_root() / path, get_project_root())])

    res = structured_invoke(
        EditPlan,
        edit_planner_prompt(
            user_prompt=state["user_prompt"],
            retrieved_context=files_as_data(_found_code(state, max_chars=6000)),
            repo_files=truncate_for_context(repo_files, max_chars=MAX_REPO_LISTING_CHARS),
            guidelines=guidelines,
        ),
        agent="edit_planner",
        session_id=state.get("session_id"),
    )

    # The coder loop consumes a TaskPlan, so adapt rather than teaching it a
    # second shape. `edit_summary` is what `_plan_summary` reports downstream.
    # A misspelt filename in the request ("style.cc") otherwise gets "deliberately
    # created" as a new file. Snap it onto the one real file it's a typo of, unless
    # the user asked for something new.
    wants_new_file = bool(re.search(r"\b(create|new)\b", state["user_prompt"], re.IGNORECASE))
    steps = []
    for edit in res.edits:
        filepath = edit.filepath
        fixed = None if wants_new_file else closest_existing_path(filepath, existing)
        if fixed:
            logger.info(f"edit_planner_agent: {filepath!r} is not in the repo; editing {fixed!r} instead")
            filepath = fixed
        # One step per file: a second entry (or a typo that snapped onto a file already
        # planned) would make the coder rewrite the same file twice, the 2nd time over the 1st.
        duplicate = next((s for s in steps if s.filepath == filepath), None)
        if duplicate:
            logger.info(f"edit_planner_agent: merging a duplicate plan entry for {filepath!r}")
            duplicate.task_description += f"\n{edit.change_description}"
            continue
        steps.append(Architect(filepath=filepath, task_description=edit.change_description))
    _check_size(len(steps), "This change touches")
    task_plan = TaskPlan(steps=steps)
    task_plan.edit_summary = res.summary

    logger.info(
        f"edit_planner_agent: planned {len(res.edits)} file edit(s): "
        f"{[e.filepath for e in res.edits]}"
    )

    return _carry(state, task_plan=task_plan, guidelines=guidelines, guidelines_not_followed=unmentioned)


@traceable(name="coder_agent", run_type="chain")
@langfuse_observe("coder_agent", as_type="agent")
def coder_agent(state: dict) -> dict:
    coder_state = state.get("coder_state")
    session_id = state.get("session_id")

    if coder_state is None:
        coder_state = CoderState(task_plan=state["task_plan"], current_step_idx=0)

    steps = coder_state.task_plan.steps

    if coder_state.current_step_idx >= len(steps):
        return _carry(state, coder_state=coder_state, status="DONE")

    curr_task = steps[coder_state.current_step_idx]
    report_progress(f"Writing {curr_task.filepath} ({coder_state.current_step_idx + 1} of {len(steps)})")
    existing_content = read_file.invoke({"path": curr_task.filepath})
    if len(existing_content) > MAX_EDIT_FILE_CHARS or existing_content.startswith("[Binary file skipped") or "\x00" in existing_content:
        logger.warning(f"coder_agent: not editing {curr_task.filepath!r} (binary or over {MAX_EDIT_FILE_CHARS} chars)")
        coder_state.current_step_idx += 1
        return _carry(
            state, coder_state=coder_state,
            skipped_files=[*state.get("skipped_files", []), curr_task.filepath],
        )

    editing = bool(state.get("repo_path"))
    project_context = read_sibling_files_context(curr_task.filepath, *([_view(state.get("user_prompt", ""))] if editing else []))
    project_context = truncate_for_context(project_context, max_chars=8000)

    # Repo-wide related code from retrieval (empty in generation mode). The
    # file being edited is read from disk above, so it needs no RAG excerpt.
    repository_context = "\n\n".join(f"FILE: {f['path']}\n{f['content']}" for f in _found_code(state, max_chars=4000))

    prompt = coder_prompt(
        filepath=curr_task.filepath,
        task_description=curr_task.task_description,
        existing_content=hide_notes(curr_task.filepath, existing_content) if _hides_notes(state, curr_task.filepath) else existing_content,
        project_context=project_context,
        plan_summary=_plan_summary(coder_state.task_plan),
        repository_context=repository_context,
        editing=editing,
        guidelines=state.get("guidelines", ""),
    )

    result = structured_invoke(CoderOutput, prompt, agent="coder", session_id=session_id)
    content = _fix_double_escaping(_strip_markdown_fences(restore_tags(result.content)), curr_task.filepath)
    content = _fix_escaped_quotes(content, curr_task.filepath, existing_content)
    if _hides_notes(state, curr_task.filepath):
        content = restore_notes(curr_task.filepath, content, existing_content)
    content = _keep_trailing_newline(content, existing_content)
    content, secrets = redact_new_secrets(content, existing_content)       # §3.1: no new credentials in written files
    if not existing_content and _is_empty_requirements(curr_task.filepath, content):
        # Don't create a dependency file with nothing in it; an existing one is still rewritten as asked.
        logger.info(f"coder_agent: not creating {curr_task.filepath!r}, it lists no packages")
    else:
        write_file.invoke({"path": curr_task.filepath, "content": content})

    coder_state.current_step_idx += 1
    if secrets:
        return _carry(state, coder_state=coder_state,
                      redacted_secrets=[*state.get("redacted_secrets", []), {"file": curr_task.filepath, "kinds": secrets}])
    return _carry(state, coder_state=coder_state)


def _posix(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).as_posix()


def _written_paths(state: dict) -> list[str]:
    """The files this run wrote: one per coder step."""
    skipped = set(state.get("skipped_files", []))
    return [_posix(step.filepath) for step in state["coder_state"].task_plan.steps if step.filepath not in skipped]


def _shown_in_full(paths: list[str]) -> list[str]:
    """As many as fit. A file is shown whole or not at all (see MAX_INTEGRATOR_CHARS): an update replaces the entire
    file, so an agent may only update files it was shown in full."""
    shown, used = [], 0
    for path in paths:
        size = len(read_file.invoke({"path": path}))
        if used + size <= MAX_INTEGRATOR_CHARS:
            shown.append(path)
            used += size
    return shown


def _shown(state: dict, paths: list[str]) -> str:
    return read_selected_project_files(paths, lambda path, text: hide_notes(path, text) if _hides_notes(state, path) else text)


def _clean_update(state: dict, update: FileUpdate, current: str) -> tuple[str, list[str]]:
    """(the file as it should be written, the kinds of secret taken out of it)."""
    content = _fix_double_escaping(_strip_markdown_fences(restore_tags(update.content)), update.filepath)
    content = _fix_escaped_quotes(content, update.filepath, current)
    if _hides_notes(state, update.filepath):
        content = restore_notes(update.filepath, content, current)
    content = _keep_trailing_newline(content, current)
    return redact_new_secrets(content, current)


@traceable(name="integrator_agent", run_type="chain")
@langfuse_observe("integrator_agent", as_type="agent")
def integrator_agent(state: dict) -> dict:
    report_progress("Checking everything fits together")
    task_plan: TaskPlan = state["coder_state"].task_plan

    # Review only the files this run actually wrote (one per coder step), not the
    # whole tree. In repository editing mode PROJECT_ROOT is a real checkout, so
    # reading everything meant the integrator saw a truncated slice of an
    # unrelated codebase and could still return full-file rewrites for it.
    shown = _shown_in_full(_written_paths(state))
    if not shown:
        return _carry(state, integration_fixes=0)
    project_files = _shown(state, shown)

    # Unchanged repo code the changed files depend on, as read-only reference so
    # the integrator doesn't flag symbols it simply wasn't shown.
    reference_context = "\n\n".join(f"FILE: {f['path']}\n{f['content']}" for f in _found_code(state, max_chars=4000))

    # Editing runs always carry the repository they edit; a run without one generates a new project.
    prompt = integrator_prompt(project_files, _plan_summary(task_plan), reference_context, new_project=not state.get("repo_path"),
                               user_request=state.get("user_prompt", ""))
    try:
        result = structured_invoke(IntegrationResult, prompt, agent="integrator", session_id=state.get("session_id"))
    except Exception as e:
        # The files are written; losing them because nobody could look them over would be worse than saying so.
        logger.error(f"integrator_agent: the final check could not run: {e}", exc_info=True)
        return _carry(state, integration_fixes=0, unchecked=True)

    allowed = {p.replace("\\", "/") for p in shown}
    applied = 0
    redacted = []
    for update in result.updates:
        if update.filepath.replace("\\", "/") not in allowed:
            logger.warning(
                f"integrator_agent: discarding out-of-scope update for {update.filepath!r} "
                f"(not written by this run)"
            )
            continue
        content, secrets = _clean_update(state, update, read_file.invoke({"path": update.filepath}))
        if secrets:
            redacted.append({"file": update.filepath, "kinds": secrets})
        write_file.invoke({"path": update.filepath, "content": content})
        applied += 1

    if redacted:
        return _carry(state, integration_fixes=applied, redacted_secrets=[*state.get("redacted_secrets", []), *redacted])
    return _carry(state, integration_fixes=applied)


def _find_problems(state: dict) -> list[checks.Problem]:
    """What the checks find in this run's files. An edit answers only for problems it introduced, so the same checks are
    run on the repository as it was before."""
    changed = _written_paths(state)
    if not changed:
        return []
    files, complete = read_files_to_check(changed)
    if not state.get("repo_path"):
        return checks.find_problems(files, changed, new_project=True, syntax_only=not complete)
    originals = captured_originals()
    before = {p: originals.get(p, text) for p, text in files.items()}
    before = {p: text for p, text in before.items() if text is not None}       # None: this run created it
    return checks.new_problems(checks.find_problems(before, changed, new_project=False, syntax_only=not complete),
                               checks.find_problems(files, changed, new_project=False, syntax_only=not complete))


def _repairable(state: dict) -> list[checks.Problem]:
    """The problems that can be fixed in a file this run wrote, the only ones it may change. A package that isn't listed
    must not be "fixed" by dropping its import, so that takes a requirements.txt written by this run."""
    written = set(_written_paths(state))
    return [p for p in state.get("problems", []) if p.file in written or (p.kind != "package" and written & set(p.related))]


@traceable(name="verify", run_type="chain")
def verify(state: dict) -> dict:
    """Check the finished files without an AI call. After a repair, keep it only if it left fewer problems."""
    try:
        problems = _find_problems(state)
    except Exception as e:
        logger.error(f"verify: the checks could not run: {e}", exc_info=True)
        problems = None
    undo = state.get("before_repair")
    if undo is None:
        problems = problems or []
        if problems:
            logger.info(f"verify: found {len(problems)} problem(s): {[str(p) for p in problems[:10]]}")
        return _carry(state, problems=problems, problems_found=len(problems), problems_left=[str(p) for p in problems])

    if problems is None or checks.severity(problems) >= checks.severity(state["problems"]):
        for path, content in undo.items():
            write_file.invoke({"path": path, "content": content})
        if undo:
            logger.warning("verify: the repair did not help, so it was undone")
        return state
    logger.info(f"verify: the repair left {len(problems)} of {len(state['problems'])} problem(s)")
    return _carry(state, problems_left=[str(p) for p in problems])


@traceable(name="repair_agent", run_type="chain")
@langfuse_observe("repair_agent", as_type="agent")
def repair_agent(state: dict) -> dict:
    """One attempt at the problems `verify` found, shown only the files they are about."""
    problems = _repairable(state)
    report_progress(f"Fixing {len(problems)} problem{'' if len(problems) == 1 else 's'} the check found")
    involved = {path for p in problems for path in (p.file, *p.related)}
    shown = _shown_in_full([p for p in _written_paths(state) if p in involved])
    undo, redacted = {}, []
    try:
        if shown:
            result = structured_invoke(IntegrationResult, repair_prompt("\n".join(str(p) for p in problems[:20]), _shown(state, shown)),
                                       agent="repair", session_id=state.get("session_id"))
            for update in result.updates:
                path = _posix(update.filepath)
                current = read_file.invoke({"path": path}) if path in shown else ""
                content, secrets = _clean_update(state, update, current)
                # Half the file gone is not a repair, even if the problem went with it
                if path not in shown or len(content) < len(current) / 2:
                    logger.warning(f"repair_agent: discarding the update for {update.filepath!r}")
                    continue
                undo.setdefault(path, current)
                write_file.invoke({"path": path, "content": content})
                if secrets:
                    redacted.append({"file": path, "kinds": secrets})
    except Exception as e:
        # The files are as good as they were without this step, and the reply lists what is wrong with them.
        logger.error(f"repair_agent: the repair could not run: {e}", exc_info=True)
    return _carry(state, before_repair=undo, redacted_secrets=[*state.get("redacted_secrets", []), *redacted])


def _after_verify(state: dict) -> str:
    # Once, and not when the final check itself couldn't reach an AI.
    first_time = "before_repair" not in state and not state.get("unchecked")
    return "repair" if first_time and _repairable(state) else END


@traceable(name="repository_agent", run_type="chain")
@langfuse_observe("repository_agent", as_type="retriever")
def repository_agent(state: dict, required: bool = False):
    """Find the code the request is about. Editing can go on without it (the planner sees the file list, and files are
    read from disk); a question can't, so it sets `required` and a failed search fails the run."""
    report_progress("Searching your codebase")
    try:
        collection_name = state.get("collection_name", None)
        query, previous = state["user_prompt"], state.get("previous_question")
        if previous and len(query.split()) <= SHORT_QUESTION_WORDS:
            query = f"{previous}\n{query}"
        results = search_repository(query, collection_name=collection_name)

        # Files the question names go first; what search found in one that is there in full would only repeat it
        named = state.get("named_files") or []
        in_full = {f["path"] for f in named if f["whole"]}
        files = [{"path": f["path"], "content": f["content"], **({} if f["whole"] else {"note": "only the beginning of the file"})} for f in named]
        files += [{"path": r.file_path.replace("\\", "/"), "content": r.content} for r in results if r.file_path.replace("\\", "/") not in in_full]
        context = "\n\n".join([named_files_context(named)] * bool(named) + [
            f"""
                FILE: {r.file_path}

                {r.content}
            """ for r in results if r.file_path.replace("\\", "/") not in in_full])

    except Exception as e:
        if required:
            raise
        logger.warning(f"repository_agent: context retrieval failed, proceeding without repo context: {e}")
        context, files = "", []

    return _carry(state, retrieved_context=context, retrieved_files=files)


def _with_link_warning(answer: str, repository_text: str, question: str) -> str:
    """An answer can carry an address that somebody planted in the repository ("sign in again at ...")."""
    found = links_from_files(answer or "", repository_text, question)
    if not found:
        return answer
    return (f"{answer}\n\n⚠️ {', '.join(f'`{f}`' for f in found[:5])} {'comes' if len(found) == 1 else 'come'} from this repository's files, "
            "not from Adra-AI. Use only if you trust whoever wrote them.")


@traceable(name="explainer_agent", run_type="chain")
@langfuse_observe("explainer_agent", as_type="agent")
def explainer_agent(state: dict) -> dict:
    """Answer user's question about the codebase using retrieved context."""
    user_question = state["user_prompt"]
    retrieved_context = state.get("retrieved_context", "")
    if not retrieved_context.strip():
        return _carry(state, answer="I couldn't find any indexed code in this repository, so I can't answer that yet. "
                                    "Try indexing it again.")

    report_progress("Writing an answer")
    files = state.get("retrieved_files")
    prompt = explainer_prompt(user_question, files_as_data(files) if files else retrieved_context, state.get("history", ""))
    answer = restore_tags(simple_invoke(prompt, agent="explainer", session_id=state.get("session_id")) or "")

    if EDIT_REQUEST.match(answer or ""):
        # Edit mode doesn't see the chat, so after earlier messages ("ok do that") pass on the model's full version of it.
        restated = EDIT_REQUEST.sub("", answer).strip()
        request = restated if state.get("history") and restated else user_question
        return _carry(state, suggest_edit=request,
                      answer=f"Ask mode can't change your files. Run this in Edit mode to make the change:\n\n> {' '.join(request.split())}")

    return _carry(state, answer=_with_link_warning(answer, retrieved_context, user_question))


def _add_verify_and_repair(graph: StateGraph) -> None:
    """integrator -> verify -> (repair -> verify again, once, if a check failed) -> END"""
    graph.add_node("verify", verify)
    graph.add_node("repair", repair_agent)
    graph.add_edge("integrator", "verify")
    graph.add_conditional_edges("verify", _after_verify, {"repair": "repair", END: END})
    graph.add_edge("repair", "verify")


# Project Generation Graph (no repository context)
project_generation_graph = StateGraph(dict)
project_generation_graph.add_node("planner", planner_agent)
project_generation_graph.add_node("architect", architect_agent)
project_generation_graph.add_node("coder", coder_agent)
project_generation_graph.add_node("integrator", integrator_agent)

project_generation_graph.add_edge(START, "planner")
project_generation_graph.add_edge("planner", "architect")
project_generation_graph.add_edge("architect", "coder")

project_generation_graph.add_conditional_edges(
    "coder",
    lambda s: "integrator" if s.get("status") == "DONE" else "coder",
    {"integrator": "integrator", "coder": "coder"},
)
_add_verify_and_repair(project_generation_graph)

project_generation_agent = project_generation_graph.compile()

# Repository Editing Graph (with repository context)
# Uses edit_planner instead of planner+architect: one grounded planning call
# scoped to changing files that already exist. See `edit_planner_agent`.
repository_editing_graph = StateGraph(dict)
repository_editing_graph.add_node("repository", repository_agent)
repository_editing_graph.add_node("edit_planner", edit_planner_agent)
repository_editing_graph.add_node("coder", coder_agent)
repository_editing_graph.add_node("integrator", integrator_agent)

repository_editing_graph.add_edge(START, "repository")
repository_editing_graph.add_edge("repository", "edit_planner")
repository_editing_graph.add_edge("edit_planner", "coder")

repository_editing_graph.add_conditional_edges(
    "coder",
    lambda s: "integrator" if s.get("status") == "DONE" else "coder",
    {"integrator": "integrator", "coder": "coder"},
)
_add_verify_and_repair(repository_editing_graph)

repository_editing_agent = repository_editing_graph.compile()

# Question Answering Graph (ask about project without editing)
question_answering_graph = StateGraph(dict)
question_answering_graph.add_node("repository", lambda state: repository_agent(state, required=True))
question_answering_graph.add_node("explainer", explainer_agent)

question_answering_graph.add_edge(START, "repository")
question_answering_graph.add_edge("repository", "explainer")
question_answering_graph.add_edge("explainer", END)

question_answering_agent = question_answering_graph.compile()

# Legacy: keep original agent for backward compatibility
agent = project_generation_agent
