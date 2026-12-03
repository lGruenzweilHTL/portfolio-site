"""Loads and validates /content (YAML) at startup.

Two files make up the content bundle:
  - resume.yaml                : structured facts (personal, projects, etc.)
  - chatbot_personality.yaml   : chatbot voice + system prompt template

Validation is intentionally kept close to the data.

Reload: call load_content() again. Used by /webhook/deploy after a git pull.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import settings

log = logging.getLogger(__name__)


# --- Required structure (cheap schema check) ---------------------------------

REQUIRED_RESUME_KEYS = {
    "personal",
    "education",
    "projects",
    "skills",
    "beyond_code",
    "elevator_pitch",
}

REQUIRED_PERSONAL_KEYS = {
    "name",
    "title",
    "location",
    "email_personal",
    "email_school",
    "github",
    "github_url",
    "status",
}

REQUIRED_SKILLS_KEYS = {"languages", "tools_and_infra"}

class ContentError(ValueError):
    """Raised when /content is missing required keys or has wrong types."""


@dataclass
class Content:
    resume: dict[str, Any]
    persona: dict[str, Any]
    system_prompt_template: str

    @property
    def chatbot_system_prompt(self) -> str:
        """Render the system prompt with the current resume data.

        Simple placeholder replacement; deliberately not Jinja2 to keep this
        file dependency-light and the template legible in plain text.
        """
        tpl = self.system_prompt_template
        out = tpl
        # Personal
        p = self.resume["personal"]
        for key, val in p.items():
            out = out.replace("{{ resume.personal." + key + " }}", str(val))

        # Elevator pitch
        out = out.replace("{{ resume.elevator_pitch }}", self.resume["elevator_pitch"].strip())

        # Education
        edu_lines = []
        for ed in self.resume["education"]:
            line = f"- {ed.get('school', '?')}, {ed.get('location', '?')}"
            when = _date_range(ed)
            if when:
                line += f" ({when})"
            if ed.get("notes"):
                line += f" — {ed['notes']}"
            edu_lines.append(line)
        # Find the {% for ed ... %} {% endfor %} block and substitute.
        out = _render_simple_for(out, "ed in resume.education", edu_lines)

        # Experience
        exp_lines = []
        for ex in self.resume.get("experience") or []:
            line = f"- {ex.get('role', '?')} at {ex.get('org', '?')}"
            if ex.get("location"):
                line += f", {ex['location']}"
            when = _date_range(ex)
            if when:
                line += f" ({when})"
            summary = (ex.get("summary") or "").strip().replace("\n", " ")
            if summary:
                line += f": {summary}"
            for h in ex.get("highlights") or []:
                line += f"\n    - {h}"
            if ex.get("public_tags"):
                line += f"\n    Tags: {', '.join(ex['public_tags'])}"
            exp_lines.append(line)
        out = _render_simple_for(out, "ex in resume.experience", exp_lines)

        # Projects. Imported here: backend.projects imports this module.
        from .projects import github_source, slugify

        website = (self.resume["personal"].get("website") or "").rstrip("/")
        proj_lines = []
        for proj in self.resume["projects"]:
            line = f"- {proj.get('name', '?')} ({proj.get('status', '?')}): {proj.get('summary', '').strip()}"
            stack = proj.get("stack") or []
            if stack:
                line += f"\n    Stack: {', '.join(stack)}"
            if proj.get("role"):
                line += f"\n    Role: {proj['role']}"
            if proj.get("repo_url"):
                line += f"\n    Repo: {proj['repo_url']}"
            if github_source(proj.get("repo_url")):
                line += f"\n    Project page: {website}/projects/{slugify(proj.get('name', ''))}"
            for h in proj.get("highlights") or []:
                line += f"\n    - {h}"
            proj_lines.append(line)
        out = _render_simple_for(out, "p in resume.projects", proj_lines)

        # Skills: languages then tools, both flat lists.
        lang_lines = [f"- {l}" for l in self.resume["skills"].get("languages", [])]
        out = _render_simple_for(out, "lang in resume.skills.languages", lang_lines)

        tool_lines = [f"- {t}" for t in self.resume["skills"].get("tools_and_infra", [])]
        out = _render_simple_for(out, "tool in resume.skills.tools_and_infra", tool_lines)

        spoken_lines = [
            f"- {sp.get('language', '?')}: {sp.get('level', '?')}"
            for sp in self.resume["skills"].get("spoken") or []
        ]
        out = _render_simple_for(out, "sp in resume.skills.spoken", spoken_lines)

        # Beyond code
        bc_lines = []
        for item in self.resume["beyond_code"]:
            body = (item.get("body") or "").strip().replace("\n", " ")
            bc_lines.append(f"- {item.get('topic', '?')}: {body}")
        out = _render_simple_for(out, "item in resume.beyond_code", bc_lines)

        # Background the chatbot knows but the site doesn't show (optional).
        co_lines = [
            f"- {item['topic'].strip()}: {item['body'].strip().replace(chr(10), ' ')}"
            for item in self.resume.get("chat_only") or []
        ]
        out = _render_simple_for(out, "item in resume.chat_only", co_lines)

        # Main-page copy and site links (see _site_copy / _site_links).
        out = _render_simple_for(out, "line in site.copy", [f"- {l}" for l in _site_copy()])
        out = _render_simple_for(out, "link in site.links", [f"- {l}" for l in _site_links(website)])

        # Persona
        out = out.replace("{{ persona.name }}", self.persona.get("name", "Lukas's assistant"))
        out = out.replace("{{ persona.voice }}", (self.persona.get("voice") or "").strip())
        rules = self.persona.get("rules") or []
        rule_lines = [f"- {r}" for r in rules]
        out = _render_simple_for(out, "rule in persona.rules", rule_lines)

        return out


def _date_range(entry: dict) -> str:
    """A résumé entry's dates as the PDFs print them: date_label, else start – end."""
    if entry.get("date_label"):
        return str(entry["date_label"])
    # Imported here: backend.resume imports this module.
    from .resume import fmt_date

    start, end = fmt_date(entry.get("start")), fmt_date(entry.get("end"))
    if start:
        return f"{start} – {end or 'present'}"
    return end


