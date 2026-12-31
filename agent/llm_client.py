import os
import time
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional, Type, TypeVar
from groq import DefaultHttpxClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_groq import ChatGroq
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_nvidia_ai_endpoints import ChatNVIDIA
from pydantic import BaseModel
from dotenv import load_dotenv
load_dotenv()

from agent.observability import record_call, record_retry, get_current_run, get_langfuse_handler
from agent.prompts import SplitPrompt, fenced
from agent.rate_limit import call_with_rate_limit_backoff, classify_rate_limit, is_too_large, is_unavailable
from agent.usage import read_groq_headers

logger = logging.getLogger(__name__)


def patch_google_genai_retries():
    try:
        import google.genai.client
        from google.genai import types
        
        # Avoid patching multiple times
        if getattr(google.genai.client.Client, "_retries_patched", False):
            return
            
        original_init = google.genai.client.Client.__init__
        
        def new_init(self, *args, **kwargs):
            http_options = kwargs.get("http_options")
            if http_options is None:
                http_options = types.HttpOptions()
            
            if isinstance(http_options, dict):
                retry_options = http_options.get("retry_options")
                if retry_options is None:
                    http_options["retry_options"] = types.HttpRetryOptions(attempts=1)
                elif isinstance(retry_options, dict):
                    retry_options["attempts"] = 1
                else:
                    retry_options.attempts = 1
            else:
                if http_options.retry_options is None:
                    http_options.retry_options = types.HttpRetryOptions(attempts=1)
                elif isinstance(http_options.retry_options, dict):
                    http_options.retry_options["attempts"] = 1
                else:
                    http_options.retry_options.attempts = 1
                
            kwargs["http_options"] = http_options
            original_init(self, *args, **kwargs)
            
        google.genai.client.Client.__init__ = new_init
        google.genai.client.Client._retries_patched = True
    except Exception as e:
        logger.warning(f"Failed to patch google-genai client retries: {e}")

# Apply global patch to disable google-genai SDK internal retries
patch_google_genai_retries()


#################################### MODELS ################################

# Configure LLM provider based on environment variable
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").lower()

if LLM_PROVIDER == "nvidia":
    nvidia_api_key = os.getenv("NVIDIA_API_KEY")
    if not nvidia_api_key:
        raise ValueError("NVIDIA_API_KEY environment variable is required when LM_PROVIDER=nvidia")

    MODEL_NAME = "nvidia/nemotron-3.5-lightning-30b-a3b"
    # Nemotron 3.5 Lightning 30B — NVIDIA's own model, active on NIM.
    # thinking/reasoning is intentionally OFF: this app uses json_schema structured
    # output (with_structured_output) which requires strict schema-compliant responses.
    # Enabling thinking causes ForgivingPydanticOutputParser to loop endlessly.
    llm = ChatNVIDIA(
        model=MODEL_NAME,
        api_key=nvidia_api_key,
        temperature=0,
        top_p=0.95,
        max_tokens=4096,
        timeout=120,
    )
elif LLM_PROVIDER == "groq":
    MODEL_NAME = "openai/gpt-oss-120b"
    # The hook keeps the request quota Groq reports on every reply, for the admin page.
    llm = ChatGroq(model=MODEL_NAME, temperature=0,
                   http_client=DefaultHttpxClient(event_hooks={"response": [read_groq_headers]}))
elif LLM_PROVIDER == "gemini":
    MODEL_NAME = "gemini-2.5-flash"
    llm = ChatGoogleGenerativeAI(model=MODEL_NAME, temperature=0, max_retries=0)
else:
    raise ValueError(f"Unknown LLM provider: {LLM_PROVIDER}. Supported providers: gemini, groq, nvidia")

# ChatNVIDIA.with_structured_output() unconditionally raises NotImplementedError
# for include_raw=True (see langchain_nvidia_ai_endpoints/chat_models.py), so it
# can't use the include_raw path structured_invoke() relies on to recover
# usage_metadata. Structured output still works for it, just without token/cost
# capture for that call.
SUPPORTS_INCLUDE_RAW = LLM_PROVIDER != "nvidia"



