"""Online enrichment on synthetic people, through a fake web. Nothing here reaches the network."""

import argparse
import hashlib
import http.server
import json
import socket
import sqlite3
import threading

import pytest

from contacts import classify, db, enrich, people, tags

REAL_FETCH = enrich.http_fetch
REAL_GETADDRINFO = socket.getaddrinfo
ON = {"online": {"gravatar": True, "github": True, "website": True}}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the network")

    monkeypatch.setattr(enrich, "http_fetch", refuse)
    monkeypatch.setattr(enrich.socket, "getaddrinfo", refuse)


class FakeWeb:
    """Answers by URL prefix; records every request."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def __call__(self, url, headers, timeout, max_bytes):
        self.calls.append((url, dict(headers)))
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                return answer(url) if callable(answer) else answer
        return enrich.Response(404, b"", url)

    @property
    def urls(self):
        return [url for url, _ in self.calls]


class FakeTime:
    def __init__(self, now=1_800_000_000.0):
        self.now = now
        self.slept = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def ok(body, url="", headers=None):
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    return enrich.Response(200, data, url, headers or {})


def make_db():
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.PEOPLE_SCHEMA + db.RAW_SCHEMA + """
        CREATE TABLE message_flags (message_id INTEGER, from_me, is_spam, is_bulk, is_draft, n_rcpt);
        CREATE TABLE address_stats (address_id INTEGER, n_in_personal, n_out);
        CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL);
        INSERT INTO people(id, uid, name, is_me) VALUES
            (1, 'pana', 'Ana Souza', 0), (2, 'pbeto', 'Beto Lima', 0), (3, 'pme', 'Eu', 1), (4, 'pcaio', 'Caio', 0);
        INSERT INTO identities(id, kind, value) VALUES
            (1, 'email', 'ana@example.com'), (2, 'email', 'ana.souza@example.org'),
            (3, 'email', 'beto@example.net'), (4, 'email', 'eu@example.com'), (5, 'phone', '+5511987654321');
        INSERT INTO person_identities VALUES (1, 1), (1, 2), (2, 3), (3, 4), (4, 5);
        INSERT INTO closeness VALUES (1, 80, 90), (2, 10, 70), (3, 100, 100), (4, 50, 50);
        INSERT INTO addresses(id, email, domain) VALUES
            (1, 'ana@example.com', 'example.com'), (2, 'ana.souza@example.org', 'example.org'),
            (3, 'beto@example.net', 'example.net');
        INSERT INTO address_stats VALUES (1, 5, 5), (2, 50, 40), (3, 3, 3);
    """)
    return con


def sha(email):
    return hashlib.sha256(email.encode()).hexdigest()


GRAVATAR_ANA = {
    "hash": sha("ana.souza@example.org"), "display_name": "Ana Souza", "profile_url": "https://gravatar.com/anasouza",
    "avatar_url": "https://0.gravatar.com/avatar/abc", "location": "Lisboa", "description": "Pesquisadora  de\nvisão",
    "job_title": "Professora", "company": "Universidade Exemplo",
    "verified_accounts": [
        {"service_type": "mastodon", "service_label": "Mastodon", "url": "https://mastodon.example/@ana", "is_hidden": False},
        {"service_type": "tumblr", "service_label": "Tumblr", "url": "https://ana.tumblr.example", "is_hidden": True},
    ],
}


def test_a_provider_that_is_off_sends_nothing_and_says_how_to_turn_it_on(capsys):
    con, web = make_db(), FakeWeb()
    for config in ({}, {"online": {"gravatar": "yes"}}, {"online": {"github": True}}):
        counts = enrich.enrich(con, "gravatar", config=config, fetch=web, sleep=FakeTime().sleep)
        assert counts["sent"] is False
    assert web.calls == []
    assert con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM person_enrichment").fetchone()[0] == 0
    # Ana (two emails) and Beto would be asked; Caio has no email; the owner is never looked up.
    assert (counts["to_query"], counts["inputs"], counts["without_input"]) == (2, 3, 1)
    out = capsys.readouterr().out
    assert "desligado" in out and '"online": {"gravatar": true}' in out and "SHA-256" in out


def test_dry_run_sends_nothing_even_when_on():
    con, web = make_db(), FakeWeb()
    counts = enrich.enrich(con, "github", dry_run=True, config=ON, fetch=web)
    assert web.calls == [] and counts["to_query"] == 2 and counts["sent"] is False


def test_gravatar_sends_only_hashes_and_keeps_the_public_profile():
    con, t = make_db(), FakeTime()
    web = FakeWeb({f"https://api.gravatar.com/v3/profiles/{sha('ana.souza@example.org')}": ok(GRAVATAR_ANA)})
    counts = enrich.enrich(con, "gravatar", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert (counts["found"], counts["none"], counts["failed"]) == (1, 1, 0)
    # Ana's most used address is asked first and answers, so her other one is never sent.
    assert web.urls == [f"https://api.gravatar.com/v3/profiles/{sha(e)}"
                        for e in ("ana.souza@example.org", "beto@example.net")]
    assert all("@" not in url and "example" not in url for url in web.urls)
    assert sum(t.slept) >= enrich.Gravatar().interval(ON)  # paced
    log = con.execute("SELECT provider, what, person_uid, status FROM outbound_log ORDER BY id").fetchall()
    assert [(p, uid, s) for p, _, uid, s in log] == [("gravatar", "pana", "200"), ("gravatar", "pbeto", "404")]
    for _, what, _, _ in log:
        assert what.startswith("SHA-256 de um e-mail") and "@" not in what and "example" not in what
    rows = con.execute("SELECT field, value, url FROM person_enrichment WHERE uid = 'pana' ORDER BY rowid").fetchall()
    assert ("name", "Ana Souza", "https://gravatar.com/anasouza") in rows
    assert ("bio", "Pesquisadora de visão", "https://gravatar.com/anasouza") in rows
    assert ("org", "Universidade Exemplo", "https://gravatar.com/anasouza") in rows
    assert ("account", "https://mastodon.example/@ana", "https://mastodon.example/@ana") in rows
    assert ("photo", "https://0.gravatar.com/avatar/abc", "https://0.gravatar.com/avatar/abc") in rows
    assert not any("tumblr" in url for _, _, url in rows)  # hidden by the person
    assert con.execute("SELECT uid, status FROM enrich_runs ORDER BY uid").fetchall() == [
        ("pana", "found"), ("pbeto", "none")]


def test_what_the_owner_says_during_a_run_holds_for_whoever_is_still_to_come(monkeypatch, capsys):
    con, t = limits_db(), FakeTime()

    def first_answer(url):                  # while Iara is looked up, the owner says no to Ana
        con.execute("INSERT INTO do_not_contact(identity_id, reason) VALUES (1, 'pediu')")
        return ok({})

    web = FakeWeb({f"https://api.gravatar.com/v3/profiles/{sha('iara@example.com')}": first_answer})
    enrich.enrich(con, "gravatar", limit=3, config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert [u for (u,) in con.execute("SELECT person_uid FROM outbound_log")] == ["piara", "pjoao"]
    # And the provider turned off in Preferences stops the run.
    con, config = make_db(), dict(ON)
    monkeypatch.setattr(enrich, "load_config", lambda: dict(config))
    web = FakeWeb({"https://api.gravatar.com/": lambda _url: config.pop("online") and ok({})})
    counts = enrich.enrich(con, "gravatar", uid=None, fetch=web, sleep=t.sleep, clock=t.clock)
    assert counts["to_query"] == 2
    assert [u for (u,) in con.execute("SELECT DISTINCT person_uid FROM outbound_log")] == ["pana"]
    assert "foi desligado" in capsys.readouterr().out


def test_people_already_looked_up_are_not_asked_again_until_something_changes():
    con, t = make_db(), FakeTime()
    web = FakeWeb({f"https://api.gravatar.com/v3/profiles/{sha('ana.souza@example.org')}": ok(GRAVATAR_ANA)})
    run = lambda: enrich.enrich(con, "gravatar", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)  # noqa: E731
    run()
    assert len(web.calls) == 2
    assert run()["up_to_date"] == 2 and len(web.calls) == 2
    con.execute("INSERT INTO identities(id, kind, value) VALUES (6, 'email', 'beto.lima@example.net')")
    con.execute("INSERT INTO person_identities VALUES (2, 6)")
    assert run()["to_query"] == 1                       # Beto has a new address
    assert len(web.calls) == 4                          # both of his addresses, nobody else
    t.now += (enrich.REFRESH_DAYS + 1) * 86400
    assert run()["to_query"] == 2                       # a year later, everyone again


def test_github_finds_the_account_by_commit_email_with_a_token():
    con, t = make_db(), FakeTime()
    config = {"online": {"github": True, "github_token": "tok123"}}
    web = FakeWeb({
        "https://api.github.com/search/users": ok({"total_count": 0, "items": []}),
        "https://api.github.com/search/commits": ok({"total_count": 3, "items": [{"author": {"login": "anasouza"}}]}),
        "https://api.github.com/users/anasouza": ok({
            "login": "anasouza", "html_url": "https://github.com/anasouza", "name": "Ana Souza", "company": "@Acme",
            "blog": "anasouza.dev", "location": "Porto", "bio": None, "twitter_username": "ana_s"}),
    })
    counts = enrich.enrich(con, "github", uid="pana", config=config, fetch=web, sleep=t.sleep, clock=t.clock)
    assert counts["found"] == 1
    assert [url.split("?")[0] for url in web.urls] == [
        "https://api.github.com/search/users", "https://api.github.com/search/commits",
        "https://api.github.com/users/anasouza"]
    assert all(h["Authorization"] == "Bearer tok123" and h["X-GitHub-Api-Version"] for _, h in web.calls)
    rows = set(con.execute("SELECT field, value, url FROM person_enrichment WHERE uid = 'pana'"))
    assert rows == {
        ("name", "Ana Souza", "https://github.com/anasouza"), ("org", "Acme", "https://github.com/anasouza"),
        ("location", "Porto", "https://github.com/anasouza"),
        ("website", "https://anasouza.dev", "https://anasouza.dev"),
        ("account", "https://github.com/anasouza", "https://github.com/anasouza"),
        ("account", "https://x.com/ana_s", "https://x.com/ana_s")}
    whats = [w for (w,) in con.execute("SELECT what FROM outbound_log")]
    assert whats[0].startswith("e-mail em claro") and not any("@" in w or "example" in w for w in whats)


def test_a_long_rate_limit_stops_the_run_and_it_resumes_later(capsys):
    con, t = make_db(), FakeTime()
    limited = enrich.Response(429, b"{}", "", {"x-ratelimit-reset": str(int(t.now) + 7200)})
    web = FakeWeb({"https://api.gravatar.com/": limited})
    counts = enrich.enrich(con, "gravatar", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert len(web.calls) == 1 and counts["found"] == counts["none"] == 0
    assert con.execute("SELECT COUNT(*) FROM enrich_runs").fetchone()[0] == 0   # nobody marked as done
    assert con.execute("SELECT status FROM outbound_log").fetchall() == [("429",)]
    assert "mais tarde" in capsys.readouterr().out
    web.routes = {}
    assert enrich.enrich(con, "gravatar", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)["none"] == 2


def test_a_short_rate_limit_is_waited_out():
    con, t = make_db(), FakeTime()
    answers = iter([enrich.Response(429, b"", "", {"retry-after": "30"})])
    web = FakeWeb({"https://api.gravatar.com/": lambda url: next(answers, enrich.Response(404, b"", url))})
    counts = enrich.enrich(con, "gravatar", uid="pbeto", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert counts["none"] == 1 and len(web.calls) == 2 and max(t.slept) >= 30


SECONDARY = b'{"message": "You have exceeded a secondary rate limit. Please wait a few minutes."}'


def test_githubs_secondary_rate_limit_is_waited_out_by_its_retry_after():
    con, t = make_db(), FakeTime()
    # A 403 with retry-after while the hourly quota still has room: its reset is the hour's, not the wait.
    limited = enrich.Response(403, SECONDARY, "", {"retry-after": "90", "x-ratelimit-remaining": "25",
                                                    "x-ratelimit-reset": str(int(t.now) + 3000)})
    answers = iter([limited])
    web = FakeWeb({"https://api.github.com/": lambda url: next(answers, enrich.Response(404, b"", url))})
    counts = enrich.enrich(con, "github", uid="pbeto", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert (counts["none"], counts["failed"]) == (1, 0)
    assert web.urls[0] == web.urls[1] and len(web.calls) == 3      # asked again, then the commit search
    assert 90 <= max(t.slept) < 3000


def test_githubs_secondary_rate_limit_twice_stops_the_run(capsys):
    con, t = make_db(), FakeTime()
    limited = enrich.Response(403, SECONDARY, "", {"x-ratelimit-remaining": "20"})   # no retry-after: a minute
    web = FakeWeb({"https://api.github.com/": limited})
    counts = enrich.enrich(con, "github", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert len(web.calls) == 2 and 60 <= max(t.slept) < 120
    assert (counts["none"], counts["failed"]) == (0, 0)
    assert con.execute("SELECT COUNT(*) FROM enrich_runs").fetchone()[0] == 0   # nobody marked: resumes later
    assert "mais tarde" in capsys.readouterr().out


def test_a_website_403_is_a_refusal_not_a_rate_limit():
    con, t = website_db(), FakeTime()
    web = FakeWeb({
        "https://anasouza.dev/robots.txt": ok(b"User-agent: *\nAllow: /\n"),
        "https://anasouza.dev": enrich.Response(403, b"rate limit", "", {"retry-after": "600"}),
    })
    counts = enrich.enrich(con, "website", uid="pana", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert web.urls == ["https://anasouza.dev/robots.txt", "https://anasouza.dev"]
    assert counts["none"] == 1 and max(t.slept, default=0) < 600


def limits_db():
    """make_db plus people the owner's limits keep out of online lookups, all closer than
    anyone else, and two who stay in: a current romance, and someone the owner called a
    friend although the model guessed a past romance."""
    con = make_db()
    con.executescript(db.SOCIAL_SCHEMA + tags.SCHEMA + classify.PROFILE_SCHEMA + """
        CREATE TABLE do_not_contact (identity_id INTEGER PRIMARY KEY, reason TEXT, uid TEXT, created_at INTEGER);
        INSERT INTO people(id, uid, name, is_me) VALUES
            (5, 'pdani', 'Dani', 0), (6, 'pelis', 'Elis', 0), (7, 'pfabi', 'Fabi', 0), (8, 'pgabi', 'Gabi', 0),
            (9, 'phelo', 'Helo', 0), (10, 'piara', 'Iara', 0), (11, 'pjoao', 'Joao', 0);
        INSERT INTO identities(id, kind, value) VALUES
            (10, 'email', 'dani@example.com'), (11, 'email', 'elis@example.com'), (12, 'twitter', '1001'),
            (13, 'email', 'fabi@example.com'), (14, 'facebook', 'fabi.example'), (15, 'email', 'gabi@example.com'),
            (16, 'email', 'helo@example.com'), (17, 'email', 'iara@example.com'), (18, 'email', 'joao@example.com');
        INSERT INTO person_identities VALUES (5, 10), (6, 11), (6, 12), (7, 13), (7, 14), (8, 15), (9, 16),
            (10, 17), (11, 18);
        INSERT INTO closeness VALUES (5, 99, 99), (6, 98, 98), (7, 97, 97), (8, 96, 96), (9, 95, 95),
            (10, 85, 85), (11, 75, 75);
        INSERT INTO do_not_contact(identity_id, reason) VALUES (10, 'pediu');
        INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref) VALUES
            ('twitter', 'block', NULL, 12, 'out', 0, 'block:1001'),
            ('facebook', 'mute', NULL, 14, 'out', 0, 'mute:fabi');
        INSERT INTO person_tags VALUES (15, 'romance', 0.9, 0.1, 'm', 'h', 0), (17, 'romance', 0.9, 0.9, 'm', 'h', 0),
            (18, 'romance', 0.8, 0.1, 'm', 'h', 0);
        INSERT INTO profile_overrides(anchor, roles) VALUES (16, '{"conjuge_ou_namoro": "passado"}'),
            (18, '{"amigo": "atual"}');
    """)
    return con


def test_do_not_contact_blocked_muted_and_past_romances_are_never_looked_up():
    con = limits_db()
    # The limit counts only the people kept, so the five left out do not eat it.
    assert enrich.targets(con, 3) == [(10, "piara"), (1, "pana"), (11, "pjoao")]
    assert enrich.targets(con, None) == [(10, "piara"), (1, "pana"), (11, "pjoao"), (4, "pcaio"), (2, "pbeto")]
    assert enrich.targets(con, 0) == []
    reasons = {uid: enrich.left_out(con, pid) for pid, uid in con.execute("SELECT id, uid FROM people WHERE id >= 5")}
    shut = "bloqueada ou silenciada por você numa rede social"
    assert reasons == {"pdani": "marcada como não contatar", "pelis": shut, "pfabi": shut, "pgabi": "relacionamento passado",
                       "phelo": "relacionamento passado", "piara": None, "pjoao": None}


def test_blocks_on_signal_and_whatsapp_keep_people_out_of_lookups_too():
    # The Signal and WhatsApp importers write 'block' events as well; any source counts here
    # (campaigns.suggest counts only Twitter's, which is the owner's call, not this module's).
    con = limits_db()
    con.executescript("""
        INSERT INTO people(id, uid, name, is_me) VALUES (12, 'pkaio', 'Kaio', 0), (13, 'plara', 'Lara', 0);
        INSERT INTO identities(id, kind, value) VALUES (19, 'phone', '+5511900000001'), (20, 'phone', '+5511900000002');
        INSERT INTO person_identities VALUES (12, 19), (13, 20);
        INSERT INTO closeness VALUES (12, 90, 90), (13, 89, 89);
        INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES
            ('signal', 'block', NULL, 19, 'out'), ('whatsapp', 'block', NULL, 20, 'out');
    """)
    assert enrich.targets(con, 3) == [(10, "piara"), (1, "pana"), (11, "pjoao")]
    shut = "bloqueada ou silenciada por você numa rede social"
    assert enrich.left_out(con, 12) == shut and enrich.left_out(con, 13) == shut


def test_one_of_them_asked_for_by_uid_is_refused_and_told_why(capsys):
    con, t, web = limits_db(), FakeTime(), FakeWeb()
    for uid in ("pdani", "pelis", "pfabi", "pgabi", "phelo"):
        counts = enrich.enrich(con, "github", uid=uid, config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
        assert counts["people"] == 0
    assert web.calls == [] and con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == 0
    out = capsys.readouterr().out
    assert out.count("fica fora das consultas online") == 5 and "relacionamento passado" in out
    assert enrich.targets(con, None, uid="piara") == [(10, "piara")]
    assert enrich.enrich(con, "github", limit=2, dry_run=True, config=ON)["to_query"] == 2   # Iara and Ana


SIGNATURE = "Abraço,\n--\nAna Souza\nhttps://AnaSouza.dev/\nhttp://192.168.0.10/admin\n"


def add_mail(con, mid, address_id, body):
    con.execute("INSERT INTO messages(id, body) VALUES (?, ?)", (mid, body))
    con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, address_id))
    con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 1)", (mid,))


def website_db():
    con = make_db()
    add_mail(con, 1, 2, "Oi!\n" + SIGNATURE + "\n> Eu\n> www.quoted-site.example.com\n")
    add_mail(con, 2, 2, "Combinado.\n" + SIGNATURE)
    add_mail(con, 3, 3, "Valeu\nBeto\nwww.betolima.com.br\nhttp://www.antivirus-footer.com")
    add_mail(con, 4, 3, "Veja https://news.example.net/artigo\nBeto\nwww.betolima.com.br")
    for n in range(12):  # a footer that a dozen senders carry is nobody's site
        con.execute("INSERT INTO addresses(id, email, domain) VALUES (?, ?, 'example.com')", (100 + n, f"x{n}@example.com"))
        for k in range(2):
            add_mail(con, 1000 + 10 * n + k, 100 + n, "ok\nhttp://www.antivirus-footer.com")
    return con


def test_website_visits_only_signature_sites_and_honours_robots_txt():
    con, t = website_db(), FakeTime()
    page = ('<html><head><meta charset="iso-8859-1"><title>Ana Souza</title>'
            '<meta name="description" content="Pesquisadora em vis&atilde;o computacional">'
            '</head><body>ol\xe1</body></html>').encode("latin-1")
    web = FakeWeb({
        "https://anasouza.dev/robots.txt": ok(b"User-agent: *\nAllow: /\n"),
        "https://anasouza.dev": enrich.Response(200, page, "https://anasouza.dev/", {"content-type": "text/html"}),
        "https://www.betolima.com.br/robots.txt": ok(b"User-agent: *\nDisallow: /\n"),
    })
    counts = enrich.enrich(con, "website", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert sorted(web.urls) == ["https://anasouza.dev", "https://anasouza.dev/robots.txt",
                                "https://www.betolima.com.br/robots.txt"]
    assert (counts["found"], counts["none"], counts["failed"]) == (1, 1, 0)
    assert con.execute("SELECT field, value, url FROM person_enrichment").fetchall() == [
        ("website", "Ana Souza — Pesquisadora em visão computacional", "https://anasouza.dev")]
    assert all("ref " in w for (w,) in con.execute("SELECT what FROM outbound_log"))


def test_website_tells_a_dead_site_from_a_dead_network():
    con, t = website_db(), FakeTime()

    def down(url):
        raise OSError("unreachable")

    web = FakeWeb({"https://": down})
    counts = enrich.enrich(con, "website", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert counts["failed"] == 2       # nothing answered: retried next time
    assert {s for (s,) in con.execute("SELECT status FROM outbound_log")} == {"erro: OSError"}
    assert con.execute("SELECT COUNT(*) FROM enrich_runs WHERE status = 'error'").fetchone()[0] == 2


PAGE = enrich.Response(200, b"<title>Landing</title>", "", {"content-type": "text/html"})


def redirecting_site(other_robots: bytes):
    """Ana's signature site moved to another host; Beto's site forbids robots."""
    return FakeWeb({
        "https://anasouza.dev/robots.txt": ok(b"User-agent: *\nAllow: /\n"),
        "https://anasouza.dev": enrich.Response(301, b"", "https://anasouza.dev",
                                                {"location": "https://tracker.other.example/landing#x"}),
        "https://tracker.other.example/robots.txt": ok(other_robots),
        "https://tracker.other.example/landing": lambda url: enrich.Response(200, PAGE.body, url, PAGE.headers),
        "https://www.betolima.com.br/robots.txt": ok(b"User-agent: *\nDisallow: /\n"),
    })


def test_a_redirect_to_another_site_asks_that_sites_robots_txt_first():
    con, t = website_db(), FakeTime()
    web = redirecting_site(b"User-agent: *\nDisallow: /\n")
    counts = enrich.enrich(con, "website", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert "https://tracker.other.example/landing" not in web.urls      # the other site said no
    assert web.urls.index("https://tracker.other.example/robots.txt") > web.urls.index("https://anasouza.dev")
    assert (counts["found"], counts["none"], counts["failed"]) == (0, 2, 0)
    # Every request that left is in the log, and only those.
    assert con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == len(web.calls) == 4


def test_every_redirect_hop_is_logged_before_it_leaves():
    con, t = website_db(), FakeTime()
    web = redirecting_site(b"User-agent: *\nAllow: /\n")
    log_size = []
    fetch = lambda url, *a: (log_size.append(con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0]),  # noqa: E731
                             web(url, *a))[1]
    counts = enrich.enrich(con, "website", uid="pana", config=ON, fetch=fetch, sleep=t.sleep, clock=t.clock)
    assert web.urls == ["https://anasouza.dev/robots.txt", "https://anasouza.dev",
                        "https://tracker.other.example/robots.txt", "https://tracker.other.example/landing"]
    assert log_size == [1, 2, 3, 4]                                     # each written before its request
    log = con.execute("SELECT what, status FROM outbound_log ORDER BY id").fetchall()
    assert [s for _, s in log] == ["200", "301", "200", "200"]
    hop = log[3][0]
    assert hop.startswith("página de um site [ref ") and "redirecionamento 1 para outro site [ref " in hop
    assert not any("tracker" in w or "anasouza" in w or "example" in w for w, _ in log)   # never the values
    assert counts["found"] == 1
    assert con.execute("SELECT value, url FROM person_enrichment").fetchall() == [
        ("Landing", "https://tracker.other.example/landing")]


def test_redirects_end_after_a_few_hops():
    con, t = make_db(), FakeTime()
    web = FakeWeb({"https://api.gravatar.com/": lambda url: enrich.Response(302, b"", url, {"location": url + "x"})})
    counts = enrich.enrich(con, "gravatar", uid="pbeto", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert len(web.calls) == enrich.MAX_REDIRECTS + 1 and counts["failed"] == 1
    assert con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == enrich.MAX_REDIRECTS + 1


def test_a_redirect_to_a_local_address_is_not_followed():
    con, t = make_db(), FakeTime()
    web = FakeWeb({"https://api.gravatar.com/": enrich.Response(302, b"", "", {"location": "http://127.0.0.1:11434/"})})
    counts = enrich.enrich(con, "gravatar", uid="pbeto", config=ON, fetch=web, sleep=t.sleep, clock=t.clock)
    assert len(web.calls) == 1 and counts["failed"] == 1


def test_the_token_stays_with_its_host_across_redirects():
    con, t = make_db(), FakeTime()
    config = {"online": {"gravatar": True, "gravatar_api_key": "key123"}}
    web = FakeWeb({
        "https://api.gravatar.com/v3/profiles/": lambda url: enrich.Response(
            301, b"", url, {"location": url.replace("/v3/", "/v4/")}),
        "https://api.gravatar.com/v4/profiles/": enrich.Response(
            302, b"", "", {"location": "https://cdn.elsewhere.example/p"}),
    })
    enrich.enrich(con, "gravatar", uid="pbeto", config=config, fetch=web, sleep=t.sleep, clock=t.clock)
    assert [h.get("Authorization") for _, h in web.calls] == ["Bearer key123", "Bearer key123", None]


def test_the_token_is_stripped_on_scheme_or_port_change():
    con, t = make_db(), FakeTime()
    config = {"online": {"gravatar": True, "gravatar_api_key": "key123"}}
    # Scheme downgrade (https -> http) on the same host drops Authorization.
    web_scheme = FakeWeb({
        "https://api.gravatar.com/v3/profiles/": lambda url: enrich.Response(
            302, b"", url, {"location": url.replace("https://", "http://")}),
    })
    enrich.enrich(con, "gravatar", uid="pbeto", config=config, fetch=web_scheme, sleep=t.sleep, clock=t.clock)
    assert [h.get("Authorization") for _, h in web_scheme.calls] == ["Bearer key123", None]

    # Port change on the same host drops Authorization.
    con2, t2 = make_db(), FakeTime()
    web_port = FakeWeb({
        "https://api.gravatar.com/v3/profiles/": lambda url: enrich.Response(
            302, b"", url, {"location": url.replace("api.gravatar.com", "api.gravatar.com:8443")}),
    })
    enrich.enrich(con2, "gravatar", uid="pbeto", config=config, fetch=web_port, sleep=t2.sleep, clock=t2.clock)
    assert [h.get("Authorization") for _, h in web_port.calls] == ["Bearer key123", None]


def test_organisations_are_excluded_from_online_targets(capsys):
    con = make_db()
    before = [uid for _, uid in enrich.targets(con, limit=10)]
    assert "pana" in before
    con.execute("UPDATE people SET kind = 'organizacao' WHERE uid = 'pana'")
    con.commit()
    after = [uid for _, uid in enrich.targets(con, limit=10)]
    assert "pana" not in after and after == [u for u in before if u != "pana"]
    assert enrich.targets(con, limit=10, uid="pana") == []
    assert "não é pessoa" in capsys.readouterr().out


def test_the_real_fetch_returns_redirects_instead_of_following_them(monkeypatch):
    hits, agents = [], []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            agents.append(self.headers.get("User-Agent"))
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)  # this machine only, invented content
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(enrich.socket, "getaddrinfo", REAL_GETADDRINFO)
    monkeypatch.setattr(enrich, "public_host", lambda host: True)
    monkeypatch.setattr(enrich, "_resolves_public", lambda host: True)
    try:
        resp = REAL_FETCH(f"http://127.0.0.1:{server.server_port}/start", {}, 5.0, 1000)
    finally:
        server.shutdown()
        server.server_close()
    assert (resp.status, resp.headers.get("location"), hits) == (302, "/elsewhere", ["/start"])
    # It says it is a robot, never what for.
    assert agents == [enrich.USER_AGENT] and enrich.ROBOT_NAME in agents[0] and "address book" not in agents[0]


def test_the_website_provider_says_what_each_visit_carries():
    sends = enrich.Website.sends
    assert "User-Agent" in sends and "robô" in sends and "mesmo IP" in sends
    assert "nada além do endereço" not in sends


def test_status_shows_the_dns_switch_too(capsys):
    con = make_db()
    enrich.print_status(con, {})
    enrich.log_status(con, enrich.log_outbound(con, "dns", "domínios de e-mail (3)"), "3 com resposta, 0 sem")
    enrich.print_status(con, {"online": {"dns": True}})
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("dns ")]
    assert "desligado" in lines[0] and "0 lotes" in lines[0]
    assert "LIGADO" in lines[1] and "1 lotes" in lines[1]


def test_site_urls_as_written_in_signatures():
    assert enrich.site_url("www.Example.com.br/Sobre/.") == "https://www.example.com.br/Sobre"
    assert enrich.site_url("http://blog.example.org/ana/#top") == "https://blog.example.org/ana"
    for bad in ("http://192.168.0.10/admin", "https://example.org/?utm_source=x", "https://example.org/a/b/c",
                "https://www.facebook.com/ana", "http://localhost:8080", "https://127.0.0.1:11434/api",
                "https://example.com:8443/x", "https://example.com/foto.JPG", "https://bit.ly/abc",
                "https://maps.google.com/x", "http://printer.local/", "https://twitter.com/ana_s",
                "https://mobile.twitter.com/ana_s", "https://x.com/ana_s", "https://br.linkedin.com/in/ana",
                "https://www.linkedin.com/in/ana", "https://t.me/ana", "https://telegram.me/ana",
                "https://www.threads.net/@ana", "https://www.tiktok.com/@ana"):
        assert enrich.site_url(bad) == "", bad
    # People write there: these stay.
    assert enrich.site_url("https://medium.com/@ana") == "https://medium.com/@ana"
    assert enrich.site_url("https://github.com/anasouza/") == "https://github.com/anasouza"


def test_social_profiles_do_not_take_the_slots_of_a_persons_sites():
    con = make_db()
    con.executescript(enrich.SITES_SCHEMA)
    con.executemany("INSERT INTO enrich_signature_urls VALUES (?, ?, ?)", [
        (2, "https://x.com/ana_s", 9), (2, "https://br.linkedin.com/in/ana", 8), (2, "https://t.me/ana", 7),
        (2, "https://anasouza.dev", 3), (1, "https://blog.anasouza.dev", 2)])
    assert enrich.person_sites(con, 1) == ["https://anasouza.dev", "https://blog.anasouza.dev"]


def test_the_real_fetch_refuses_this_machine_and_the_local_network():
    for url in ("http://127.0.0.1:11434/api/tags", "http://localhost/", "http://10.0.0.1/", "http://[::1]/",
                "file:///etc/passwd", "http://router.lan/"):
        with pytest.raises(ValueError):
            REAL_FETCH(url, {}, 1.0, 100)


def test_page_summary():
    page = enrich.Response(200, b'<title> A &amp; B </title><meta property="og:title" content="Melhor">'
                                b'<meta property="og:description" content="Sobre mim">', "", {})
    assert enrich.page_summary(page) == ("Melhor", "Sobre mim")
    assert enrich.page_summary(enrich.Response(200, b"%PDF", "", {"content-type": "application/pdf"})) == ("", "")


def test_facts_for_the_dossier():
    con = make_db()
    assert enrich.facts(con, "pana") == []
    enrich.ensure_schema(con)
    con.execute("INSERT INTO person_enrichment VALUES ('pana', 'github', 'org', 'Acme', 'https://github.com/a', 1795000000)")
    assert enrich.facts(con, "pana") == [{"field": "org", "value": "Acme", "source": "github", "confidence": 0.8,
                                          "when": "2026-11-18", "url": "https://github.com/a"}]


def test_facts_follow_a_merge_and_go_back_with_a_split():
    con = make_db()
    enrich.ensure_schema(con)
    first = people.assign_uids(con, {1: {1, 2}, 2: {3}})
    ana, beto = first[1], first[2]
    con.executemany("INSERT INTO person_enrichment VALUES (?, 'github', ?, ?, NULL, 1795000000)",
                    [(ana, "org", "Acme"), (beto, "location", "Porto")])
    assert people.assign_uids(con, {1: {1, 2, 3}}) == {1: ana}          # a rebuild merges Beto into Ana
    assert {(f["field"], f["value"]) for f in enrich.facts(con, ana)} == {("org", "Acme"), ("location", "Porto")}
    assert people.assign_uids(con, {1: {1, 2}, 2: {3}}) == {1: ana, 2: beto}   # and the owner splits them again
    assert [f["value"] for f in enrich.facts(con, ana)] == ["Acme"]
    assert [f["value"] for f in enrich.facts(con, beto)] == ["Porto"]


def test_command_line():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    assert enrich.register(sub) == ["enrich"]
    args = parser.parse_args(["enrich", "--provider", "website", "--limit", "5", "--dry-run"])
    assert (args.provider, args.limit, args.dry_run, args.uid) == ("website", 5, True, None)
    with pytest.raises(SystemExit):
        parser.parse_args(["enrich", "--provider", "google"])
