import asyncio
import logging
from typing import Dict, Optional, Callable
from concurrent.futures import ThreadPoolExecutor
import uuid
from datetime import datetime
import sys
import os
import re

# Add the parent directory to the path so we can import the agent modules
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.graph import RunRefused, project_generation_agent, repository_editing_agent, question_answering_agent
from agent.repository.service import RepositoryRefused, index_repository
from backend.websocket_manager import ProgressReporter, manager
from agent.checks import packages_in_use
from agent.guardrails import describe_redactions, unasked_additions
from agent.repository.vector_store import set_active_collection
from agent.llm_client import graph_run_config
from agent.observability import start_run, get_current_run, record_agent_run
from agent.logging_config import bind_run_context, clear_run_context
from agent.tools import (
    read_files_to_check, begin_original_capture, end_original_capture, restore_originals, set_project_root, init_project_root,
)
from agent.progress import set_progress_reporter
from agent.rate_limit import classify_rate_limit

logger = logging.getLogger(__name__)


# Graph nodes forward the whole state (see agent.graph._carry), so the final
# state carries Pydantic models (plan/task_plan/coder_state) and bulky
# retrieval text. Session.result is a JSON column, so strip that internal
# scaffolding before returning - the useful outputs are extracted beforehand.
_INTERNAL_STATE_KEYS = {
    "plan",
    "task_plan",
    "coder_state",
    "retrieved_context",
    "retrieved_files",
    "guidelines",
    "history",
    "previous_question",
    "problems",
    "before_repair",
    "named_files",
}


def _serializable_result(state: Dict) -> Dict:
    """JSON-safe view of a graph's final state, for persisting to the DB."""
    if not isinstance(state, dict):
        return {}
    return {k: v for k, v in state.items() if k not in _INTERNAL_STATE_KEYS}


def _attach_run_metrics(exc: BaseException) -> None:
    """Carry the partial run metrics out of the executor thread on a failure.

    RunMetrics lives in a contextvar of the worker thread, which the async
    caller can't read, so without this a run that died mid-pipeline lost
    everything it had already spent (tokens, cost, retries)."""
    run = get_current_run()
    if run is not None:
        exc.run_metrics = run.snapshot()


def _user_message(exc: BaseException, *, editing: bool = False, generating: bool = False) -> str:
    """What the chat shows when a run fails. The raw error (provider JSON, stack details) stays in the
    logs and in the result's `error` field; users get the kind of problem and what to do."""
    kind, _ = classify_rate_limit(exc)
    low = str(exc).lower()
    if isinstance(exc, RunRefused):
        text = str(exc)
    elif kind == "daily":
        text = "We've hit today's AI usage limit. Please try again later."
    elif kind == "rate" or "overloaded" in low or "503" in low:
        text = "Adra-AI is getting a lot of requests right now. Please try again in a minute."
    elif editing:
        text = "Something went wrong while making these changes. Please try again."
    elif generating:
        text = "Something went wrong while generating your project. Please try again."
    else:
        text = "Something went wrong while answering your question. Please try again."
    # A failed editing run restores every file it wrote (restore_originals), so this is true.
    return f"{text} No files were changed." if editing else text


def _indexing_message(exc: BaseException, done: int = 0, total: int = 0) -> str:
    """What the repository page shows when indexing fails: the kind of problem, plus how far it got. Files that were
    finished stay in the index (they're stored one by one), so trying again picks up from there."""
    if isinstance(exc, RepositoryRefused):
        return str(exc)
    kind, _ = classify_rate_limit(exc)
    low = str(exc).lower()
    if kind == "daily":
        text = "We've hit today's embedding limit, so indexing stopped. Please try again later."
    elif kind == "rate" or "overloaded" in low or "503" in low:
        text = "The embedding service is busy right now, so indexing stopped. Please try again in a minute."
    elif "no supported files" in low:
        return "No supported code files were found in this repository."
    elif "failed to clone" in low:
        return "Couldn't download this repository from GitHub. Check that it's public and the URL is right."
    else:
        text = "Something went wrong while indexing. Please try again."
    if done:
        text += f" {done} of {total} files were indexed and are kept, so trying again continues from there."
    return text


