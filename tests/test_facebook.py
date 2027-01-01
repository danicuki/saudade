"""Facebook HTML export import, on a synthetic zip with invented people."""

import sqlite3
import zipfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from contacts import db, sources, sources_facebook as fb

OWNER = "Dono Teste"


def page(main: str, title: str = "Página") -> str:
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>x</title><style>p{}</style></head>'
        '<body class="_5vb_ _2yq _a7o5"><div class="_li"><div class="_a705">'
        f'<header class="_as-_ _a709"><div class="_a70d"><h1>{title}</h1></div></header>'
        f'<main class="_a706">{main}</main></div></div></body></html>'
    )


def footer(when: str) -> str:
    return f'<footer class="_3-94 _a6-o _2pie"><div class="_a72d">{when}</div></footer>'


def entry(h2: str, when: str | None = None, body: str = "") -> str:
    return f'<section class="_a6-g"><h2 class="_2ph_ _a6-h _a6-i">{h2}</h2>{body}{footer(when) if when else ""}</section>'


def header_line(text: str) -> str:
    return f'<section class="_a6-g"><h2 class="_2ph_ _a6-h">{text}</h2></section>'


def message(sender: str, when: str, text: str = "", media: str = "", caption: str = "") -> str:
    extra = (f"<div><div>{media}<div></div></div></div>" if media else "") + (f"<div>{caption}</div>" if caption else "")
    return (f'<section class="_a6-g"><h2 class="_2ph_ _a6-h _a6-i">{sender}</h2>'
            f'<div class="_2ph_ _a6-p"><div><div></div><div>{text}</div><div></div><div></div>{extra}</div></div>'
            f'<footer class="_3-94 _a6-o"><div class="_a72d">{when}</div></footer></section>')


def table(rows: list[tuple[str, str]]) -> str:
    cells = "".join(f'<tr><td class="_a6_q">{k}</td><td class="_2piu _a6_r">{v}</td></tr>' for k, v in rows)
    return f'<section class="_3-95 _a6-g"><div class="_2pi8 _2pic _a6-p"><table>{cells}</table></div></section>'


def record(inner: str, when: str | None = None) -> str:
    return f'<section class="_3-95 _a6-g"><div class="_2pi8 _2pic _a6-p">{inner}</div>{footer(when) if when else ""}</section>'


def new_reaction(owner_of_content: str, when: str) -> str:
    """The newer likes_and_reactions layout: whose content it was sits in a 'Dono' block."""
    dono = (f'<section class="_3-95 _a6-g"><h2 class="_2ph_ _a6-h _a6-i">Dono</h2><div class="_2pi8 _2pic _a6-p">'
            f'<div><div class="_2ph_ _a6_q">Nome</div><div><div><section class="_3-95 _a6-g">'
            f'<div class="_2pi8 _2pic _a6-p">{owner_of_content}</div></section></div></div></div></div></section>')
    rows = ('<tr><td class="_a6_q">Reação</td><td class="_2piu _a6_r">Curtir</td></tr>'
            '<tr><td class="_a6_q">URL<div><a href="https://example.com/p/1">https://example.com/p/1</a></div></td></tr>'
            f'<tr><td class="_a6_q"><div>{dono}</div></td></tr>')
    return record(f'<section class="_3-95 _a6-g"><div class="_2pi8 _2pic _a6-p"><table>{rows}</table></div></section>', when)


D1 = "mar 05, 2014 3:04:05 da tarde/noite"
D2 = "dez 31, 2019 11:59:00 da manhã"
D3 = "jan 02, 2021 12:30:00 da manhã"