# Main-page copy (content/i18n/en.yaml) that carries facts resume.yaml doesn't:
# what Marshal does, vektorgrid as its predecessor, how the SlideLizard
# project was staffed, where Lukas lives, why he built things. Add a key here
# when the main page gains a fact the chatbot should know.
_SITE_COPY_KEYS = (
    "hero.line1",
    "hero.line2",
    "hero.line3",
    "hero.bio",
    "mg.lead",
    "blades.vektorgrid_desc",
    "exp.sl_desc",
    "about.p1",
    "about.p2_html",
    "contact.body",
)

_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)


def _plain(text: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub("", text)).split())


def _site_copy() -> list[str]:
    # Imported here so a broken catalog can't stop content.py from importing.
    from .i18n import DEFAULT_LANG, catalogs

    strings = catalogs()[DEFAULT_LANG].strings
    lines = [_plain(strings[k]) for k in _SITE_COPY_KEYS if strings.get(k)]
    quote, by = strings.get("hero.quote"), strings.get("hero.quote_by_html")
    if quote and by:
        lines.append(f"{_plain(quote)} {_plain(by)}")
    return lines


def _site_links(website: str) -> list[str]:
    from .i18n import DEFAULT_LANG, languages

    langs = ", ".join(f"{l.name} {website}{l.path}" for l in languages() if l.code != DEFAULT_LANG)
    links = [
        f"Website: {website}/ (also in {langs})",
        f"Résumé PDF, designed: {website}/resume.pdf",
        f"Résumé PDF, ATS-friendly plain text: {website}/resume-ats.pdf",
    ]
    notes_dir = Path(settings.site_dir) / "notes"
    titles = []
    for f in sorted(notes_dir.rglob("*.html")):
        if f.name == "index.html":
            continue
        m = _TITLE_RE.search(f.read_text(encoding="utf-8", errors="replace")[:4096])
        titles.append(_plain(m.group(1)) if m else f.stem)
    if titles:
        links.append(f"Study notes (school cheatsheets): {website}/notes/ — {'; '.join(titles)}")
    return links


