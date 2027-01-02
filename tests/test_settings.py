"""The user's preferences (settings.py): defaults, checks, the file, the screen's routes, and
that each rule really follows its switch. Plus a guard that the code names nobody."""

import hashlib
import json
import os
import re
import sqlite3
import stat
import unicodedata
from pathlib import Path

import pytest

from contacts import campaign_groups, closeness, enrich, identity, orgs, paths, settings, sources_twitter
from contacts.web import actions, settings_api

ROOT = Path(__file__).resolve().parents[1]


# --- defaults and checks -------------------------------------------------------------------

def test_without_a_file_every_setting_is_its_default():
    assert not paths.CONFIG.exists()
    values = settings.values()
    assert set(values) == set(settings.BY_KEY)
    assert values["blocked_as_do_not_contact"] is True and values["exclude_past_romance"] is True
    assert values["people_list_everyone"] is False
    assert values["campaign_channels"] == list(settings.CHANNELS) and values["apps_left"] == []
    assert values["online.dns"] is False and values["online.github"] is False   # nothing leaves by default
    assert values["language"] == "pt" and values["default_region"] == "BR"
    assert values["story_people"] == 300 and values["story_auto"] is False
    assert values["voice_model"] == "auto" and values["voice_auto"] is False
    assert values["story_reader_model"] == values["story_writer_model"] == settings.DEFAULT_STORY_MODEL
    assert (closeness.CLOSE, closeness.PRESENT, closeness.PAST_PEAK) == (20, 8, 12)
    assert values["closeness_one_way_out_pct"] == 70 and values["closeness_one_way_in_pct"] == 25
    assert values["closeness_reply_days"] == 7 and values["closeness_message_cap_words"] == 100
    assert settings.problems() == []


def test_every_setting_is_explained_and_in_a_group():
    groups = {key for key, _, _ in settings.GROUPS}
    assert not hasattr(settings, "RESTART")
    for s in settings.SETTINGS:
        assert s.group in groups and s.label and len(s.help) > 20, s.key
        assert "contacts " not in s.help and "uv run" not in s.help, s.key
        assert not (s.apply and "reinicie" in s.apply), s.key
        if s.apply:
            assert s.apply in settings.APPLY_LABEL, s.key
            assert "contacts " not in settings.APPLY_LABEL[s.apply]
        assert settings.validate(s.key, s.default) == s.default, s.key   # a default always passes its own check
        if s.kind in ("choice", "multi", "order"):
            assert s.choices


@pytest.mark.parametrize("key, value", [
    ("blocked_as_do_not_contact", "yes"), ("people_list_everyone", "sim"), ("campaign_fatigue_days", -1), ("campaign_fatigue_days", 9999),
    ("campaign_fatigue_days", "trinta"), ("campaign_channels", ["email", "pombo"]), ("apps_left", "orkut"),
    ("language", "klingon"), ("default_region", "Brasil"), ("me", ["não é e-mail"]), ("nope", 1),
    ("mailing_list_domains", ["sem ponto"]),
    ("story_reader_model", "qwen3:cloud"), ("story_writer_model", "gemma4:26b-CLOUD"),
    ("story_reader_model", "  "), ("story_people", 0),
])
def test_wrong_values_are_refused_in_portuguese(key, value):
    with pytest.raises(ValueError):
        settings.validate(key, value)


def test_values_are_normalized():
    assert settings.validate("default_region", " pt ") == "PT"
    assert settings.validate("campaign_fatigue_days", "45") == 45
    assert settings.validate("apps_left", ["facebook", "whatsapp", "facebook"]) == ["whatsapp", "facebook"]
    assert settings.validate("org_name_words", "Cooperativa,\n Ateliê ,") == ["cooperativa", "ateliê"]


# --- the file ------------------------------------------------------------------------------

def test_save_keeps_the_rest_of_the_file_and_is_private():
    paths.CONFIG.write_text(json.dumps({"me": ["eu@exemplo.example"], "online": {"github": True, "github_token": "t"},
                                        "outra_coisa": 1}))
    result = settings.save({"exclude_past_romance": False, "online.dns": True, "org_name_words": ["Cooperativa"]})
    assert result["changed"] == ["exclude_past_romance", "online.dns", "org_name_words"]
    assert result["apply"] == ["contacts emails --dns", "contacts orgs"]
    data = json.loads(paths.CONFIG.read_text())
    assert data["me"] == ["eu@exemplo.example"] and data["outra_coisa"] == 1
    assert data["online"] == {"github": True, "github_token": "t", "dns": True}
    assert data["exclude_past_romance"] is False and data["org_name_words"] == ["cooperativa"]
    if os.name != "nt":   # permission bits are a Unix notion
        assert stat.S_IMODE(os.stat(paths.CONFIG).st_mode) == 0o600
    assert not [p for p in paths.CONFIG.parent.iterdir() if p.name.endswith(".tmp")]
    assert settings.get("exclude_past_romance") is False and settings.get("online.github") is True


def test_one_wrong_value_writes_nothing():
    settings.save({"campaign_fatigue_days": 10})
    before = paths.CONFIG.read_text()
    with pytest.raises(ValueError):
        settings.save({"campaign_fatigue_days": 20, "language": "xx"})
    with pytest.raises(ValueError, match="Presentes"):
        settings.save({"closeness_present": 25})          # must stay below "close" (20)
    assert paths.CONFIG.read_text() == before and settings.get("campaign_fatigue_days") == 10