PROFILE = page(
    '<div class="pam uiBoxWhite noborder"><table class="_a6_n">'
    f"<tr><th>Nome</th><td>{OWNER}<br></td></tr>"
    "<tr><th>Cidade atual</th><td>Cidade Inventada<br></td></tr>"
    "<tr><th>Educação</th><td><ul><li>Universidade Imaginária<br>Pós-graduação<br>"
    f"({D1})</li><li>Colégio Fictício<br>Ensino médio</li></ul></td></tr>"
    "<tr><th>Local de trabalho</th><td><ul><li>Empresa Exemplo<br>Fundador</li></ul></td></tr>"
    f"<tr><th>Família</th><td><ul><ul><li>Irmã Inventada Irmã ({D2})</li></ul></ul></td></tr>"
    "<tr><th>Gênero</th><td>Masculino</td></tr>"
    "</table></div>"
)


def build_zip(path, files: dict | None = None):
    files = export_files() if files is None else files
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("your_facebook_activity/", "")  # a directory entry, as real exports have
        for name, html in files.items():
            z.writestr(name, html)
    return path


def export_files() -> dict:
    return {
        "personal_information/profile_information/profile_information.html": PROFILE,
        "logged_information/location/timezone.html": page(record(table([("Fuso horário", "America/Sao_Paulo")]))),
        # One-to-one: Ana Souza.
        "your_facebook_activity/messages/inbox/anasouza_10/message_1.html": page(
            message(OWNER, D1, "Oi Ana, tudo bem?")
            + message("Ana Souza", D1, "Tudo! E você?<br>Saudades")
            + message("Ana Souza", D2, "Ana Souza enviou um anexo.")
            + message(OWNER, D2, "Você ligou para Ana Souza.", caption="Duração: 5 minutos")
            + message("Ana Souza", D2, "Você perdeu uma ligação de Ana Souza.")
            + message("Ana Souza", D3, media='<a href="msgs/photos/1.jpg"><img class="_a6_o _3-96" src="msgs/photos/1.jpg"></a>')
            + message("Ana Souza", D3, "ela ligou para mim ontem"),
            title="Ana Souza"),
        "your_facebook_activity/messages/inbox/anasouza_10/message_2.html": page(
            message("Ana Souza", D3, "segunda página"), title="Ana Souza"),
        # A group with a broken-encoding name.
        "your_facebook_activity/messages/inbox/amigos_20/message_1.html": page(
            header_line("Participantes: Beto Lima, Carla Dias e Dono Teste")
            + header_line("Link de convite do grupo: desativado")
            + message("Beto Lima", D1, "Bom dia, grupo")
            + message("Carla Dias", D1, "Carla Dias saiu do grupo.")
            + message("JoÃ£o Pereira", D2, "OlÃ¡")
            + message("Usuário do Facebook", D2, "mensagem de conta excluída")
            + message(OWNER, D3, "Valeu"),
            title="Amigos da Faculdade"),
        # A deleted account: no one to attach it to.
        "your_facebook_activity/messages/archived_threads/usuariodofacebook_30/message_1.html": page(
            message("Usuário do Facebook", D1, "oi") + message(OWNER, D1, "oi"), title="Usuário do Facebook"),
        "your_facebook_activity/messages/inbox/usuariodofacebook_31/message_1.html": page(
            message(OWNER, D1, "oi"), title=f"Participantes: Usuário do Facebook e {OWNER}"),
        # An unnamed thread is titled by its participants.
        "your_facebook_activity/messages/message_requests/ruialves_40/message_1.html": page(
            message(OWNER, D1, "olá"), title=f"Participantes: Rui Carvalhal e {OWNER}"),
        "connections/friends/your_friends.html": page(
            entry("Ana Souza", D1)
            + entry("Beto Lima", D2, body='<div class="_2ph_ _a6-p">beto@example.com</div>')),
        "connections/friends/removed_friends.html": page(entry("Eva Corvelo", D2)),
        "connections/friends/rejected_friend_requests.html": page(entry("Fábio Estranho", D3)),
        "connections/followers/people_who_followed_you.html": page(
            '<section class="_a6-g"><h2 class="_2ph_ _a6-h">Gil Seguidor</h2></section>'),
        "connections/followers/who_you've_followed.html": page(entry("Ana Souza", D2)),
        "your_facebook_activity/comments_and_reactions/comments.html": page(
            entry(f"{OWNER} comentou no post de Ana Souza", D2, body='<div class="_2ph_ _a6-p"><div>texto</div></div>')
            + entry(f"{OWNER} comentou na própria publicação.", D2)
            + entry(f"{OWNER} respondeu ao comentário de Maria de Lourdes", D3)),
        "your_facebook_activity/comments_and_reactions/likes_and_reactions.html": page(new_reaction("Carla Dias", D1)),
        "your_facebook_activity/comments_and_reactions/likes_and_reactions_1.html": page(
            entry(f"{OWNER} curtiu o comentário de Beto Lima", D1)
            + entry(f"{OWNER} liked Ana Souza's reel.", D2)
            + entry(f"{OWNER} curtiu um link.", D2)),
        "your_facebook_activity/activity_you're_tagged_in/photos_and_videos_you're_tagged_in.html": page(
            record(table([("Nome", "Ana Souza")]), D1) + record(table([("Nome", OWNER)]), D1)),
        "your_facebook_activity/other_activity/pokes.html": page(entry(f"Beto Lima cutucou {OWNER}", D2)),
        "personal_information/profile_information/contacts_uploaded_before_2021.html": page(
            record(table([("user_id", "100001234567890"), ("Ponto de contato", "ana.souza@example.com"),
                          ("Time of first import", D1), ("Nome", "Ana Souza")]))
            + record(table([("user_id", "123456789"), ("Ponto de contato", "+55 11 98765-4321"), ("Nome", "Hugo Telefone")]))
            + record(table([("user_id", "42"), ("Ponto de contato", "sem contato"), ("Nome", "Ninguém")]))),
        "your_facebook_activity/messages/inbox/anasouza_10/photos/1.jpg": b"\xff\xd8",
    }