T = TypeVar("T", bound=BaseModel)

MIN_INTERVAL_SEC = float(os.getenv("LLM_MIN_INTERVAL_SEC", "2.1"))
MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "5"))
MAX_CONTENT_CHARS = int(os.getenv("LLM_MAX_CONTENT_CHARS", "10000"))
# Rate limits (429) are waited out, separately from the retries above for malformed output.
RATE_LIMIT_RETRIES = int(os.getenv("LLM_RATE_LIMIT_RETRIES", "3"))
RATE_LIMIT_MAX_WAIT_SEC = float(os.getenv("LLM_RATE_LIMIT_MAX_WAIT_SEC", "60"))

# The backup: Gemini takes over when Groq refuses a request (too large, or the day's limit is used up) or is down.
# Free tier: 500 requests a day, 15 a minute, and requests far larger than Groq's 8,000 tokens a minute.
BACKUP_MODEL = os.getenv("LLM_BACKUP_MODEL", "gemini-3.5-flash-lite")          # "off" for none
BACKUP_MIN_INTERVAL_SEC = float(os.getenv("LLM_BACKUP_MIN_INTERVAL_SEC", "4.2"))
BACKUP_BUSY_WAITS_SEC = (4, 10, 20, 40)                                        # it often answers "503 high demand"
MAX_PRIMARY_PROMPT_TOKENS = int(os.getenv("LLM_MAX_PRIMARY_PROMPT_TOKENS", "7000"))
MAX_PRIMARY_REST_SEC = 3600


@dataclass(frozen=True)
class _Model:
    llm: Any
    name: str
    provider: str
    include_raw: bool
    throttle: Callable[..., None]


lock = threading.Lock()
last_call_at = 0.0
call_count = 0


def _is_rate_limit_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(
        token in msg
        for token in ("429", "rate limit", "resource exhausted", "too many requests", "quota exceeded")
    )


def _with_rate_limit_backoff(call, agent: Optional[str] = None):
    """Run `call()`, waiting out provider rate limits (see `agent.rate_limit`). Without this a Groq
    tokens-per-minute 429 that clears in 4 seconds failed the whole generation. Waits happen in the
    background-task thread, not the HTTP request."""
    return call_with_rate_limit_backoff(
        call, retries=RATE_LIMIT_RETRIES, max_wait=RATE_LIMIT_MAX_WAIT_SEC, label=f"{LLM_PROVIDER.upper()} {agent or 'llm'}"
    )


def _throttle(extra_wait: float = 0.0) -> None:
    global last_call_at, call_count
    with lock:
        now = time.monotonic()
        wait = MIN_INTERVAL_SEC - (now - last_call_at) + extra_wait
        if wait > 0:
            time.sleep(wait)
        last_call_at = time.monotonic()
        call_count += 1


_backup_llm = None
_backup_lock = threading.Lock()
_backup_last_call = 0.0
_primary_rests_until = 0.0      # after the day's limit: no point asking Groq again before this (time.monotonic)


def _throttle_backup(extra_wait: float = 0.0) -> None:
    global _backup_last_call
    with _backup_lock:
        wait = BACKUP_MIN_INTERVAL_SEC - (time.monotonic() - _backup_last_call)
        if wait > 0:
            time.sleep(wait)
        _backup_last_call = time.monotonic()


def _primary() -> _Model:
    return _Model(llm, MODEL_NAME, LLM_PROVIDER, SUPPORTS_INCLUDE_RAW, lambda extra_wait=0.0: _throttle(extra_wait=extra_wait))