def test_a_bad_value_in_the_file_is_ignored_and_reported():
    paths.CONFIG.write_text(json.dumps({"campaign_fatigue_days": "muito", "apps_left": ["whatsapp"]}))
    assert settings.get("campaign_fatigue_days") == 30 and settings.get("apps_left") == ["whatsapp"]
    assert [key for key, _ in settings.problems()] == ["campaign_fatigue_days"]
    paths.CONFIG.write_text("{ not json")
    assert settings.values()["apps_left"] == []            # unreadable: every default, never a crash


def test_a_hand_edit_is_seen_without_restarting():
    settings.save({"max_groups": 2})
    assert campaign_groups.max_groups() == 2
    data = json.loads(paths.CONFIG.read_text())
    data["max_groups"] = 5
    paths.CONFIG.write_text(json.dumps(data) + " ")         # another size: a new version of the file
    assert campaign_groups.max_groups() == 5


def test_concurrent_saves_and_reads_are_thread_safe():
    import concurrent.futures

    keys = [
        ("max_groups", 4),
        ("group_fatigue_days", 45),
        ("campaign_fatigue_days", 20),
        ("campaign_max_unanswered", 3),
        ("circle_min_members", 10),
        ("language", "en"),
        ("shared_language", "pt"),
        ("default_region", "PT"),
    ]
    errors: list[Exception] = []

    def worker(item):
        k, v = item
        try:
            for _ in range(3):
                settings.values()
                settings.save({k: v})
                settings.raw()
        except Exception as exc:
            errors.append(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(keys)) as pool:
        list(pool.map(worker, keys))
    assert not errors
    for k, v in keys:
        assert settings.get(k) == v
    assert not [p for p in paths.CONFIG.parent.iterdir() if p.name.endswith(".tmp")]


def test_other_database_keeps_preferences_beside_it_not_in_data(tmp_path, monkeypatch):
    import subprocess
    import sys

    from contacts import db

    # 1. Default database + no CONTACTS_CONFIG -> data/config.json
    monkeypatch.delenv("CONTACTS_CONFIG", raising=False)
    monkeypatch.delenv("CONTACTS_DB", raising=False)
    monkeypatch.setattr(paths, "CONFIG", paths.DATA / "config.json")
    monkeypatch.setattr(db, "DB", paths.DATA / "contacts.db")
    assert settings.path() == paths.DATA / "config.json"

    # 2. CONTACTS_DB pointing elsewhere + no CONTACTS_CONFIG -> sibling next to that DB
    other_db = tmp_path / "outra.db"
    monkeypatch.setenv("CONTACTS_DB", str(other_db))
    assert settings.path() == tmp_path / "outra.config.json"
    other_contacts = tmp_path / "sub" / "contacts.db"
    monkeypatch.setenv("CONTACTS_DB", str(other_contacts))
    assert settings.path() == tmp_path / "sub" / "config.json"

    # 3. CONTACTS_DB + explicit CONTACTS_CONFIG -> uses CONTACTS_CONFIG
    custom = tmp_path / "personalizado.json"
    monkeypatch.setenv("CONTACTS_DB", str(other_db))
    monkeypatch.setenv("CONTACTS_CONFIG", str(custom))
    assert settings.path() == custom

    # 4. Changing db.DB at runtime (without CONTACTS_CONFIG) also isolates preferences
    monkeypatch.delenv("CONTACTS_CONFIG", raising=False)
    monkeypatch.delenv("CONTACTS_DB", raising=False)
    demo_db = tmp_path / "demo.db"
    monkeypatch.setattr(db, "DB", demo_db)
    data_cfg = paths.DATA / "config.json"
    before = data_cfg.stat().st_mtime_ns if data_cfg.exists() else None
    settings.reset_cache()
    assert settings.path() == tmp_path / "demo.config.json"
    settings.save({"max_groups": 1})
    assert (tmp_path / "demo.config.json").is_file()
    assert json.loads((tmp_path / "demo.config.json").read_text())["max_groups"] == 1
    assert (data_cfg.stat().st_mtime_ns if data_cfg.exists() else None) == before

    # 5. Fresh process with CONTACTS_DB and no CONTACTS_CONFIG: paths.CONFIG follows CONTACTS_DB
    env = {k: v for k, v in os.environ.items() if k not in ("CONTACTS_CONFIG", "CONTACTS_DB")}
    env["CONTACTS_DB"] = str(other_db)
    out = subprocess.check_output(
        [sys.executable, "-c", "from contacts import paths, settings; print(paths.CONFIG); print(settings.path())"],
        env=env, text=True,
    ).splitlines()
    assert out == [str(tmp_path / "outra.config.json"), str(tmp_path / "outra.config.json")]


# --- the Preferences screen's routes -------------------------------------------------------