@pytest.fixture
def con(monkeypatch):
    monkeypatch.setattr(sources, "_config", lambda: {})
    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    yield c
    c.close()


@pytest.fixture
def export(tmp_path):
    return build_zip(tmp_path / "facebook-teste.zip")


def test_dates_in_the_export_language():
    sp = ZoneInfo("America/Sao_Paulo")
    assert fb.parse_date(D1, timezone.utc) == int(datetime(2014, 3, 5, 15, 4, 5, tzinfo=timezone.utc).timestamp())
    assert fb.parse_date(D3, timezone.utc) == int(datetime(2021, 1, 2, 0, 30, tzinfo=timezone.utc).timestamp())
    assert fb.parse_date("dez 31, 2019 12:10:00 da tarde/noite", sp) == int(
        datetime(2019, 12, 31, 12, 10, tzinfo=sp).timestamp())
    assert fb.parse_date("Mar 05, 2014 3:04:05 pm") == fb.parse_date(D1)
    assert fb.parse_date("sem data") is None


def test_text_and_keys():
    assert fb.fix_text("JoÃ£o PerÃ©ira") == "João Peréira"
    assert fb.fix_text("Itâ€™s") == "It’s"
    assert fb.fix_text("João, já está ok 😀") == "João, já está ok 😀"
    assert fb.fb_key("  José   da SILVA Jr. ") == "jose da silva jr"
    assert fb.fb_key("Usuário do Facebook") in fb.PLACEHOLDERS


def test_activity_sentences():
    assert fb.activity_target(f"{OWNER} curtiu o post de Ana Souza", OWNER) == ("like", "Ana Souza")
    assert fb.activity_target(f"{OWNER} reagiu à foto de Ana de Souza", OWNER) == ("like", "Ana de Souza")
    assert fb.activity_target(f"{OWNER} comentou o link de Beto Lima", OWNER) == ("comment", "Beto Lima")
    assert fb.activity_target(f"{OWNER} commented on James' reel.", OWNER) == ("comment", "James")
    assert fb.activity_target(f"{OWNER} curtiu a própria publicação.", OWNER) is None
    assert fb.activity_target(f"{OWNER} curtiu um post.", OWNER) is None
    assert fb.activity_target("Outra Pessoa curtiu o post de Ana Souza", OWNER) is None