def _backup() -> Optional[_Model]:
    """The backup model, or None if there is none. Only Groq has one: it is the provider with the small limits."""
    global _backup_llm
    if LLM_PROVIDER != "groq" or BACKUP_MODEL.lower() == "off" or not os.getenv("GOOGLE_API_KEY"):
        return None
    if _backup_llm is None:
        _backup_llm = ChatGoogleGenerativeAI(model=BACKUP_MODEL, temperature=0, max_retries=0)
    return _Model(_backup_llm, BACKUP_MODEL, "gemini", True, _throttle_backup)


def _tokens(text: str) -> int:
    tokenizer = _get_tokenizer()
    return len(tokenizer.encode(text).ids) if tokenizer else len(text) // 4


def _with_backup(prompt: str, ask: Callable[[_Model], T], agent: Optional[str]) -> T:
    """Ask Groq, or the backup when Groq can't take this request, or the model keeps calling tools that don't exist.
    If both fail, the error is Groq's."""
    global _primary_rests_until
    backup = _backup()
    if backup is None:
        return ask(_primary())
    refusal = None
    if time.monotonic() >= _primary_rests_until and _tokens(prompt) <= MAX_PRIMARY_PROMPT_TOKENS:
        try:
            return ask(_primary())
        except Exception as e:
            kind, wait = classify_rate_limit(e)
            if kind == "other" and not is_too_large(e) and not is_unavailable(e) and not _called_a_tool(e):
                raise
            if kind == "daily" and not is_too_large(e):
                _primary_rests_until = time.monotonic() + min(wait or 600, MAX_PRIMARY_REST_SEC)
            refusal = e
    logger.warning(f"{agent or 'llm'}: using the backup {backup.name} ({str(refusal)[:160] if refusal else 'too large for the main model, or its daily limit is used up'})")
    try:
        return ask(backup)
    except Exception as e:
        if refusal is None:
            raise
        logger.error(f"{agent or 'llm'}: the backup failed too: {str(e)[:300]}")
        raise refusal from e


_tokenizer = None
_tokenizer_load_failed = False
_TRUNCATION_SUFFIX = "\n\n... [truncated to stay within token limits] ..."


def _get_tokenizer():
    """Lazily load a BPE tokenizer to budget truncation on real tokens instead
    of raw characters. Falls back to `None` (char-based truncation) if it
    can't be loaded, e.g. no network access to fetch the tokenizer file."""
    global _tokenizer, _tokenizer_load_failed
    if _tokenizer is not None or _tokenizer_load_failed:
        return _tokenizer
    try:
        from tokenizers import Tokenizer
        # The production image ships the file (Dockerfile sets TOKENIZER_FILE), so no download at runtime.
        local = os.getenv("TOKENIZER_FILE")
        _tokenizer = Tokenizer.from_file(local) if local and os.path.isfile(local) else Tokenizer.from_pretrained("gpt2")
    except Exception as e:
        _tokenizer_load_failed = True
        logger.warning(f"Falling back to char-based truncation, tokenizer load failed: {e}")
    return _tokenizer