def test_the_routes_show_and_save_settings():
    page = settings_api.get_settings(None, {}, {})
    assert [g["key"] for g in page["groups"]][:2] == ["voce", "fora"]
    item = next(s for s in page["settings"] if s["key"] == "exclude_past_romance")
    assert item["value"] is True and item["is_default"] and "ex-parceiros" in item["label"]
    saved = settings_api.post_settings(None, {}, {"values": {"exclude_past_romance": False, "people_list_everyone": True, "circle_min_members": 12}})
    assert saved["changed"] == ["exclude_past_romance", "people_list_everyone", "circle_min_members"] and saved["apply"] == ["contacts circulos"]
    item = next(s for s in saved["settings"] if s["key"] == "exclude_past_romance")
    assert item["value"] is False and not item["is_default"]
    everyone_item = next(s for s in saved["settings"] if s["key"] == "people_list_everyone")
    assert everyone_item["value"] is True and not everyone_item["is_default"] and everyone_item["apply"] is None
    with pytest.raises(actions.BadRequest):
        settings_api.post_settings(None, {}, {"values": {"max_groups": 99}})
    with pytest.raises(actions.BadRequest):
        settings_api.post_settings(None, {}, {})
    from contacts.web import server
    assert {(verb, pattern.pattern) for verb, pattern, _ in server.ROUTES} >= {
        ("GET", "^/api/preferences$"), ("POST", "^/api/preferences$")}
    static = ROOT / "src" / "contacts" / "web" / "static"
    settings_js = (static / "views" / "settings.js").read_text()
    assert "#/preferences" in (static / "app.js").read_text()
    assert "contacts " not in settings_js and "uv run" not in settings_js and "reinicie" not in settings_js.lower()


def _base_with_mail(tmp_path, monkeypatch):
    """A small base: the owner wrote from two addresses, a third one carries his name, and a
    friend wrote once. -> (con, {address: id})"""
    from contacts import db

    db_path = tmp_path / "own.db"
    monkeypatch.setattr(db, "DB", db_path)
    monkeypatch.setattr(paths, "DB", db_path)
    con = sqlite3.connect(db_path)
    con.executescript(db.RAW_SCHEMA + db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.PEOPLE_SCHEMA
                      + identity._DERIVED_SCHEMA)
    ids = {}
    for n, email in enumerate(("dono@correio.example", "dono.antigo@provedor.example", "d.exemplo@trabalho.example",
                               "amiga@correio.example"), start=1):
        con.execute("INSERT INTO addresses(id, email, domain) VALUES (?, ?, ?)", (n, email, email.split("@")[1]))
        ids[email] = n
    for mid, sender in enumerate(("dono@correio.example", "dono.antigo@provedor.example", "d.exemplo@trabalho.example",
                                  "amiga@correio.example"), start=1):
        con.execute("INSERT INTO messages(id, ts, subject, body) VALUES (?, ?, 's', 'b')", (mid, 1700000000 + mid))
        con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, 'from', 'x')",
                    (mid, ids[sender]))
    con.executemany("INSERT INTO me(email, source, n_sent, confirmed) VALUES (?, ?, ?, ?)", [
        ("dono@correio.example", "seed", 40, 1), ("dono.antigo@provedor.example", "sent", 12, None),
        ("d.exemplo@trabalho.example", "name", 3, None)])
    con.commit()
    settings.save({"me": ["dono@correio.example"]})
    identity._derive(con)
    con.commit()
    return con, ids


def test_the_owner_sees_and_changes_his_own_addresses_on_the_preferences_screen(tmp_path, monkeypatch):
    from contacts.web import server

    con, _ids = _base_with_mail(tmp_path, monkeypatch)
    page = settings_api.get_own_addresses(con, {}, {})
    assert [(a["email"], a["state"], a["origin"], a["counts"]) for a in page["addresses"]] == [
        ("dono@correio.example", "mine", "seed", True),
        ("dono.antigo@provedor.example", "review", "sent", True),      # found in Sent: his until he says no
        ("d.exemplo@trabalho.example", "review", "name", False)]       # only his name: not his until he says yes
    assert page["seeds"] == ["dono@correio.example"] and page["needs_apply"] is False

    # Several at once, however they are separated; a wrong one writes nothing and is named.
    with pytest.raises(actions.BadRequest) as bad:
        settings_api.post_own_addresses(con, {}, {"action": "add", "emails": "novo@casa.example, nao-e-endereco"})
    assert bad.value.code == "invalid_email" and bad.value.extra["invalid"] == ["nao-e-endereco"]
    assert settings.get("me") == ["dono@correio.example"]
    added = settings_api.post_own_addresses(
        con, {}, {"action": "add", "emails": "Novo@Casa.example, amiga@correio.example\noutro@casa.example"})
    assert added["seeds"] == ["dono@correio.example", "novo@casa.example", "amiga@correio.example", "outro@casa.example"]
    assert {a["email"] for a in added["addresses"] if a["state"] == "mine"} == {
        "dono@correio.example", "novo@casa.example", "amiga@correio.example", "outro@casa.example"}
    assert added["needs_apply"] is True          # the friend's message does not count as his yet

    # "It's mine" on one that waited; "Not mine" on one that counted: both ask for the rebuild.
    yes = settings_api.post_own_addresses(con, {}, {"action": "mine", "email": "d.exemplo@trabalho.example"})
    assert next(a for a in yes["addresses"] if a["email"] == "d.exemplo@trabalho.example")["state"] == "mine"
    identity._derive(con)
    assert server._me_needs_identify(con) is False
    no = settings_api.post_own_addresses(con, {}, {"action": "not_mine", "email": "amiga@correio.example"})
    assert next(a for a in no["addresses"] if a["email"] == "amiga@correio.example")["state"] == "not_mine"
    assert "amiga@correio.example" not in settings.get("me")       # or the next identify would take it back
    assert no["needs_apply"] is True             # her message still counts as written by him
    identity._derive(con)
    assert server._me_needs_identify(con) is False
    assert con.execute("SELECT from_me FROM message_flags WHERE message_id = 4").fetchone()[0] == 0

    # One typed by mistake, in no message, is simply forgotten.
    gone = settings_api.post_own_addresses(con, {}, {"action": "not_mine", "email": "outro@casa.example"})
    assert "outro@casa.example" not in {a["email"] for a in gone["addresses"]}
    assert con.execute("SELECT COUNT(*) FROM me WHERE email = 'outro@casa.example'").fetchone()[0] == 0

    with pytest.raises(actions.BadRequest) as unknown:
        settings_api.post_own_addresses(con, {}, {"action": "mine", "email": "ninguem@lugar.example"})
    assert unknown.value.code == "unknown_address"
    with pytest.raises(actions.BadRequest):
        settings_api.post_own_addresses(con, {}, {"action": "apagar", "email": "dono@correio.example"})
    assert {(verb, pattern.pattern) for verb, pattern, _ in server.ROUTES} >= {
        ("GET", "^/api/preferences/me$"), ("POST", "^/api/preferences/me$")}
    con.close()