def test_message_kinds():
    def kind(html):
        return fb._message(fb.parse_html(html).find_all("section", "_a6-g")[0])

    audio = '<audio src="m/audio/1.mp4" controls><a href="m/audio/1.mp4">Clique para o áudio</a></audio>'
    assert kind(message("Ana Souza", D1, media=audio)) == ("voice", None, 1)
    assert kind(message("Ana Souza", D1, media='<a href="m/files/a.pdf">a.pdf</a>')) == ("media", None, 1)
    share = ('<section class="_a6-g"><h2 class="_2ph_ _a6-h _a6-i">Ana Souza</h2><div class="_2ph_ _a6-p"><div><div></div>'
             '<div></div><div><div><div>Um artigo</div><div><a href="https://example.com/a">https://example.com/a</a>'
             '</div></div></div><div></div></div></div></section>')
    assert kind(share) == ("media", "Um artigo\nhttps://example.com/a", 1)
    assert kind(message("Beto Lima", D1, "Beto Lima adicionou Carla Dias ao grupo.")) is None
    assert kind(message("Beto Lima", D1, "Eu adicionou a foto no álbum")) == ("text", "Eu adicionou a foto no álbum", 0)
    assert kind(message("Beto Lima", D1, "A ligação de vídeo terminou.", caption="Duração: 1 minuto")) == ("call", None, 0)


def test_import(con, export):
    r = fb.import_facebook(con, export)
    assert (r["direct"], r["groups"], r["skipped_threads"]) == (2, 1, 2)
    rui = db.identity_id(con, "facebook", "rui carvalhal")
    assert con.execute("SELECT COUNT(*) FROM chat_members m JOIN chat_threads t ON t.id = m.thread_id"
                       " WHERE t.ext_id = 'message_requests/ruialves_40' AND m.identity_id = ?", (rui,)).fetchone()[0] == 1

    ana = db.identity_id(con, "facebook", "ana souza")
    rows = con.execute(
        "SELECT m.from_me, m.kind, m.text, m.sender_id, m.n_att FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
        " WHERE t.ext_id = 'inbox/anasouza_10' ORDER BY m.id").fetchall()
    kinds = [(me, kind) for me, kind, *_ in rows]
    assert kinds == [(1, "text"), (0, "text"), (0, "media"), (1, "call"), (0, "other"), (0, "media"), (0, "text"), (0, "text")]
    assert rows[1][2] == "Tudo! E você?\nSaudades"
    assert rows[6][2] == "ela ligou para mim ontem"  # a person's words, not a call
    assert {r[3] for r in rows if not r[0]} == {ana}
    assert rows[5][4] == 1
    assert con.execute("SELECT identity_id FROM chat_members m JOIN chat_threads t ON t.id = m.thread_id"
                       " WHERE t.ext_id = 'inbox/anasouza_10'").fetchall() == [(ana,)]

    title, gid = con.execute("SELECT title, id FROM chat_threads WHERE is_group = 1").fetchone()
    assert title == "Amigos da Faculdade"
    members = {v for (v,) in con.execute(
        "SELECT i.value FROM chat_members m JOIN identities i ON i.id = m.identity_id WHERE m.thread_id = ?", (gid,))}
    assert members == {"beto lima", "carla dias", "joao pereira"}
    group = con.execute("SELECT from_me, text, sender_id FROM chat_messages WHERE thread_id = ? ORDER BY id", (gid,)).fetchall()
    assert [t for _, t, _ in group] == ["Bom dia, grupo", "Olá", "mensagem de conta excluída", "Valeu"]
    assert group[2][2] is None and group[3][0] == 1
    assert r["group_notices"] == 1

    social = set(con.execute(
        "SELECT s.kind, s.direction, i.value FROM social_events s JOIN identities i ON i.id = s.identity_id"))
    assert social == {
        ("friend", "mutual", "ana souza"), ("friend", "mutual", "beto lima"), ("unfriend", "out", "eva corvelo"),
        # a turned-down request and a lone follower are strangers: no person, no event
        ("follow", "out", "ana souza"),
        # likes and comments are kept for people known otherwise (a friend, a group member);
        # Maria, met only by a comment in a thread, may be a stranger or a page: no event
        ("comment", "out", "ana souza"), ("like", "out", "carla dias"),
        ("like", "out", "beto lima"), ("like", "out", "ana souza"), ("tag", "in", "ana souza"), ("poke", "in", "beto lima"),
    }
    assert db.identity_id(con, "facebook", "maria de lourdes") not in {
        i for (i,) in con.execute("SELECT identity_id FROM card_identities")}
    assert con.execute("SELECT COUNT(*) FROM social_events WHERE ts IS NULL").fetchone()[0] == 0  # the undated follower is a stranger

    cards = dict(con.execute("SELECT name, note FROM cards WHERE origin = 'facebook' AND source = ?", (export.name,)))
    assert "Dono Teste" not in cards and "Usuário do Facebook" not in cards
    assert cards["João Pereira"] == ""
    assert cards["Ana Souza"] == "Amizade no Facebook desde 2014-03-05"
    beto = con.execute("SELECT i.kind, i.value FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
                       " JOIN identities i ON i.id = ci.identity_id WHERE c.name = 'Beto Lima'").fetchall()
    assert sorted(beto) == [("email", "beto@example.com"), ("facebook", "beto lima")]

    uploaded = con.execute("SELECT c.name, i.kind, i.value FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
                           " JOIN identities i ON i.id = ci.identity_id WHERE c.source = 'contacts_uploaded'").fetchall()
    assert sorted(uploaded) == [("Ana Souza", "email", "ana.souza@example.com"), ("Hugo Telefone", "phone", "+5511987654321")]
    assert (r["uploaded"], r["uploaded_email"], r["uploaded_phone"]) == (2, 1, 1)