def _render_simple_for(template: str, iter_expr: str, lines: list[str]) -> str:
    """Replace a single {% for X in Y %}{% endfor %} block with joined lines.

    Robust enough for our template: doesn't handle nested loops, filters, or
    whitespace control. If the loop body references iter_expr.split()[0] (the
    loop var), we leave the line as-is — our templates only consume static
    text plus the loop var in 'ed.school' / 'p.name' / etc., which the caller
    has already pre-substituted by formatting the lines themselves.
    """
    marker_open = f"{{% for {iter_expr} %}}"
    marker_close = "{% endfor %}"
    if marker_open not in template:
        return template
    pre, rest = template.split(marker_open, 1)
    body, post = rest.split(marker_close, 1)
    # pre ends with the newline before the tag and post starts with the one
    # after {% endfor %}, so the lines slot in without blank lines between.
    return pre + "\n".join(lines) + post


def _check_required(data: dict, required: set, where: str) -> None:
    missing = required - set(data.keys())
    if missing:
        raise ContentError(f"{where} missing required keys: {sorted(missing)}")


def _require_mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContentError(f"{where} must be a mapping, got {type(value).__name__}")
    return value


def _required_string(mapping: dict[str, Any], key: str, where: str) -> str:
    if key not in mapping:
        raise ContentError(f"{where} missing required key: {key}")
    value = mapping[key]
    if not isinstance(value, str):
        raise ContentError(f"{where}.{key} must be a string")
    value = value.strip()
    if not value:
        raise ContentError(f"{where}.{key} must not be empty")
    return value


def _validate_chat_only(items: Any) -> None:
    """resume.yaml:chat_only is optional: a list of {topic, body} strings."""
    if items is None:
        return
    if not isinstance(items, list):
        raise ContentError("resume.yaml:chat_only must be a list")
    for i, item in enumerate(items):
        where = f"resume.yaml:chat_only[{i}]"
        _require_mapping(item, where)
        _required_string(item, "topic", where)
        _required_string(item, "body", where)


def load_content(content_dir: str | Path | None = None) -> Content:
    """Load the content bundle, validate it, and populate the singleton.

    Raises ContentError on any problem. Caller decides whether to fail startup
    (we do) — the chatbot, and PDF generator assume content
    is loaded.
    """
    base = Path(content_dir or settings.content_dir)
    resume_path = base / "resume.yaml"
    persona_path = base / "chatbot_personality.yaml"

    if not resume_path.exists():
        raise ContentError(f"resume.yaml not found at {resume_path}")
    if not persona_path.exists():
        raise ContentError(f"chatbot_personality.yaml not found at {persona_path}")

    with resume_path.open("r", encoding="utf-8") as f:
        resume = yaml.safe_load(f)
    with persona_path.open("r", encoding="utf-8") as f:
        persona = yaml.safe_load(f)

    if not isinstance(resume, dict):
        raise ContentError(f"resume.yaml must be a mapping, got {type(resume).__name__}")
    if not isinstance(persona, dict):
        raise ContentError(f"chatbot_personality.yaml must be a mapping, got {type(persona).__name__}")

    _check_required(resume, REQUIRED_RESUME_KEYS, "resume.yaml")
    _check_required(resume.get("personal", {}), REQUIRED_PERSONAL_KEYS, "resume.yaml:personal")
    _check_required(resume.get("skills", {}), REQUIRED_SKILLS_KEYS, "resume.yaml:skills")
    _validate_chat_only(resume.get("chat_only"))

    if "persona" not in persona:
        raise ContentError("chatbot_personality.yaml missing 'persona' key")
    if "system_prompt_template" not in persona:
        raise ContentError("chatbot_personality.yaml missing 'system_prompt_template' key")

    log.info(
        "Content loaded: %d projects, %d skills, %d beyond-code items, %d chat-only items",
        len(resume.get("projects", [])),
        len(resume.get("skills", {}).get("languages", []))
        + len(resume.get("skills", {}).get("tools_and_infra", [])),
        len(resume.get("beyond_code", [])),
        len(resume.get("chat_only") or []),
    )

    content = Content(
        resume=resume,
        persona=persona["persona"],
        system_prompt_template=persona["system_prompt_template"],
    )
    # Populate the module-level singleton so get_content() can serve it.
    # Reload after /webhook/deploy also routes through this function.
    global _content
    _content = content
    return content


# Module-level singleton, populated at startup. Replaced by load_content() on
# /webhook/deploy after a git pull.
_content: Content | None = None


def get_content() -> Content:
    if _content is None:
        raise RuntimeError("Content not loaded; call load_content() at startup")
    return _content


def reload_content() -> Content:
    global _content
    _content = load_content()
    return _content