def test_the_last_address_of_the_owner_cannot_go_and_the_typed_list_never_empties(tmp_path, monkeypatch):
    con, _ids = _base_with_mail(tmp_path, monkeypatch)
    # The typed one goes: the address found in Sent takes its place in the typed list.
    settings_api.post_own_addresses(con, {}, {"action": "not_mine", "email": "dono@correio.example"})
    assert settings.get("me") == ["dono.antigo@provedor.example"]
    # Now only one address counts as his (the third only carries his name): it stays.
    with pytest.raises(actions.BadRequest) as last:
        settings_api.post_own_addresses(con, {}, {"action": "not_mine", "email": "dono.antigo@provedor.example"})
    assert last.value.code == "last_address"
    assert settings.get("me") == ["dono.antigo@provedor.example"]
    assert con.execute("SELECT confirmed FROM me WHERE email = 'dono.antigo@provedor.example'").fetchone()[0] is None
    con.close()


def test_saying_an_address_is_his_forgets_an_earlier_different_person(tmp_path, monkeypatch):
    from contacts import db

    con, _ids = _base_with_mail(tmp_path, monkeypatch)
    mine = db.identity_id(con, "email", "dono@correio.example")
    hers = db.identity_id(con, "email", "amiga@correio.example")
    other = db.identity_id(con, "email", "terceiro@correio.example")
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (1, 'me', 'Dono Exemplo', 1), (2, 'u2', 'Amiga Exemplo', 0)")
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, mine), (2, hers)])
    for a, b in ((mine, hers), (hers, other)):
        con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 0)", (min(a, b), max(a, b)))
    con.commit()
    settings_api.post_own_addresses(con, {}, {"action": "add", "emails": ["amiga@correio.example"]})
    left = con.execute("SELECT a, b FROM link_decisions").fetchall()
    assert left == [(min(hers, other), max(hers, other))]       # only the one about the owner goes
    con.close()


def test_the_preferences_screen_draws_the_owners_addresses_with_its_own_editor():
    static = ROOT / "src" / "contacts" / "web" / "static"
    settings_js = (static / "views" / "settings.js").read_text()
    editor = (static / "views" / "own_addresses.js").read_text()
    assert 's.key === "me"' in settings_js and "mountOwnAddresses" in settings_js
    assert "/api/preferences/me" in editor and '"/api/people/rebuild", { identify: true }' in settings_js
    assert "contacts " not in editor and "uv run" not in editor


# --- each rule follows its switch (campaigns: see test_campaigns.py) ------------------------

def test_online_lookups_follow_the_same_switches():
    assert [rule[0] for rule in enrich._left_out_rules()] == ["do_not_contact", "social_events"]
    settings.save({"blocked_as_do_not_contact": False, "exclude_past_romance": False})
    assert [rule[0] for rule in enrich._left_out_rules()] == ["do_not_contact"]   # "do not contact" always holds
    assert enrich._past_romance(None, 1) is False


def test_group_suggestions_follow_apps_and_channels():
    assert campaign_groups.allowed_sources() == set(campaign_groups.GROUP_SOURCES)
    settings.save({"apps_left": ["facebook"], "campaign_channels": ["email", "signal", "telegram"]})
    assert campaign_groups.allowed_sources() == {"signal", "telegram"}
    settings.save({"max_groups": 0, "group_fatigue_days": 15})
    assert campaign_groups.max_groups() == 0 and campaign_groups.group_fatigue_days() == 15


