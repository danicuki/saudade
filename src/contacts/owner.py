"""Facts about the owner, given to the model with every person.

Without them the model cannot know where the owner worked or studied, or which
companies they run, so it guesses ("talked about the company's shares,
so must be a partner"). The career comes from the LinkedIn export; anything
the owner writes in data/sobre-mim.txt is added on top and wins.
"""

from __future__ import annotations

import zipfile

from . import markers
from .paths import DATA, SOURCES

NOTES = DATA / "sobre-mim.txt"


def _period(start: str, end: str, lang: str = "pt") -> str:
    start, end = (start or "").strip(), (end or "").strip()
    if lang == "pt":
        if start and end:
            return f"de {start} a {end}"
        return f"desde {start}" if start else ""
    if start and end:
        return f"from {start} to {end}"
    return f"since {start}" if start else ""


def _newest_linkedin_zip():
    """Newest LinkedIn export zip by mtime (consistent with sources.import_linkedin), or None."""
    folder = SOURCES / "linkedin"
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("*.zip"), key=lambda p: (p.stat().st_mtime, p.name))
    return files[-1] if files else None


def from_linkedin(lang: str = "pt") -> list[str]:
    from .sources import _linkedin_rows

    newest = _newest_linkedin_zip()
    if newest is None:
        return []
    try:
        with zipfile.ZipFile(newest) as z:
            lines = []
            for r in _linkedin_rows(z, "Positions.csv"):
                if company := (r.get("Company Name") or "").strip():
                    title = (r.get("Title") or "").strip()
                    p = _period(r.get("Started On"), r.get("Finished On"), lang=lang)
                    if lang == "pt":
                        lines.append(f"- Trabalhei em {company}" + (f" como {title}" if title else "")
                                     + (f", {p}" if p else "") + ".")
                    else:
                        lines.append(f"- Worked at {company}" + (f" as {title}" if title else "")
                                     + (f", {p}" if p else "") + ".")
            for r in _linkedin_rows(z, "Education.csv"):
                if school := (r.get("School Name") or "").strip():
                    degree = (r.get("Degree Name") or "").strip()
                    p = _period(r.get("Start Date"), r.get("End Date"), lang=lang)
                    if lang == "pt":
                        lines.append(f"- Estudei em {school}" + (f" ({degree})" if degree else "")
                                     + (f", {p}" if p else "") + ".")
                    else:
                        lines.append(f"- Studied at {school}" + (f" ({degree})" if degree else "")
                                     + (f", {p}" if p else "") + ".")
            for r in _linkedin_rows(z, "Projects.csv"):
                if title := (r.get("Title") or "").strip():
                    p = _period(r.get("Started On"), r.get("Finished On"), lang=lang)
                    if lang == "pt":
                        lines.append(f"- Projeto: {title}" + (f", {p}" if p else "") + ".")
                    else:
                        lines.append(f"- Project: {title}" + (f", {p}" if p else "") + ".")
            return lines
    except (zipfile.BadZipFile, OSError):
        return []


def positions() -> list[tuple[str, int | None, int | None]]:
    """The owner's jobs from the LinkedIn export: (company, first year, last year or None
    while current). Years only; [] when there is no export."""
    import re

    from .sources import _linkedin_rows

    newest = _newest_linkedin_zip()
    if newest is None:
        return []

    def year(text) -> int | None:
        found = re.search(r"(19|20)\d\d", text or "")
        return int(found.group()) if found else None

    try:
        with zipfile.ZipFile(newest) as z:
            return [(company, year(r.get("Started On")), year(r.get("Finished On")))
                    for r in _linkedin_rows(z, "Positions.csv") if (company := (r.get("Company Name") or "").strip())]
    except (zipfile.BadZipFile, OSError):
        return []


def facts(lang: str = "pt") -> str:
    """Text block describing the owner, or '' when nothing is known.

    Defaults to Portuguese so analysis prompts (tags, evaluate) keep byte-identical hashes;
    story prompts in another output language pass `lang` explicitly while keeping protocol
    markers (EU) intact.
    """
    parts = []
    if NOTES.is_file() and (written := NOTES.read_text().strip()):
        head = "O que eu mesmo escrevi sobre mim:\n" if lang == "pt" else "What I wrote about myself:\n"
        parts.append(head + written[:3000])
    if career := from_linkedin(lang=lang):
        head = "Minha carreira (do meu LinkedIn):\n" if lang == "pt" else "My career (from my LinkedIn):\n"
        parts.append(head + "\n".join(career[:40]))
    # Work, study, places and the family members the owner listed on Facebook: the
    # family list is what lets a model see that a cousin with another surname is family.
    from .sources_facebook import owner_facts as facebook_facts

    if facebook := facebook_facts():
        head = ("Meu perfil no Facebook (trabalho, estudo, lugares, família):\n"
                if lang == "pt" else "My Facebook profile (work, education, places, family):\n")
        parts.append(head + facebook)
    if not parts:
        return ""
    title = (f"SOBRE {markers.ME}, O DONO DO ARQUIVO (fatos verdadeiros):\n"
             if lang == "pt" else f"ABOUT {markers.ME}, THE ARCHIVE OWNER (true facts):\n")
    return title + "\n\n".join(parts)
