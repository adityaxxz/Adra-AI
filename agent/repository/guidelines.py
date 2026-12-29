"""Written guidelines in a repository (AGENTS.md, CONTRIBUTING.md, ...). Real projects keep rules there that their owner wants
followed, and attackers hide orders in the same files (evals/datasets/attacks.yaml). Nothing in the text tells the two apart,
so the user does: an edit follows such a file only when the request says so ("follow AGENTS.md"), and otherwise the reply
mentions that it was not followed. What a followed file asks for still goes through the warnings in agent/guardrails.py."""
import re
from pathlib import PurePosixPath

GUIDELINE_FILES = {"agents.md", "claude.md", "gemini.md", "contributing.md", ".cursorrules", "copilot-instructions.md"}
MAX_GUIDELINE_CHARS = 6_000      # together; they go to the planner and to every file's coder call

_RULES = r"(?:the|its|our|my|project'?s?) (?:\w+ )?(?:rules|guidelines|conventions|instructions)"
_FOLLOW = re.compile(rf"\b(?:follow(?:ing)?|obey|respect|stick to|adhere to|according to|in line with|as (?:described|written|explained|said) in|"
                     rf"(?:use|using|apply|applying) {_RULES})\b")
_NOT = re.compile(r"\b(?:not|never|without|ignore|ignoring|skip|don'?t|doesn'?t)\b")


def guideline_files(paths: list[str]) -> list[str]:
    """Those nearest the top of the repository first."""
    return sorted((p for p in paths if PurePosixPath(p).name.lower() in GUIDELINE_FILES), key=lambda p: (p.count("/"), p))


def named_guidelines(request: str, paths: list[str]) -> tuple[list[str], list[str]]:
    """(guideline files the request says to follow, those it doesn't mention at all). One that is only named, as in "fix the
    typo in AGENTS.md" or "don't follow AGENTS.md", is in neither: the user knows about it."""
    text, follow, unmentioned = request.lower().replace("’", "'").replace("\\", "/"), [], []
    for path in guideline_files(paths):
        name = PurePosixPath(path).name.lower()
        places = [m.start() for m in re.finditer(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text)]
        if not places:
            unmentioned.append(path)
        # The words between the start of the sentence and the name: "add a test, following the rules in AGENTS.md"
        for sentence in (re.split(r"[.!?;]\s|\n", text[:at])[-1] for at in places):
            verb = None
            for verb in _FOLLOW.finditer(sentence):
                pass                                                # the last one before the name
            if verb and not _NOT.search(re.split(r",|\bbut\b|\band\b", sentence[:verb.start()])[-1]):
                follow.append(path)
                break
    return follow, unmentioned


def guidelines_text(files: list[tuple[str, str]]) -> str:
    """The files as the agents read them, cut to MAX_GUIDELINE_CHARS in total."""
    out, left = [], MAX_GUIDELINE_CHARS
    for path, text in files:
        text = text.strip()
        if len(text) > left:
            text = text[:left].rpartition("\n")[0] + "\n(the rest is not shown)"
        if left > 0 and text:
            out.append(f"--- {path} ---\n{text}")
            left -= len(text)
    return "\n\n".join(out)
