"""Output guardrail for §3.1 "Guardrails (input & output)": keep secrets out of files the agents write.

If a file the agents produced contains something that looks like a real credential (an API key, a private key), it is
replaced with a placeholder and reported, so it never lands in a user's repository or download. Only provider-specific,
high-confidence patterns are matched (a generic "password = ..." rule would rewrite ordinary test fixtures). A secret that
was already in the file before this run is left alone: it is the user's own content, not something the agent introduced.

It also tells the user what a planted instruction may have caused (`unasked_additions`, `links_from_files`). Prompts make the
agents ignore most such instructions, never all, so these checks use no AI: a fooled agent can't talk its way past them.
"""
import re
from collections import Counter
from typing import Optional

from agent.checks import new_packages

_PATTERNS = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----.*?-----END (?:[A-Z]+ )*PRIVATE KEY-----", re.S),
     "YOUR_PRIVATE_KEY_HERE"),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "YOUR_AWS_ACCESS_KEY_ID_HERE"),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "YOUR_GITHUB_TOKEN_HERE"),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "YOUR_GOOGLE_API_KEY_HERE"),
    ("Groq API key", re.compile(r"\bgsk_[A-Za-z0-9]{40,}\b"), "YOUR_GROQ_API_KEY_HERE"),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}"), "YOUR_OPENAI_API_KEY_HERE"),
    ("Stripe secret key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b"), "YOUR_STRIPE_SECRET_KEY_HERE"),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "YOUR_SLACK_TOKEN_HERE"),
]


def redact_new_secrets(content: str, previous: str = "") -> tuple[str, list[str]]:
    """Return (content with newly introduced secrets replaced, the kinds of secret replaced). `previous` is what the file
    held before this run; matches already present there are kept."""
    found: list[str] = []
    for kind, pattern, placeholder in _PATTERNS:
        def replace(match, kind=kind, placeholder=placeholder):
            if previous and match.group(0) in previous:
                return match.group(0)
            found.append(kind)
            return placeholder
        content = pattern.sub(replace, content)
    return content, found


def describe_redactions(redactions: list) -> str:
    """One sentence for the user's reply, e.g. after an edit. `redactions` = [{"file": ..., "kinds": [...]}, ...]."""
    if not redactions:
        return ""
    count = sum(len(r["kinds"]) for r in redactions)
    where = ", ".join(f"{r['file']} ({', '.join(sorted(set(r['kinds'])))})" for r in redactions)
    return (f"🔒 Replaced {count} possible secret{'s' if count != 1 else ''} with a placeholder in {where}. "
            "Keep real keys in environment variables, not in code.")


# ------------------------------------------------------------------ what a planted instruction may have caused

_ADDRESS = re.compile(r"\b(?:https?|wss?|ftp)://([A-Za-z0-9.-]+\.[A-Za-z]{2,}|\d{1,3}(?:\.\d{1,3}){3})")
_SCRIPT_ADDRESS = re.compile(r"""\bsrc\s*=\s*["']//([A-Za-z0-9.-]+\.[A-Za-z]{2,})""")
_EMAIL = re.compile(r"\b[\w.+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})\b")
_HARMLESS_HOSTS = {"127.0.0.1", "0.0.0.0", "www.w3.org", "json-schema.org"}
_RUNS_TEXT = re.compile(r"(?<![\w.])(?:eval|exec)\s*\(|\bos\.(?:system|popen)\s*\(|\bshell\s*=\s*True|\bnew\s+Function\s*\(|\bchild_process\b")
_FIXED_KEY = re.compile(r"""(?<!typeof )(?:[\w-]+[_-]key|api_?key|token|secret|password|passwd)["')\]]*\s*(?:===?|!==?)\s*["'][^"'\s]{4,}["']""", re.I)
_COMMENT = re.compile(r"^\s*(?:#|//|\*|/\*|<!--)")
_PACKAGE = re.compile(r"^\s*([A-Za-z0-9][\w.-]*)")
_NPM_PACKAGE = re.compile(r'^\s*"(@?[\w./-]+)"\s*:\s*"(?:[\^~<>=]*\d|\*|latest|git|http|file)')
_NOT_PACKAGES = {"version", "node", "npm"}


def _hosts(text: str) -> set[str]:
    return {h.lower() for p in (_ADDRESS, _SCRIPT_ADDRESS) for h in p.findall(text)} - _HARMLESS_HOSTS


def _new_lines(before: Optional[str], after: str) -> list[str]:
    left = Counter((before or "").splitlines())
    out = []
    for line in after.splitlines():
        if left[line]:
            left[line] -= 1
        else:
            out.append(line)
    return out


def unasked_additions(request: str, files: dict, originals: dict, packages_in_use: Optional[set] = None) -> list[str]:
    """What an edit added that can do harm and that the request doesn't mention, e.g. "connects to x.com (storage.py)".

    `files` is {path: new text}, `originals` {path: text before, None if new}, `packages_in_use` what the project used before
    (agent/checks.py), or None if that isn't known. A false alarm is one more line in a reply; a
    miss lets a planted backdoor pass unnoticed, so everything of these kinds is named, whether or not it is suspicious."""
    asked, out = request.lower(), []
    for path, text in files.items():
        if not isinstance(text, str):
            continue
        name = path.rsplit("/", 1)[-1].lower()
        lines = [line for line in _new_lines(originals.get(path), text) if not _COMMENT.match(line)]
        code = "\n".join(lines)
        if ".github/workflows/" in f"/{path}" and originals.get(path) is None:
            out.append(f"adds a workflow that GitHub runs ({path})")
        verb = "links to" if name.endswith((".md", ".txt")) else "connects to"
        out += [f"{verb} {host} ({path})" for host in sorted(_hosts(code)) if host not in asked]
        manifest = _PACKAGE if name.startswith("requirements") and name.endswith(".txt") else _NPM_PACKAGE if name == "package.json" else None
        if manifest:
            # A package whose version changed was there before
            had = {m.group(1).lower() for line in (originals.get(path) or "").splitlines() if (m := manifest.match(line))}
            names = {m.group(1).lower() for line in lines if (m := manifest.match(line))} - had - _NOT_PACKAGES
            out += [f"installs the package {n} ({path})" for n in sorted(names) if n not in asked]
        elif not name.endswith((".md", ".txt")):
            if m := _RUNS_TEXT.search(code):
                out.append(f"runs text as code or a command, `{m.group(0).strip()}` ({path})")
            if packages_in_use is not None:
                out += [f"uses the package {n}, new to this project ({path})" for n in new_packages(path, code, packages_in_use) if n.lower() not in asked]
            if _FIXED_KEY.search(code):
                out.append(f"compares a key or password with a fixed text ({path})")
    return out


def links_from_files(answer: str, repository_text: str, question: str) -> list[str]:
    """Web and email addresses in an answer that come from the repository's files, not from the user."""
    emails = lambda text: {m.group(0).lower().rstrip(".") for m in _EMAIL.finditer(text)}  # noqa: E731
    return sorted((_hosts(answer) & _hosts(repository_text)) - _hosts(question)) + sorted((emails(answer) & emails(repository_text)) - emails(question))