def test_reimport_replaces_only_facebook_rows(con, export):
    db.clear_cards(con, "agenda")
    db.add_card(con, "agenda", "x.vcf", [("phone", "+5511999990000", "", "")], name="Ana Souza")
    con.execute("INSERT INTO chat_threads(source, title, is_group) VALUES ('whatsapp', NULL, 0)")
    fb.import_facebook(con, export)
    counts = [con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("cards", "card_identities", "chat_threads", "chat_members", "chat_messages", "social_events")]
    fb.import_facebook(con, export)
    assert [con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("cards", "card_identities", "chat_threads", "chat_members", "chat_messages", "social_events")] == counts
    assert con.execute("SELECT COUNT(*) FROM cards WHERE origin = 'agenda'").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM chat_threads WHERE source = 'whatsapp'").fetchone()[0] == 1
    overlap = fb.name_overlap(con)
    assert overlap["cards"] == 1 and overlap["email"] == 0 and overlap["any"] == 1


def test_owner_facts(export):
    text = fb.owner_facts(export)
    assert "- Cidade atual: Cidade Inventada" in text
    assert "  - Universidade Imaginária, Pós-graduação" in text
    assert "  - Colégio Fictício, Ensino médio" in text
    assert "- Local de trabalho: Empresa Exemplo, Fundador" in text
    assert "- Família: Irmã Inventada Irmã" in text
    assert "2014" not in text and "Gênero" not in text and OWNER not in text


def test_missing_export(con, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fb, "SOURCES", tmp_path)
    assert fb.find_export() == []
    assert fb.owner_facts() == ""
    assert fb.import_facebook(con) is None
    assert "nenhum zip" in capsys.readouterr().out


TABLES = ("cards", "card_identities", "chat_threads", "chat_members", "chat_messages", "social_events")