def _org_db():
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, is_me INTEGER DEFAULT 0);
        CREATE TABLE identities(id INTEGER PRIMARY KEY, kind TEXT, value TEXT);
        CREATE TABLE person_identities(person_id INTEGER, identity_id INTEGER);
        INSERT INTO people(id, name) VALUES (1, 'Cooperativa Verde Mar'), (2, 'Ana Souza');
        INSERT INTO identities VALUES (1, 'email', 'joana@verde.example'), (2, 'email', 'portaria@escola.example');
        INSERT INTO person_identities VALUES (1, 1), (2, 2);
    """)
    return con


def test_company_name_rules_take_the_users_words_and_can_be_switched_off():
    assert not orgs.business_name("Cooperativa Verde Mar") and not orgs.desk_address("portaria")
    assert orgs.name_rules(_org_db()) == 0
    settings.save({"org_name_words": ["cooperativa"], "org_desk_addresses": ["portaria"]})
    assert orgs.business_name("Cooperativa Verde Mar") and orgs.desk_address("portaria")
    assert orgs.name_rules(_org_db()) == 2
    settings.save({"org_name_rules": False})
    assert orgs.name_rules(_org_db()) == 0
    settings.save({"person_name_guard": False})
    assert orgs.person_name_guard(None) == 0                # off: nothing is read, nothing changes


def test_mailing_list_domains_are_extendable():
    assert not identity.is_machine("avisos@turma.example.org")
    settings.save({"mailing_list_domains": ["turma.example.org"]})
    assert identity.is_machine("avisos@turma.example.org")


def test_relay_addresses_are_never_people_and_the_list_is_extendable():
    assert identity.is_machine("usr-abc123def456@user.luma-mail.com")      # known relay, any subdomain
    assert identity.is_machine("x7k2p9q4r8@reply.airbnb.com")
    assert not identity.is_machine("ana@notluma-mail.com")                  # only the domain itself
    assert not identity.is_machine("ana-9f2k@mensagens.example.com")
    settings.save({"relay_domains": ["Mensagens.example.com"]})
    assert identity.is_machine("ana-9f2k@mensagens.example.com")


def _tweet(n, client, mention):
    return {"id": str(n), "client": client, "retweet_of": None, "reply_to": None, "mentions": [(mention, "x")],
            "ts": 1_500_000_000 + n, "text": f"oi @x número {n}", "quotes": [], "reply_status": None}


def test_twitter_bot_detection_is_a_switch():
    tweets = [_tweet(n, "IFTTT", str(100 + n)) for n in range(3)] + [_tweet(9, "Meu Robô", "200")]
    on = sources_twitter.judge_clients(tweets, "1", {"twitter_bot_sources": ["Meu Robô"]})
    assert on["IFTTT"]["bot"] and on["Meu Robô"]["reason"] == "config"
    off = sources_twitter.judge_clients(tweets, "1", {"twitter_bot_detection": False, "twitter_bot_sources": ["Meu Robô"]})
    assert not off["IFTTT"]["bot"] and off["Meu Robô"]["bot"]     # only the apps the user named
    assert not any(t["template"] is not None for t in tweets)


def test_closeness_circles_and_academic_domains_apply_live_without_restart():
    from contacts import circles, db, roles_estimate
    from contacts.web import data, server

    assert closeness.circle(15, 15) == "presentes"
    assert (closeness.CLOSE, closeness.PRESENT, closeness.PAST_PEAK) == (20, 8, 12)
    saved = settings.save({"closeness_close": 14, "closeness_present": 5, "closeness_past_peak": 10})
    assert saved["apply"] == []  # immediate: no restart, no recomputation
    assert (closeness.CLOSE, closeness.PRESENT, closeness.PAST_PEAK) == (14, 5, 10)
    assert closeness.circle(15, 15) == "proximos"
    assert data.circle(6, 6) == "presentes"
    assert data.circle(4, 11) == "passado"
    assert closeness.circles_sql()["proximos"] == "c.today >= 14"

    con = sqlite3.connect(":memory:")
    db.ddl(con, db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    con.execute("INSERT INTO people(id, uid, name, is_me, kind, n_in_personal, n_out) VALUES (1, 'p1', 'Ana', 0, 'pessoa', 5, 5)")
    con.execute("INSERT INTO closeness VALUES (1, 15.0, 15.0, '2025-01', '2026-01', '2025-01-01', '2026-01-01', 10)")
    assert server.get_meta(con, {}, {})["circles"] == {"close": 14, "present": 5, "past_peak": 10}
    assert data.map_points(con)["circles"] == {"close": 14, "present": 5, "past_peak": 10}
    assert data.home(con)["people"]["proximos"] == 1
    assert data.people_list(con, circle_key="proximos")[0] == 1
    con.close()

    assert circles.MIN_SIZE == 8
    settings.save({"circle_min_members": 15})
    assert circles.MIN_SIZE == 15

    assert not roles_estimate.academic_pattern().search("minhafacul.example")
    settings.save({"academic_domains": ["minhafacul."]})
    assert roles_estimate.academic_pattern().search("minhafacul.example")
    assert roles_estimate.ACADEMIC.search("minhafacul.example")


def test_closeness_direction_and_cap_preferences_bounds_and_apply():
    for key, default, low, high in (
        ("closeness_one_way_out_pct", 70, 0, 100),
        ("closeness_one_way_in_pct", 25, 0, 100),
        ("closeness_reply_days", 7, 0, 60),
        ("closeness_message_cap_words", 100, 20, 1000),
    ):
        spec = settings.BY_KEY[key]
        assert (spec.group, spec.kind, spec.default, spec.low, spec.high, spec.apply) == (
            "circulos", "int", default, low, high, "contacts circulos",
        )
        assert settings.validate(key, low) == low
        assert settings.validate(key, high) == high
        with pytest.raises(ValueError):
            settings.validate(key, low - 1)
        with pytest.raises(ValueError):
            settings.validate(key, high + 1)

        settings.save({key: default})
        new_val = low if default != low else high
        saved = settings_api.post_settings(None, {}, {"values": {key: new_val}})
        assert saved["changed"] == [key]
        assert saved["apply"] == ["contacts circulos"]
        assert [st["step"] for st in saved["apply_steps"]] == ["circulos"]


def test_settings_and_closeness_labels_translate_to_english(monkeypatch):
    from contacts import i18n
    from contacts.web import updates_api

    with i18n.using("en"):
        described = {s["key"]: s for s in settings.describe()}
        assert described["me"]["label"] == "Your email addresses"
        assert described["me"]["example"] == "you@example.com"
        assert described["me"]["apply_label"] == "re-identifying your addresses and rebuilding people"
        assert described["interface_language"]["label"] == "Interface language"
        assert dict((c["value"], c["label"]) for c in described["interface_language"]["choices"]) == {
            "auto": "automatic", "pt": "Portuguese", "en": "English", "it": "Italian", "es": "Spanish"}
        assert described["online.gravatar"]["label"] == "Gravatar"
        assert described["online.website"]["label"] == "Personal website"
        assert described["people_list_everyone"]["label"] == (
            "In the people list, also show contacts who never exchanged direct messages with you"
        )
        assert described["closeness_one_way_out_pct"]["label"] == "Weight of a day when only you wrote, with no reply (%)"
        assert described["closeness_one_way_in_pct"]["label"] == "Weight of a day when only they wrote, with no reply (%)"
        assert described["closeness_reply_days"]["label"] == "Days to count as an answered exchange"
        assert described["closeness_message_cap_words"]["label"] == "Word cap counted per message"

        with pytest.raises(ValueError, match=r"^unknown setting: nope$"):
            settings.validate("nope", 1)
        with pytest.raises(ValueError, match=r"use yes or no"):
            settings.validate("blocked_as_do_not_contact", "yes")
        with pytest.raises(ValueError, match=r"use a whole number"):
            settings.validate("campaign_fatigue_days", "thirty")
        with pytest.raises(ValueError, match=r"between 0 and 365"):
            settings.validate("campaign_fatigue_days", 999)
        with pytest.raises(ValueError, match=r"use text"):
            settings.validate("default_region", 123)
        with pytest.raises(ValueError, match=r"choose from "):
            settings.validate("language", "xx")
        with pytest.raises(ValueError, match=r"Country for your phone numbers: invalid value \(BRASIL\)"):
            settings.validate("default_region", "Brasil")
        with pytest.raises(ValueError, match=r"use a list"):
            settings.validate("org_name_words", 42)
        with pytest.raises(ValueError, match=r"pombo is not an option"):
            settings.validate("campaign_channels", ["pombo"])
        with pytest.raises(ValueError, match=r"value too long"):
            settings.validate("org_name_words", ["x" * 201])
        with pytest.raises(ValueError, match=r'"Present" must start below "Close"'):
            settings.save({"closeness_present": 25})
        with pytest.raises(ValueError, match=r"expected \{setting: value\}"):
            settings.save("not-a-dict")

        # settings_api routes in English
        page = settings_api.get_settings(None, {}, {})
        assert page["groups"][0]["label"] == "You"
        assert "addresses, language and country" in page["groups"][0]["help"]
        saved = settings_api.post_settings(None, {}, {"values": {"circle_min_members": 12}})
        assert saved["apply_steps"] == [
            {"step": "circulos", "label": "Recompute circles and ties", "online": False}]
        with pytest.raises(actions.BadRequest, match="nothing to save"):
            settings_api.post_settings(None, {}, {})
        with pytest.raises(actions.BadRequest, match="no steps to apply"):
            settings_api.post_apply_settings(None, {}, {})
        with pytest.raises(actions.BadRequest, match="unknown step: bogus"):
            settings_api.post_apply_settings(None, {}, {"steps": ["bogus"]})

        seen_labels = []
        monkeypatch.setattr(updates_api, "start_steps", lambda steps, label, **kw: seen_labels.append(label) or {"job": "1"})
        settings_api.post_apply_settings(None, {}, {"steps": ["circulos"]})
        settings_api.post_apply_settings(None, {}, {"steps": ["circulos", "orgs_regras"]})
        assert seen_labels == ["Circles", "apply changes (2 steps)"]

        # closeness circle labels & hints in English
        assert [closeness.circle_label(k) for k in closeness.CIRCLE_KEYS] == ["close", "present", "distant", "past"]
        assert closeness.circle_hint("proximos") == "very present today"
        assert closeness.circle_hint("passado") == "were close once, not now"

    # Module-level tables stay in Portuguese msgids and Portuguese resumes outside `using("en")`
    assert settings.GROUPS[0][1] == "Você"
    assert closeness.circle_label("presentes") == "presentes"
    assert closeness.circle_hint("proximos") == "muito presentes hoje"


def test_applying_archive_language_changes_reslices_message_bodies(tmp_path, monkeypatch):
    from contacts import db, i18n, ingest, paths
    from contacts.web import updates_api

    db_path = tmp_path / "recut.db"
    monkeypatch.setattr(db, "DB", db_path)
    monkeypatch.setattr(paths, "DB", db_path)
    con = sqlite3.connect(db_path)
    con.executescript(
        db.RAW_SCHEMA + db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.PEOPLE_SCHEMA + identity._DERIVED_SCHEMA
    )
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (1, 'me', 'Owner', 1), (2, 'u2', 'Marco', 0)")
    body = "Ciao, ci vediamo domani!\n\nIl giorno 12 mar 2024 Marco Rossi <m@x.example> ha scritto:\n> Vecchio testo"
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new, body_kind) VALUES (1, 1700000000, 's', ?, ?, 'plain')",
                (body, body))
    db.set_meta(con, "body_new_langs", "pt")
    db.set_meta(con, "people_built_at", 1700000000)
    con.commit()

    saved = settings_api.post_settings(con, {}, {"values": {"data_languages": ["pt", "it"]}})
    assert any(s["step"] == "atualizar_rapido" for s in saved["apply_steps"])
    assert ingest.body_new_stale(con) is True

    with i18n.using("en"):
        status_by_key = {s["key"]: s for s in updates_api.steps_status(con)}
        assert status_by_key["pessoas"]["status"] == "desatualizado"
        assert status_by_key["pessoas"]["detail"] == "archive languages changed"

    monkeypatch.setattr(updates_api, "_main_base", lambda: False)
    monkeypatch.setattr(updates_api.data, "optional", lambda _name: None)
    from contacts import cli
    monkeypatch.setattr(cli, "main", lambda _argv=None: None)

    updates_api.run_step(con, "atualizar_rapido")
    new_body = con.execute("SELECT body_new FROM messages WHERE id = 1").fetchone()[0]
    assert "Ciao, ci vediamo domani!" in new_body and "Vecchio testo" not in new_body
    assert ingest.body_new_stale(con) is False
    con.close()


def test_voice_preferences_default_off_and_only_offer_installed_models(monkeypatch):
    from contacts import i18n, voice_engine

    assert settings.get("voice_auto") is False
    assert settings.get("voice_model") == "auto"

    monkeypatch.setattr(voice_engine, "installed_models", lambda **kw: ["small", "tiny"])
    page = settings_api.get_settings(None, {}, {})
    vm = next(s for s in page["settings"] if s["key"] == "voice_model")
    va = next(s for s in page["settings"] if s["key"] == "voice_auto")
    assert va["value"] is False and va["is_default"] is True
    assert [c["value"] for c in vm["choices"]] == ["auto", "small", "tiny"]
    assert "Melhor instalado (small)" == vm["choices"][0]["label"]
    assert '"Melhor instalado"' in vm["help"] and "Automática" not in vm["help"]
    raw_vm = next(s for s in settings.describe() if s["key"] == "voice_model")
    assert raw_vm["choices"][0] == {"value": "auto", "label": "Melhor instalado"}

    # If the owner previously chose "base" and later deleted it from disk, Preferences keeps showing it as missing
    settings.save({"voice_model": "base"})
    page2 = settings_api.get_settings(None, {}, {})
    vm2 = next(s for s in page2["settings"] if s["key"] == "voice_model")
    assert [c["value"] for c in vm2["choices"]] == ["auto", "small", "tiny", "base"]
    assert "não encontrado" in vm2["choices"][-1]["label"]

    with i18n.using("en"):
        page_en = settings_api.get_settings(None, {}, {})
        vm_en = next(s for s in page_en["settings"] if s["key"] == "voice_model")
        assert "Best installed (small)" == vm_en["choices"][0]["label"]
        assert '"Best installed"' in vm_en["help"] and "Automatic" not in vm_en["help"]
        raw_vm_en = next(s for s in settings.describe() if s["key"] == "voice_model")
        assert raw_vm_en["choices"][0] == {"value": "auto", "label": "Best installed"}
        assert "not found on this computer" in vm_en["choices"][-1]["label"]


# --- nobody's name in the code --------------------------------------------------------------

# sha256 of lowercase, accent-free tokens that identify the person this software was first
# written for (names, e-mail, companies, institutions). Hashes, so this file names nobody either.
DENYLIST = {
    "03737f6645476aff6228302a268408624f78a14347c4df36f0ad0f6e80870722",
    "1f3da5dfe9dc3813c014be6b12b43e65f791f825e4fb16b5c978f68efd158284",
    "382ede078e7d2d9dabfba7df2e21cef593215cd577c57470d1e6cdc5db788683",
    "3c6dc9e33647dc069a7e31ce50f0d026168e67a9911756dfe35aa50e5473e8fc",
    "a2df75158dca5bff6de2ae7c7c253e7a9ead9537893c96d918ddd7d8c9cabeb4",
    "c6d5d2426b365c13c22185528d69214cf258cd278e58bb42aff0f2afe9331caf",
    "df0955254ca72feac8d1843bc9f2ef0d9dc98abd5d21eb5b8f31f74092a990e3",
    "fa5d0bef81819038f265607347c4a8e71824ca9a7586f381edcfb0ca04f884e7",
}
CODE = (".py", ".js", ".html", ".css", ".md", ".toml", ".json")   # .json: the catalogs (locales/)


def _tokens(text: str) -> set[str]:
    flat = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return set(re.findall(r"[a-z0-9]+", flat))


def test_the_code_names_nobody():
    found = []
    for folder in ("src", "tests", "docs"):
        for file in sorted((ROOT / folder).rglob("*")):
            if file.suffix not in CODE or "__pycache__" in file.parts:
                continue
            for token in _tokens(file.read_text(errors="ignore")):
                if hashlib.sha256(token.encode()).hexdigest() in DENYLIST:
                    found.append(f"{file.relative_to(ROOT)} (token de {len(token)} letras)")
    for file in ("README.md", "CLAUDE.md", "pyproject.toml"):
        if (ROOT / file).is_file() and any(hashlib.sha256(t.encode()).hexdigest() in DENYLIST
                                           for t in _tokens((ROOT / file).read_text(errors="ignore"))):
            found.append(file)
    assert not found, "termos que identificam uma pessoa real: " + ", ".join(found)


# --- reading it in loops, and a file with a mistake in it -----------------------------------

def _write(**values):
    """As another program does: each time at another moment. The clock of Windows moves every 15 ms
    or so, and two writes of this test, of the same size, could fall in one."""
    before = paths.CONFIG.stat().st_mtime_ns if paths.CONFIG.exists() else 0
    paths.CONFIG.write_text(json.dumps(values), encoding="utf-8")
    now = max(paths.CONFIG.stat().st_mtime_ns, before + 10**7)
    os.utime(paths.CONFIG, ns=(now, now))


def test_work_that_asks_in_loops_looks_at_the_file_once(monkeypatch):
    _write(max_groups=2)
    looks = []
    path = settings.path
    monkeypatch.setattr(settings, "path", lambda: looks.append(1) or path())
    with settings.held():
        assert [settings.get("max_groups") for _ in range(500)] == [2] * 500
        assert len(looks) == 1
        settings.save({"max_groups": 3})          # saved by this program: seen at once
        assert settings.get("max_groups") == 3
    _write(max_groups=4)                          # by another program: the next request sees it
    with settings.held():
        assert settings.get("max_groups") == 4
        _write(max_groups=5)
        with settings.held():                     # and a long job, within a second
            monkeypatch.setattr(settings, "HELD_SECONDS", 0.0)
            settings._held.seen = None
            assert settings.get("max_groups") == 5
            _write(max_groups=6)
            assert settings.get("max_groups") == 6
    _write(max_groups=7)
    assert settings.get("max_groups") == 7        # outside, every call looks


def test_a_change_saved_by_another_thread_shows_inside_held():
    import threading

    _write(max_groups=2)
    with settings.held():
        assert settings.get("max_groups") == 2
        other = threading.Thread(target=settings.save, args=({"max_groups": 9},))
        other.start()
        other.join()
        assert settings.get("max_groups") == 9


def test_another_base_opened_inside_held_brings_its_own_preferences(tmp_path, monkeypatch):
    _write(max_groups=2)
    other = tmp_path / "other.json"
    other.write_text('{"max_groups": 8}', encoding="utf-8")
    with settings.held():
        assert settings.get("max_groups") == 2
        monkeypatch.setattr(paths, "CONFIG", other)
        assert settings.get("max_groups") == 8


def test_a_file_with_a_typing_mistake_is_kept_when_preferences_are_saved():
    """One comma lost by hand must not cost the addresses and keys written in the file."""
    broken = '{"me": ["dono@mail.example"] "online": {"some_key": "abc"}}'
    paths.CONFIG.write_text(broken, encoding="utf-8")
    assert settings.get("me") == []
    settings.save({"max_groups": 1})
    assert json.loads(paths.CONFIG.read_text())["max_groups"] == 1
    kept = list(paths.CONFIG.parent.glob("config.unreadable-*.json"))
    assert [k.read_text(encoding="utf-8") for k in kept] == [broken]
    if os.name != "nt":   # permission bits are a Unix notion
        assert kept[0].stat().st_mode & 0o077 == 0
    settings.save({"max_groups": 2})              # a good file leaves no more copies
    assert len(list(paths.CONFIG.parent.glob("config.unreadable-*.json"))) == 1


def test_a_file_saved_by_notepad_is_read():
    """Notepad may put a byte order mark first; older versions wrote the system's encoding."""
    paths.CONFIG.write_bytes(b"\xef\xbb\xbf" + '{"me": ["dono@mail.example"]}'.encode())
    assert settings.get("me") == ["dono@mail.example"]