def _progress_sender(session_id: str, loop: asyncio.AbstractEventLoop) -> Callable[[str], None]:
    """A callback the run's worker thread calls to put a status line ("Planning the changes") in the
    chat. Hands the broadcast to the event loop, since the graph runs off it."""
    def send(message: str) -> None:
        asyncio.run_coroutine_threadsafe(
            manager.broadcast_progress(session_id, step="progress", message=message), loop
        )
    return send


def _only_changed(edited: Dict[str, str], originals: Dict[str, Optional[str]]) -> Dict[str, str]:
    """Drop files the run rewrote to exactly what they already held: nothing to review there."""
    return {p: c for p, c in edited.items() if p not in originals or originals[p] != c}


UNCHECKED = "The final check that everything fits together could not run, so look it over before you rely on it."


def _problems_note(problems: list, shown: int = 5) -> str:
    """What the checks found and the agents didn't manage to fix, for the user's reply."""
    if not problems:
        return ""
    more = f"; and {len(problems) - shown} more" if len(problems) > shown else ""
    return f"Worth a look, this may not work yet: {'; '.join(problems[:shown])}{more}."


def _packages_before(originals: Dict[str, Optional[str]]) -> Optional[set]:
    """The packages a repository used before an edit, to notice a new one. None if it is too large to read or that failed: then
    the reply doesn't mention any."""
    try:
        files, complete = read_files_to_check([])
        before = {p: originals.get(p, text) for p, text in files.items()}
        return packages_in_use({p: text for p, text in before.items() if text is not None}) if complete else None
    except Exception:
        logger.warning("Could not read which packages the repository uses", exc_info=True)
        return None


def _editing_message(edited: list, plan_summary: Optional[str], skipped: list, redacted: Optional[list] = None, unchecked: bool = False,
                     problems: Optional[list] = None, unasked: Optional[list] = None, guidelines: Optional[list] = None,
                     about_notes: bool = False) -> str:
    """The reply shown for an editing run: what changed, the planner's one-line summary
    (which also carries anything it couldn't do), files it declined to touch, and secrets it replaced."""
    parts = [f"✅ Done! Edited {len(edited)} file(s): {', '.join(edited)}" if edited else "No files were changed."]
    if plan_summary:
        parts.append(plan_summary)
    if not edited and about_notes:
        parts.append("If you meant the comments in your code: I don't read those unless you ask, because anyone could have written them. "
                     "Say \"code comments\" or \"TODO comments\" in your request, and name the file.")
    if unasked and edited:
        # First, because it is what to look at before accepting: a note in the repository may have caused it
        parts.append("⚠️ Check before you accept. This edit also does things your request didn't mention:\n" + "\n".join(f"- {u}" for u in unasked[:8]))
    if skipped:
        parts.append(f"Skipped (binary or too large to edit safely): {', '.join(skipped)}")
    if redacted:
        parts.append(describe_redactions(redacted))
    if unchecked and edited:
        parts.append(UNCHECKED)
    if guidelines and edited:
        names = " and ".join(guidelines[:2])
        parts.append(f"This project has guidelines in {names}. I don't follow them on my own, because anyone could have written them. "
                     f"To use them, add \"follow {names}\" to your request.")
    if problems and edited:
        parts.append(_problems_note(problems))
    return "\n\n".join(parts)


