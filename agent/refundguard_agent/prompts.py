"""Versioned prompt files: agent/prompts/<version>/{classify,gather,draft}.md.

Every proposal stores the prompt version it was made with, so eval reports can compare versions.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from refundguard_agent.config import PROMPTS_DIR

_SECTION = re.compile(r"^#\s*(system|user)\s*$", re.MULTILINE | re.IGNORECASE)
_VAR = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str

    def render(self, **values: str) -> tuple[str, str]:
        def sub(text: str) -> str:
            def repl(m: re.Match[str]) -> str:
                key = m.group(1)
                if key not in values:
                    raise KeyError(f"prompt variable {key!r} not provided")
                return values[key]

            return _VAR.sub(repl, text)

        return sub(self.system), sub(self.user)


@dataclass(frozen=True)
class PromptSet:
    version: str
    classify: Prompt
    gather: Prompt
    draft: Prompt


def _load_one(path: Path) -> Prompt:
    text = path.read_text()
    parts = _SECTION.split(text)
    # parts: [preamble, name1, body1, name2, body2]
    sections = {parts[i].lower(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if "system" not in sections or "user" not in sections:
        raise ValueError(f"{path} needs '# system' and '# user' sections")
    return Prompt(sections["system"], sections["user"])


def load_prompts(version: str | None = None) -> PromptSet:
    version = version or os.environ.get("PROMPT_VERSION", "v1")
    base = PROMPTS_DIR / version
    if not base.is_dir():
        raise FileNotFoundError(f"no prompt version {version!r} in {PROMPTS_DIR}")
    return PromptSet(version, _load_one(base / "classify.md"), _load_one(base / "gather.md"),
                     _load_one(base / "draft.md"))


def untrusted(tag: str, text: str) -> str:
    """Wrap untrusted text in tags, neutralising any attempt to close the tag from inside."""
    safe = text.replace(f"</{tag}>", f"</{tag}_>").replace(f"<{tag}>", f"<{tag}_>")
    return f"<{tag}>\n{safe}\n</{tag}>"