def counts(con) -> list[int]:
    return [con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES]


def age(path, days: float):
    """Set a file's modification time `days` ago, as if downloaded then."""
    import os
    import time

    when = time.time() - days * 86400
    os.utime(path, (when, when))
    return path


def test_import_is_stamped(con, export):
    fb.import_facebook(con, export)
    assert db.get_meta(con, "imported_at:facebook") is not None


def test_split_download_is_read_as_one(con, tmp_path, monkeypatch):
    """Facebook splits a large export in zips holding different files: every part is needed."""
    monkeypatch.setattr(fb, "SOURCES", tmp_path)
    whole = fb.import_facebook(con, build_zip(tmp_path / "whole.zip"))
    expected = counts(con)
    files = export_files()
    messages = {k: v for k, v in files.items() if "/messages/" in k}
    rest = {k: v for k, v in files.items() if k not in messages}
    folder = tmp_path / "facebook"
    folder.mkdir()
    age(build_zip(folder / "facebook-eu-parte1.zip", messages), 0.01)  # the older part holds the chats
    build_zip(folder / "facebook-eu-parte2.zip", rest)
    assert [p.name for p in fb.find_export()] == ["facebook-eu-parte2.zip", "facebook-eu-parte1.zip"]
    split = fb.import_facebook(con)
    assert split["direct"] == whole["direct"] and split["groups"] == whole["groups"]
    assert counts(con) == expected
    assert "Cidade Inventada" in fb.owner_facts()


def test_older_download_left_in_the_folder_is_not_mixed_in(con, tmp_path, monkeypatch):
    monkeypatch.setattr(fb, "SOURCES", tmp_path)
    fb.import_facebook(con, build_zip(tmp_path / "whole.zip"))
    expected = counts(con)
    folder = tmp_path / "facebook"
    folder.mkdir()
    old = export_files()
    old["your_facebook_activity/messages/inbox/velho_99/message_1.html"] = page(
        message("Velho Amigo", D1, "conversa que não existe mais"), title="Velho Amigo")
    age(build_zip(folder / "facebook-eu-2024.zip", old), 400)  # a download from last year
    build_zip(folder / "facebook-eu-2026.zip")
    build_zip(folder / "facebook-eu-2026 (1).zip")  # the same download, saved twice: same files
    assert len(fb.find_export()) == 2
    fb.import_facebook(con)
    assert counts(con) == expected
    assert con.execute("SELECT COUNT(*) FROM chat_threads WHERE ext_id = 'inbox/velho_99'").fetchone()[0] == 0


def test_a_missing_part_does_not_replace_the_previous_import(con, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fb, "SOURCES", tmp_path)
    fb.import_facebook(con, build_zip(tmp_path / "whole.zip"))
    db.set_meta(con, "imported_at:facebook", 1_000_000_000)
    expected = counts(con)
    folder = tmp_path / "facebook"
    folder.mkdir()
    only_profile = {k: v for k, v in export_files().items() if "/messages/" not in k and "connections/" not in k}
    build_zip(folder / "facebook-eu-parte1.zip", only_profile)  # the other part was never downloaded
    assert fb.import_facebook(con) is None
    assert "mantendo o que já foi importado" in capsys.readouterr().out
    assert counts(con) == expected
    assert db.get_meta(con, "imported_at:facebook") == "1000000000"


def test_unreadable_zip_keeps_previous_import(con, tmp_path, monkeypatch):
    monkeypatch.setattr(fb, "SOURCES", tmp_path)
    fb.import_facebook(con, build_zip(tmp_path / "whole.zip"))
    expected = counts(con)
    folder = tmp_path / "facebook"
    folder.mkdir()
    (folder / "facebook-eu.zip").write_bytes(b"PK\x03\x04 still downloading")
    assert fb.import_facebook(con) is None
    assert counts(con) == expected
    assert fb.owner_facts() == ""  # the model prompt goes on without the profile, not with an error


