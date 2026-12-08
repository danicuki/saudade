"""Owner career facts from LinkedIn exports (contacts.owner): newest zip by mtime,
context-managed file handles, and graceful fallback on corrupt/missing zips."""

import os
import zipfile

from contacts import owner


def _make_zip(path, files: dict[str, str]):
    with zipfile.ZipFile(path, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)


def test_owner_picks_newest_zip_by_mtime_not_name(tmp_path, monkeypatch):
    monkeypatch.setattr(owner, "SOURCES", tmp_path)
    folder = tmp_path / "linkedin"
    folder.mkdir()

    older = folder / "Complete_LinkedInDataExport_01-01-2024.zip"
    newer = folder / "Basic_LinkedInDataExport_11-20-2026.zip"   # alphabetically BEFORE Complete_, but newer mtime
    _make_zip(older, {
        "Positions.csv": "Company Name,Title,Started On,Finished On\nEmpresa Antiga,Analista,Jan 2018,Dec 2020\n",
    })
    _make_zip(newer, {
        "Positions.csv": "Company Name,Title,Started On,Finished On\nEmpresa Nova,Diretor,Feb 2022,\n",
        "Education.csv": "School Name,Degree Name,Start Date,End Date\nUniversidade Exemplo,Mestrado,2015,2017\n",
        "Projects.csv": "Title,Started On,Finished On\nMapa Aberto,2024,\n",
    })
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_790_000_000, 1_790_000_000))

    lines = owner.from_linkedin()
    assert lines == [
        "- Trabalhei em Empresa Nova como Diretor, desde Feb 2022.",
        "- Estudei em Universidade Exemplo (Mestrado), de 2015 a 2017.",
        "- Projeto: Mapa Aberto, desde 2024.",
    ]
    assert owner.positions() == [("Empresa Nova", 2022, None)]


def test_owner_handles_missing_and_corrupt_zips_gracefully(tmp_path, monkeypatch):
    monkeypatch.setattr(owner, "SOURCES", tmp_path)
    assert owner.from_linkedin() == []
    assert owner.positions() == []

    folder = tmp_path / "linkedin"
    folder.mkdir()
    bad = folder / "broken.zip"
    bad.write_bytes(b"not a valid zip file")
    assert owner.from_linkedin() == []
    assert owner.positions() == []


LEGACY_PT_FACTS = (
    "SOBRE EU, O DONO DO ARQUIVO (fatos verdadeiros):\n"
    "O que eu mesmo escrevi sobre mim:\n"
    "Estudei física e fundei uma editora.\n\n"
    "Minha carreira (do meu LinkedIn):\n"
    "- Trabalhei em Empresa Nova como Diretor, desde Feb 2022.\n"
    "- Estudei em Universidade Exemplo (Mestrado), de 2015 a 2017.\n"
    "- Projeto: Mapa Aberto, desde 2024.\n\n"
    "Meu perfil no Facebook (trabalho, estudo, lugares, família):\n"
    "- Cidade atual: Campinas"
)


def test_owner_facts_pt_stays_byte_for_byte_identical(tmp_path, monkeypatch):
    from contacts import sources_facebook

    notes = tmp_path / "sobre-mim.txt"
    notes.write_text("Estudei física e fundei uma editora.\n")
    monkeypatch.setattr(owner, "NOTES", notes)
    monkeypatch.setattr(owner, "SOURCES", tmp_path)
    folder = tmp_path / "linkedin"
    folder.mkdir()
    _make_zip(folder / "export.zip", {
        "Positions.csv": "Company Name,Title,Started On,Finished On\nEmpresa Nova,Diretor,Feb 2022,\n",
        "Education.csv": "School Name,Degree Name,Start Date,End Date\nUniversidade Exemplo,Mestrado,2015,2017\n",
        "Projects.csv": "Title,Started On,Finished On\nMapa Aberto,2024,\n",
    })
    monkeypatch.setattr(sources_facebook, "owner_facts", lambda: "- Cidade atual: Campinas")

    assert owner.facts() == LEGACY_PT_FACTS
    assert owner.facts(lang="pt") == LEGACY_PT_FACTS


def test_owner_facts_in_english_keeps_protocol_marker_eu(tmp_path, monkeypatch):
    from contacts import markers, sources_facebook

    notes = tmp_path / "sobre-mim.txt"
    notes.write_text("Studied physics and founded a press.\n")
    monkeypatch.setattr(owner, "NOTES", notes)
    monkeypatch.setattr(owner, "SOURCES", tmp_path)
    folder = tmp_path / "linkedin"
    folder.mkdir()
    _make_zip(folder / "export.zip", {
        "Positions.csv": "Company Name,Title,Started On,Finished On\nExample Labs,Director,Feb 2022,\n",
        "Education.csv": "School Name,Degree Name,Start Date,End Date\nExample University,MSc,2015,2017\n",
        "Projects.csv": "Title,Started On,Finished On\nOpen Map,2024,\n",
    })
    monkeypatch.setattr(sources_facebook, "owner_facts", lambda: "- Current city: London")

    en = owner.facts(lang="en")
    assert en.startswith(f"ABOUT {markers.ME}, THE ARCHIVE OWNER (true facts):\n")
    assert "What I wrote about myself:\nStudied physics and founded a press." in en
    assert "- Worked at Example Labs as Director, since Feb 2022." in en
    assert "- Studied at Example University (MSc), from 2015 to 2017." in en
    assert "- Project: Open Map, since 2024." in en
    assert "My Facebook profile (work, education, places, family):\n- Current city: London" in en
    # it/es reuse the English owner-facts scaffold too
    assert owner.facts(lang="it") == en
    assert owner.facts(lang="es") == en