def test_preferences_with_any_letter_are_saved_where_the_system_is_not_utf8(tmp_path):
    import subprocess
    import sys

    cfg = tmp_path / "sub" / "config.json"
    code = ("from contacts import settings; settings.save({'org_name_words': ['кооператив', 'armazém']}); "
            "settings.reset_cache(); print(ascii(settings.get('org_name_words')))")
    env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "CONTACTS_CONFIG": str(cfg)}
    code = code.encode("ascii", "backslashreplace").decode()
    out = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
    assert out.returncode == 0, out.stderr[-400:]
    assert out.stdout.strip() == ascii(["кооператив", "armazém"])


def test_the_check_of_disguised_data_reads_a_file_saved_by_notepad(tmp_path):
    """The same rule reads the preferences everywhere: the check that nothing private is in the
    disguised data looks for the owner's addresses and keys however the file was saved."""
    from contacts import shape

    file = tmp_path / "config.json"
    wanted = {"language": "en", "default_region": "GB", "my_emails": ["nina@owner.example"]}
    for encoding in ("utf-8", "utf-8-sig"):
        file.write_text(json.dumps(wanted), encoding=encoding)
        assert ("my_emails", "nina@owner.example") in list(shape._iter_config_secrets(file)), encoding
        assert shape._read_owner_codes(file, None, None) == ("en", "GB"), encoding