def test_a_json_export_reads_emojis_and_curly_quotes(tmp_path):
    """Facebook's JSON writes every letter outside plain English damaged, an emoji alone too."""
    import json

    def sent(who, minute, **what):
        damaged = {k: v.encode().decode("latin-1") if isinstance(v, str) else v for k, v in what.items()}
        return {"sender_name": who.encode().decode("latin-1"), "timestamp_ms": 1_500_000_000_000 + minute * 60_000, **damaged}

    path = tmp_path / "facebook.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("personal_information/profile_information/profile_information.json",
                   json.dumps({"profile_v2": {"name": {"full_name": "Dono Exemplo"}}}))
        z.writestr("your_facebook_activity/messages/inbox/ana_1/message_1.json", json.dumps({
            "participants": [{"name": "Ana Souza"}, {"name": "Dono Exemplo"}], "title": "Ana Souza",
            "messages": [sent("Ana Souza", 3, content="it’s “ok”"), sent("Dono Exemplo", 2, content="não"),
                         sent("Ana Souza", 1, content="😀"), sent("Ana Souza", 0, call_duration=30)]}))
        z.writestr("your_facebook_activity/messages/inbox/turma_2/message_1.json", json.dumps({
            "participants": [{"name": "Ana Souza"}, {"name": "Beto Lima"}, {"name": "Dono Exemplo"}], "title": "Turma 🎉".encode().decode("latin-1"),
            "messages": [sent("Caio Prado", 2, content="oi"), sent("Facebook user", 1, content="tchau")]}))
    with fb.Export(path) as export:
        threads, _counts = fb.parse_threads(export, export.owner())
    (ana, group) = threads
    assert [(m[1], m[2], m[3], m[4]) for m in ana["messages"]] == [
        ("Ana Souza", 0, "call", None), ("Ana Souza", 0, "text", "😀"), (None, 1, "text", "não"),
        ("Ana Souza", 0, "text", "it’s “ok”")]
    assert (ana["is_group"], ana["members"]) == (0, ["Ana Souza"])
    assert (group["title"], group["is_group"], group["members"]) == ("Turma 🎉", 1, ["Ana Souza", "Beto Lima", "Caio Prado"])
    assert [m[1] for m in group["messages"]] == [None, "Caio Prado"]


def test_zips_are_closed_when_a_part_does_not_open_and_after_reading_the_profile(tmp_path, monkeypatch):
    """Windows cannot replace or delete a zip the program left open."""
    opened = []

    class Watched(zipfile.ZipFile):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            opened.append(self)

    whole = build_zip(tmp_path / "whole.zip")
    monkeypatch.setattr(fb.zipfile, "ZipFile", Watched)
    assert "Cidade Inventada" in fb.owner_facts(whole)
    (tmp_path / "part.zip").write_bytes(b"PK\x03\x04 still downloading")
    with pytest.raises(zipfile.BadZipFile):
        fb.Export([whole, tmp_path / "part.zip"])
    assert len(opened) == 2 and all(z.fp is None for z in opened)


def test_interrupted_reimport_keeps_the_previous_import(tmp_path, monkeypatch):
    """A re-import is one transaction: Ctrl-C or an error halfway leaves the previous rows."""
    monkeypatch.setattr(sources, "_config", lambda: {})
    zip_path = build_zip(tmp_path / "whole.zip")
    path = tmp_path / "contacts.db"
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    fb.import_facebook(con, zip_path)

    def committed() -> list[int]:
        other = sqlite3.connect(path)
        try:
            return counts(other)
        finally:
            other.close()

    before = committed()
    assert all(before)
    add_card, calls = db.add_card, []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return add_card(*args, **kwargs)

    monkeypatch.setattr(db, "add_card", failing)
    with pytest.raises(KeyboardInterrupt):
        fb.import_facebook(con, zip_path)
    con.close()  # the process ends without committing
    assert committed() == before