def truncate_for_context(text: str, max_chars: int = MAX_CONTENT_CHARS) -> str:
    """Truncate text to stay within a token budget approximated from `max_chars`
    (~4 chars/token), so multi-byte/dense code isn't over- or under-truncated
    relative to a plain character cutoff."""
    tokenizer = _get_tokenizer()
    if tokenizer is None:
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + _TRUNCATION_SUFFIX

    max_tokens = max(1, max_chars // 4)
    encoding = tokenizer.encode(text)
    if len(encoding.ids) <= max_tokens:
        return text
    return tokenizer.decode(encoding.ids[:max_tokens]) + _TRUNCATION_SUFFIX


def get_stats() -> dict:
    stats = {
        "api_calls": call_count,
        "min_interval_sec": MIN_INTERVAL_SEC,
        "provider": LLM_PROVIDER,
        "model": MODEL_NAME,
    }
    run = get_current_run()
    if run is not None:
        stats["current_run"] = run.snapshot()
    return stats




# Built once at import time, same as `llm` above. Only non-None once
# LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY are set in the environment.
_langfuse_handler = get_langfuse_handler()


def _trace_config(run_name: str, agent: Optional[str], session_id: Optional[str]) -> dict:
    """Build a LangChain `config=` dict so runs show up in LangSmith (when
    LANGSMITH_TRACING_V2/LANGSMITH_TRACING is enabled) tagged by agent and
    correlated to a session, and — if configured — in Langfuse at the same
    time via an explicit callback. The two tracers are independent and don't
    conflict; both can be active simultaneously for side-by-side comparison."""
    tags = [LLM_PROVIDER]
    if agent:
        tags.append(agent)

    metadata = {"provider": LLM_PROVIDER, "model": MODEL_NAME}
    if session_id:
        metadata["session_id"] = session_id

    config = {"run_name": run_name, "tags": tags, "metadata": metadata}

    if _langfuse_handler is not None:
        config["callbacks"] = [_langfuse_handler]
        # Reserved Langfuse metadata keys that map to first-class trace fields
        # (https://langfuse.com/integrations/frameworks/langchain).
        metadata["langfuse_tags"] = tags
        if session_id:
            metadata["langfuse_session_id"] = session_id

    return config


def graph_run_config(mode: str, session_id: Optional[str], recursion_limit: int) -> dict:
    """`config=` for a whole-graph `.invoke()`.

    `_trace_config` is only applied to individual LLM calls, so without this the
    root LangSmith run had no tags/session and Langfuse recorded every node as
    its own root trace with an empty session id. Passing it at graph level gives
    one trace per run - named `<mode>_run`, tagged and session-grouped - with
    the nodes nested under it (verified: node `@observe` spans don't duplicate).
    """
    return {**_trace_config(f"{mode}_run", mode, session_id), "recursion_limit": recursion_limit}


def _called_a_tool(error: BaseException) -> bool:
    """Groq refuses a reply that calls a tool when there are none. The model does it to read more of a repository: the files
    look like something a tool returned (see `_messages`), and it knows such tools from its training."""
    return "tool_use_failed" in str(error) or "called a tool" in str(error)


NOTHING_MORE = "Nothing more can be read or searched: the files above are all there is. Answer from them now, and say so if something is missing."


def _messages(prompt: str, provider: str, nothing_more: bool = False):
    """What is sent for a prompt. One that holds repository text goes out as separate messages, so that a note planted in a file
    can't speak as the user (see SplitPrompt in agent/prompts.py). A plain string stays one message."""
    if not isinstance(prompt, SplitPrompt):
        return prompt
    if provider != "groq":
        # Gemini refuses a tool call it didn't make itself, so the files stay in the user's message, before the request
        return [SystemMessage(prompt.rules), HumanMessage(f"{fenced(prompt.files)}\n\n{prompt.request}")]
    # After "read_repository" the model often goes on to call other tools, to read more: for 3 of 3 questions on a larger repository, and
    # 1 of 3 with the other wording. For edits that wording let one more attack through (2026-12-31), so only questions have it.
    name, first = ("attached_files", "These are all the files there are.\n") if prompt.all_files else ("read_repository", "")
    return [SystemMessage(prompt.rules), HumanMessage(prompt.request),
            AIMessage("", tool_calls=[{"id": "files", "name": name, "args": {}}]),
            ToolMessage(f"{first}{prompt.files}", tool_call_id="files"),
            *([AIMessage("", tool_calls=[{"id": "more", "name": name, "args": {}}]),
               ToolMessage(NOTHING_MORE, tool_call_id="more")] if nothing_more else [])]


def _send(model: _Model, runnable, prompt: str, config: dict, agent: Optional[str]):
    """One request, waiting out rate limits, and for the backup also its "high demand" replies. Returns (reply, ms)."""
    start = 0.0

    def _call():
        nonlocal start
        start = time.monotonic()            # restarted per attempt so rate-limit waits don't inflate latency
        try:
            return runnable.invoke(_messages(prompt, model.provider), config=config)
        except Exception as e:
            if not (_called_a_tool(e) and isinstance(prompt, SplitPrompt)):
                raise
            logger.warning(f"{agent or 'llm'}: the model called a tool that doesn't exist; asking once more")
            record_retry(agent=agent)
        model.throttle()
        start = time.monotonic()
        return runnable.invoke(_messages(prompt, model.provider, nothing_more=True), config=config)

    for busy_wait in (*(BACKUP_BUSY_WAITS_SEC if model.provider != LLM_PROVIDER else ()), None):
        try:
            return _with_rate_limit_backoff(_call, agent), (time.monotonic() - start) * 1000
        except Exception as e:
            if busy_wait is None or not is_unavailable(e):
                raise
            logger.warning(f"{agent or 'llm'}: {model.name} is busy; trying again in {busy_wait}s")
            time.sleep(busy_wait)


def _attempts(model: _Model, agent: Optional[str], attempt_once: Callable[[], T]) -> T:
    """Run `attempt_once` until it gives a usable reply, up to MAX_RETRIES times. Limits are raised at once."""
    for attempt in range(MAX_RETRIES):
        model.throttle(extra_wait=attempt * MIN_INTERVAL_SEC)
        try:
            return attempt_once()
        except Exception as e:
            if _is_rate_limit_error(e) or is_too_large(e):
                logger.error(f"{model.provider.upper()} Rate Limit / Resource Exhausted (429) hit: {e}")
                raise
            if _called_a_tool(e):
                raise                       # it was told already (`_send`), and the same request gets the same reply
            record_retry(agent=agent)
            if attempt == MAX_RETRIES - 1 or (model.provider != LLM_PROVIDER and is_unavailable(e)):
                raise
    raise RuntimeError("LLM call failed after retries")


def structured_invoke(
    schema: Type[T],
    prompt: str,
    *,
    agent: Optional[str] = None,
    session_id: Optional[str] = None,
) -> T:
    """One throttled LLM call with Groq-compatible json_schema output.

    `agent`/`session_id` tag the LangSmith trace and the token/cost/latency
    metrics recorded for this call (see `agent.observability`).
    """
    config = _trace_config(agent or schema.__name__, agent, session_id)

    def ask(model: _Model) -> T:
        if model.include_raw:
            runnable = model.llm.with_structured_output(schema, method="json_schema", include_raw=True)
        else:
            runnable = model.llm.with_structured_output(schema, method="json_schema")

        def once() -> T:
            output, latency_ms = _send(model, runnable, prompt, config, agent)
            raw = output.get("raw") if isinstance(output, dict) else None
            parsed = output.get("parsed") if isinstance(output, dict) else output
            parsing_error = output.get("parsing_error") if isinstance(output, dict) else None

            usage = getattr(raw, "usage_metadata", None) if raw is not None else None
            record_call(model.name, model.provider, usage, latency_ms, agent=agent)

            if parsing_error is not None or parsed is None:
                raise ValueError(f"Structured output parsing failed for {schema.__name__}: {parsing_error}")
            return parsed

        return _attempts(model, agent, once)

    return _with_backup(prompt, ask, agent)


def simple_invoke(prompt: str, *, agent: Optional[str] = None, session_id: Optional[str] = None) -> str:
    """One throttled LLM call that returns plain text (no structured output)."""
    config = _trace_config(agent or "simple_invoke", agent, session_id)

    def ask(model: _Model) -> str:
        def once() -> str:
            result, latency_ms = _send(model, model.llm, prompt, config, agent)
            if result is None:
                raise ValueError("LLM returned None")
            record_call(model.name, model.provider, getattr(result, "usage_metadata", None), latency_ms, agent=agent)
            # Gemini may send text as a list of parts
            content = result.content
            return content if isinstance(content, str) else "".join(p if isinstance(p, str) else p.get("text", "") for p in content)

        return _attempts(model, agent, once)

    return _with_backup(prompt, ask, agent)