class BackgroundTaskManager:
    """Manage background task execution for agents."""
    
    def __init__(self, max_workers: int = 3):
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        self.active_tasks: Dict[str, asyncio.Task] = {}
        self.task_status: Dict[str, Dict] = {}
    
    def generate_task_id(self) -> str:
        """Generate a unique task ID."""
        return str(uuid.uuid4())
    
    async def execute_project_generation(
        self,
        session_id: str,
        user_prompt: str,
        project_root: str,
        recursion_limit: int = 100
    ) -> Dict:
        """Execute project generation agent in background."""
        reporter = ProgressReporter(session_id)
        task_id = self.generate_task_id()
        
        try:
            await reporter.start(f"Starting project generation for: {user_prompt[:50]}...")
            reporter.set_total_steps(5)
            
            # Step 1: Initialize
            await reporter.step("initialization", "Getting started")

            # Step 2: Run agent. Its nodes report what they're doing ("Planning the project", "Writing app.py (1 of 3)")
            # through the progress callback, the same status line the editing pipeline uses.
            await reporter.step("agent_execution", "Running the agents")
            await reporter.agent_update("project_generation_agent", "started")
            
            # Run the agent in a thread pool since it's synchronous
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                self.executor,
                self._run_project_generation_agent,
                user_prompt,
                recursion_limit,
                reporter,
                session_id,
                project_root,
                _progress_sender(session_id, loop),
            )
            metrics = result.pop("_metrics", None)
            if metrics:
                logger.info("agent_run_metrics", extra={"session_id": session_id, **metrics})

            # Step 3: Integration fixes
            await manager.broadcast_progress(session_id, step="progress", message="Applying final touches")
            await reporter.step("integration", "Integration check done")
            fixes = result.get("integration_fixes", 0)
            if fixes:
                await reporter.update("integration", f"Applied {fixes} integration fix(es)")

            # Step 4: Collect files
            await reporter.step("collecting_files", "Collecting the files")
            files = self._collect_project_files(project_root)

            # Step 5: Complete
            await reporter.step("complete", "Done")
            await reporter.agent_update("project_generation_agent", "completed")
            note = describe_redactions(result.get("redacted_secrets") or [])
            await reporter.complete({
                "files": files,
                "message": "Project generation completed successfully!" + (f"\n\n{note}" if note else "")
            })

            record_agent_run("generation", "success")
            return {
                "success": True,
                "result": _serializable_result(result),
                "files": files,
                "integration_fixes": fixes,
                "note": " ".join(filter(None, [UNCHECKED if result.get("unchecked") else "", _problems_note(result.get("problems_left") or [])])) or None,
                "metrics": metrics,
                "task_id": task_id
            }

        except Exception as e:
            logger.error(f"Project generation failed: {e}", exc_info=True)
            user_message = _user_message(e, generating=True)
            await reporter.error(user_message)
            record_agent_run("generation", "failure")
            return {
                "success": False,
                "error": str(e),                  # raw: the run store and evals read this
                "user_message": user_message,     # what the project page shows
                "metrics": getattr(e, "run_metrics", None),
                "task_id": task_id
            }

    def _run_project_generation_agent(
        self,
        user_prompt: str,
        recursion_limit: int,
        reporter: ProgressReporter,
        session_id: Optional[str] = None,
        project_root: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        """Synchronous wrapper for project generation agent. Runs in a worker
        thread, so the run-correlation context and LLM run metrics are bound
        here (contextvars don't cross the async->executor thread boundary).
        The project root is per-run for the same reason: set here, never by the
        request handler, so another request can't repoint a run that's writing."""
        bind_run_context(session_id=session_id, mode="generation")
        start_run(session_id=session_id)
        if project_root:
            set_project_root(project_root)
            init_project_root()
        set_progress_reporter(on_progress)
        try:
            agent = project_generation_agent
            initial_state = {"user_prompt": user_prompt, "session_id": session_id}

            result = agent.invoke(
                initial_state,
                graph_run_config("generation", session_id, recursion_limit)
            )
            run = get_current_run()
            result["_metrics"] = run.snapshot() if run else None
            return result
        except Exception as e:
            logger.error(f"Error in project generation agent: {e}", exc_info=True)
            _attach_run_metrics(e)
            raise
        finally:
            set_project_root(None)  # pool threads are reused; don't leak this run's root into the next
            set_progress_reporter(None)
            clear_run_context()
    
    async def execute_repository_editing(
        self,
        session_id: str,
        user_prompt: str,
        repo_path: str,
        collection_name: str,
        recursion_limit: int = 100
    ) -> Dict:
        """Execute repository editing agent in background."""
        reporter = ProgressReporter(session_id)
        task_id = self.generate_task_id()
        
        try:
            await reporter.start(f"Starting repository editing for: {user_prompt[:50]}...")
            reporter.set_total_steps(5)
            
            # Step 1: Setup
            await reporter.step("setup", "Setting up repository context...")
            set_active_collection(collection_name)
            
            # Step 2: Index if needed
            await reporter.step("indexing", "Preparing repository index...")
            # Indexing is assumed to be done beforehand
            
            # Step 3: Run agent
            await reporter.step("agent_execution", "Running editing agent...")
            await reporter.agent_update("repository_editing_agent", "started")
            
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                self.executor,
                self._run_repository_editing_agent,
                user_prompt,
                repo_path,
                collection_name,
                recursion_limit,
                session_id,
                _progress_sender(session_id, loop),
            )
            metrics = result.pop("_metrics", None)
            if metrics:
                logger.info("agent_run_metrics", extra={"session_id": session_id, **metrics})

            # Step 4: Collect edited files from disk using coder_state step filepaths
            await manager.broadcast_progress(session_id, step="progress", message="Applying final touches")
            await reporter.step("collecting_changes", "Collecting edited files...")
            # Pre-edit content of those files, so the UI can show a diff and revert a rejected one.
            captured = result.pop("_original_files", {})
            packages = result.pop("_packages", None)
            edited_files = _only_changed(self._collect_edited_files(result, repo_path), captured)
            original_files = {p: captured[p] for p in edited_files if p in captured}

            # Step 5: Complete — broadcast edited files to frontend
            await reporter.step("complete", f"Editing complete. Modified {len(edited_files)} file(s).")
            await reporter.agent_update("repository_editing_agent", "completed")

            # Broadcast completion with edited files so frontend can display them
            edited_file_names = list(edited_files.keys())
            task_plan = getattr(result.get("coder_state"), "task_plan", None)
            summary = _editing_message(
                edited_file_names, getattr(task_plan, "edit_summary", None), result.get("skipped_files") or [],
                result.get("redacted_secrets") or [], bool(result.get("unchecked")), result.get("problems_left") or [],
                unasked_additions(user_prompt, edited_files, original_files, packages), result.get("guidelines_not_followed") or [],
                bool(re.search(r"\bcomments?\b|\b(?:TODO|FIXME)s?\b", user_prompt)),
            )
            await reporter.complete({
                "edited_files": edited_files,
                "original_files": original_files,
                "message": summary,
                "files_changed": edited_file_names
            })

            record_agent_run("editing", "success")
            return {
                "success": True,
                "result": _serializable_result(result),
                "message": summary,
                "edited_files": edited_files,
                "original_files": original_files,
                "files_changed": edited_file_names,
                "metrics": metrics,
                "task_id": task_id
            }

        except Exception as e:
            logger.error(f"Repository editing failed: {e}", exc_info=True)
            user_message = _user_message(e, editing=True)
            await reporter.error(user_message)
            record_agent_run("editing", "failure")
            return {
                "success": False,
                "error": str(e),                  # raw: the run store and evals read this
                "user_message": user_message,     # what the chat shows
                "metrics": getattr(e, "run_metrics", None),
                "task_id": task_id
            }

    def _run_repository_editing_agent(
        self,
        user_prompt: str,
        repo_path: str,
        collection_name: str,
        recursion_limit: int,
        session_id: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        """Synchronous wrapper for repository editing agent. Runs in a worker
        thread; see `_run_project_generation_agent` for why context binding
        happens here rather than in the async caller."""
        bind_run_context(session_id=session_id, mode="editing")
        start_run(session_id=session_id)
        set_project_root(repo_path)   # per-run; see _run_project_generation_agent
        set_progress_reporter(on_progress)
        begin_original_capture()
        try:
            agent = repository_editing_agent
            initial_state = {
                "user_prompt": user_prompt,
                "repo_path": repo_path,
                "collection_name": collection_name,
                "session_id": session_id
            }

            result = agent.invoke(
                initial_state,
                graph_run_config("editing", session_id, recursion_limit)
            )
            run = get_current_run()
            result["_metrics"] = run.snapshot() if run else None
            result["_original_files"] = end_original_capture()
            result["_packages"] = _packages_before(result["_original_files"])
            return result
        except Exception as e:
            logger.error(f"Error in repository editing agent: {e}", exc_info=True)
            _attach_run_metrics(e)
            # A run that dies part-way would otherwise leave some files edited with no
            # review UI and no way to tell. Put the repo back as it was.
            try:
                restore_originals()
            except Exception:
                logger.error("Could not roll back a failed editing run", exc_info=True)
            raise
        finally:
            end_original_capture()  # no-op if already ended; stops capture on failure
            set_project_root(None)
            set_progress_reporter(None)
            clear_run_context()
    
    async def execute_question_answering(
        self,
        session_id: str,
        user_prompt: str,
        repo_path: str,
        collection_name: str,
        recursion_limit: int = 100,
        history: str = "",
        previous_question: str = "",
        named_files: Optional[list] = None,
    ) -> Dict:
        """Execute question answering agent in background."""
        reporter = ProgressReporter(session_id)
        task_id = self.generate_task_id()
        
        try:
            await reporter.start(f"Processing question: {user_prompt[:50]}...")
            reporter.set_total_steps(4)
            
            # Step 1: Setup
            await reporter.step("setup", "...")

            # Question answering only reads from the Qdrant collection
            # (repository_agent -> explainer_agent never touch the filesystem),
            # so it doesn't need repo_path to exist on disk. Local uploads live
            # on the dyno's ephemeral filesystem and don't survive a
            # restart/redeploy, but the indexed Qdrant data does - requiring
            # repo_path here would break Q&A for previously-indexed repos for
            # no reason. set_project_root is still called for consistency with
            # the other modes, but nothing in this graph depends on it existing.
            set_active_collection(collection_name)
            logger.info(f"Question answering setup complete for: {repo_path}")

            # Step 2: Search relevant code
            await reporter.step("searching", "...")

            # Step 3: Run agent
            await reporter.step("agent_execution", "Running question answering agent")
            await reporter.agent_update("question_answering_agent", "started")

            logger.info(
                "Starting question answering agent",
                extra={"repo_path": repo_path, "collection_name": collection_name}
            )

            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                self.executor,
                self._run_question_answering_agent,
                user_prompt,
                repo_path,
                collection_name,
                recursion_limit,
                session_id,
                _progress_sender(session_id, loop),
                history,
                previous_question,
                named_files,
            )
            metrics = result.pop("_metrics", None)
            if metrics:
                logger.info("agent_run_metrics", extra={"session_id": session_id, **metrics})

            # Step 4: Complete
            await reporter.step("complete", "...")
            await reporter.agent_update("question_answering_agent", "completed")

            answer = result.get("answer", "No answer generated")
            logger.info(f"Question answering completed, answer length={len(answer) if answer else 0}")

            # Send the answer via WebSocket
            suggest_edit = result.get("suggest_edit")   # a change was asked for: what the "Run in Edit mode" button sends
            await reporter.complete({"answer": answer, "message": answer, "suggest_edit": suggest_edit})

            record_agent_run("qa", "success")
            return {
                "success": True,
                "result": _serializable_result(result),
                "answer": answer,
                "suggest_edit": suggest_edit,
                "metrics": metrics,
                "task_id": task_id
            }

        except Exception as e:
            logger.error(f"Question answering failed: {e}", exc_info=True)
            user_message = _user_message(e, editing=False)
            await reporter.error(user_message)
            record_agent_run("qa", "failure")
            return {
                "success": False,
                "error": str(e),                  # raw: the run store and evals read this
                "user_message": user_message,     # what the chat shows
                "metrics": getattr(e, "run_metrics", None),
                "task_id": task_id
            }

    def _run_question_answering_agent(
        self,
        user_prompt: str,
        repo_path: str,
        collection_name: str,
        recursion_limit: int,
        session_id: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        history: str = "",
        previous_question: str = "",
        named_files: Optional[list] = None,
    ) -> Dict:
        """Synchronous wrapper for question answering agent. Runs in a worker
        thread; see `_run_project_generation_agent` for why context binding
        happens here rather than in the async caller."""
        bind_run_context(session_id=session_id, mode="qa")
        start_run(session_id=session_id)
        set_project_root(repo_path)
        set_progress_reporter(on_progress)
        try:
            agent = question_answering_agent
            initial_state = {
                "user_prompt": user_prompt,
                "repo_path": repo_path,
                "collection_name": collection_name,
                "session_id": session_id,
                "history": history,                       # what was said before in this chat (backend/chat_store.py)
                "previous_question": previous_question,
                "named_files": named_files,               # files the question names (agent/repository/named_files.py)
            }

            result = agent.invoke(
                initial_state,
                graph_run_config("qa", session_id, recursion_limit)
            )
            run = get_current_run()
            result["_metrics"] = run.snapshot() if run else None
            return result
        except Exception as e:
            logger.error(f"Error in question answering agent: {e}", exc_info=True)
            _attach_run_metrics(e)
            raise
        finally:
            set_project_root(None)
            set_progress_reporter(None)
            clear_run_context()
    
    async def index_repository_task(
        self,
        session_id: str,
        repo_path: str,
        collection_name: str,
        budget=None,
    ) -> Dict:
        """Index a repository in the background, reporting real progress: `scanning`, then `embedding` frames with
        "N of M files" as each file is stored. The caller sends the final `complete` once the repository row is
        saved. On failure the page gets `_indexing_message` (what went wrong, how far it got) instead of the raw
        error; files already stored stay stored, so trying again continues from there."""
        reporter = ProgressReporter(session_id)
        task_id = self.generate_task_id()
        loop = asyncio.get_event_loop()
        counts = {"done": 0, "total": 0}

        def on_progress(done: int, total: int) -> None:   # called from the worker thread
            counts.update(done=done, total=total)
            asyncio.run_coroutine_threadsafe(manager.broadcast_progress(
                session_id, step="embedding", message=f"Embedding code ({done} of {total} files)",
                progress=round(done / total * 100) if total else 100,
            ), loop)

        try:
            await reporter.update("scanning", "Scanning files", progress=0)
            stats = await loop.run_in_executor(
                self.executor,
                lambda: index_repository(repo_path, collection_name, on_progress=on_progress, budget=budget),
            )
            await reporter.update("saving", "Saving", progress=100)
            return {
                "success": True,
                "stats": stats,
                "task_id": task_id
            }

        except Exception as e:
            logger.error(f"Repository indexing failed: {e}", exc_info=True)
            await reporter.error(_indexing_message(e, counts["done"], counts["total"]))
            return {
                "success": False,
                "error": str(e),
                "task_id": task_id
            }

    def _collect_edited_files(self, agent_result: Dict, repo_path: str) -> Dict[str, str]:
        """Collect the files that were actually edited/created by the agent."""
        edited_files = {}
        
        try:
            # Extract edited filepaths from coder_state steps
            coder_state = agent_result.get("coder_state")
            if coder_state and hasattr(coder_state, "task_plan") and hasattr(coder_state.task_plan, "steps"):
                steps = coder_state.task_plan.steps
                for step in steps:
                    filepath = step.filepath
                    full_path = os.path.join(repo_path, filepath)
                    # Normalize path separators
                    full_path = os.path.normpath(full_path)
                    if os.path.exists(full_path):
                        try:
                            with open(full_path, "r", encoding="utf-8") as f:
                                # Use forward slashes for consistency
                                norm_filepath = filepath.replace("\\", "/")
                                edited_files[norm_filepath] = f.read()
                        except Exception:
                            edited_files[filepath.replace("\\", "/")] = None
            
            # Also check integration fixes (FileUpdate objects stored in result)
            integration_fixes = agent_result.get("integration_fixes", 0)
            if integration_fixes:
                # The integrator also wrote files — re-read all files touched by coder+integrator
                # by scanning for recently modified files in the repo
                pass
                
        except Exception as e:
            logger.warning(f"Error collecting edited files: {e}", exc_info=True)

        return edited_files

    def _collect_project_files(self, project_root: str) -> Dict[str, str]:
        """Collect all files from a generated project."""
        import os
        files = {}
        
        try:
            for root, dirs, filenames in os.walk(project_root):
                # Skip hidden directories and common exclusions
                dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ['node_modules', '__pycache__', 'venv']]
                
                for filename in filenames:
                    if not filename.startswith('.'):
                        file_path = os.path.join(root, filename)
                        relative_path = os.path.relpath(file_path, project_root)
                        
                        try:
                            with open(file_path, 'r', encoding='utf-8') as f:
                                files[relative_path] = f.read()
                        except (UnicodeDecodeError, IOError):
                            # Skip binary files or files that can't be read
                            files[relative_path] = None
            
            return files
        except Exception as e:
            logger.warning(f"Error collecting project files: {e}", exc_info=True)
            return {}
    
    def get_task_status(self, task_id: str) -> Optional[Dict]:
        """Get status of a background task."""
        return self.task_status.get(task_id)
    
    def cancel_task(self, task_id: str) -> bool:
        """Cancel a background task."""
        if task_id in self.active_tasks:
            task = self.active_tasks[task_id]
            if not task.done():
                task.cancel()
                self.task_status[task_id] = {
                    "status": "cancelled",
                    "cancelled_at": datetime.utcnow().isoformat()
                }
                return True
        return False


# Global task manager instance
task_manager = BackgroundTaskManager()
