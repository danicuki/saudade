"""Directional closeness, recent balance, configurable per-message cap, and voice transcripts.

All names, addresses, phone numbers, and dates here are invented.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import pytest

from contacts import closeness, db, identity, interactions, kinds, orgs, paths, settings, voice


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    yield
    settings.reset_cache()


TODAY = date(2026, 11, 20)


def _ts(d: date, hour: int = 12, minute: int = 0) -> int:
    return int(datetime(d.year, d.month, d.day, hour, minute, tzinfo=timezone.utc).timestamp())


def _base_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(
        db.CURATED_SCHEMA
        + db.CHAT_SCHEMA
        + db.SOCIAL_SCHEMA
        + db.REGISTRY_SCHEMA
        + db.CARD_SCHEMA
        + db.PEOPLE_SCHEMA
        + db.RAW_SCHEMA
        + "CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER);"
        + kinds.SCHEMA
        + orgs.SCHEMA
        + closeness.SCHEMA
    )
    voice.ensure_schema(con)
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('dono@exemplo.example', 'seed', 1)")
    con.executemany("INSERT INTO label_kinds VALUES (?, ?, 0)", [("Sent", "sent"), ("Drafts", "draft"), ("Spam", "spam")])
    con.execute("INSERT INTO addresses VALUES (1, 'dono@exemplo.example', 'exemplo.example')")
    con.execute("INSERT INTO identities VALUES (1, 'email', 'dono@exemplo.example')")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'pme00001', 'Dono Exemplo', 1, 'pessoa')")
    con.execute("INSERT INTO person_identities VALUES (1, 1)")
    return con


def _add_person(con: sqlite3.Connection, pid: int, name: str, email: str, phone: str | None = None) -> int:
    aid = pid * 10
    iid_mail = pid * 10
    con.execute("INSERT INTO addresses VALUES (?, ?, ?)", (aid, email, email.split("@")[1]))
    con.execute("INSERT INTO identities VALUES (?, 'email', ?)", (iid_mail, email))
    con.execute(
        "INSERT INTO people(id, uid, name, is_me, kind, n_in_personal, n_out, chat_in, chat_out)"
        " VALUES (?, ?, ?, 0, 'pessoa', 1, 1, 1, 1)",
        (pid, f"pperson{pid:03d}", name),
    )
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid_mail))
    tid = pid
    if phone:
        iid_phone = pid * 10 + 1
        con.execute("INSERT INTO identities VALUES (?, 'phone', ?)", (iid_phone, phone))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid_phone))
        con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, 'whatsapp', NULL, NULL, 0)", (tid,))
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid_phone))
    return tid


def _send_mail(con: sqlite3.Connection, mid: int, d: date, pid: int, from_me: bool, body: str) -> None:
    aid = pid * 10
    ts = _ts(d, 10 if not from_me else 15)
    con.execute(
        "INSERT INTO messages(id, gm_thrid, ts, subject, has_unsub, body, body_new) VALUES (?, ?, ?, 'Assunto', 0, ?, ?)",
        (mid, f"th{mid}", ts, body, body),
    )
    if from_me:
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, '')", [(mid, 1, "from"), (mid, aid, "to")])
        con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))
    else:
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, '')", [(mid, aid, "from"), (mid, 1, "to")])


def test_bidirectional_conversation_scores_far_above_unanswered_recent_messages():
    """Two people with the exact same contact days and received text: with Helena the owner
    talks back, whereas Otávio receives no replies in the recent period (only old replies years
    ago, enough to stay above ONE_SIDED). Helena's `today` is far higher."""
    con = _base_con()
    _add_person(con, 2, "Helena Prado", "helena@amigos.example")
    _add_person(con, 3, "Otávio Moura", "otavio@boletim.example")

    mid = 1
    # Six years ago both had a real two-way exchange so Otávio's lifetime share > ONE_SIDED (0.05).
    for k in range(10):
        old_day = TODAY - timedelta(days=6 * 365 + k * 14)
        for pid in (2, 3):
            _send_mail(con, mid, old_day, pid, False, "a" * 600)
            _send_mail(con, mid + 1, old_day, pid, True, "b" * 600)
            mid += 2

    # Last 6 months: both send 600 chars every 15 days; owner replies only to Helena.
    for k in range(12):
        recent_day = TODAY - timedelta(days=5 + k * 15)
        _send_mail(con, mid, recent_day, 2, False, "c" * 600)
        _send_mail(con, mid + 1, recent_day, 2, True, "d" * 300)
        _send_mail(con, mid + 2, recent_day, 3, False, "c" * 600)
        mid += 3

    identity._derive(con)
    interactions.build(con, quiet=True)
    closeness.build(con, today=TODAY)

    scores = dict(con.execute("SELECT person_id, today FROM closeness").fetchall())
    assert {2, 3} == set(scores)
    assert scores[2] == 100.0
    assert scores[3] < 20.0
    assert scores[2] > 5 * scores[3]


def test_reply_within_seven_days_counts_full_weight_eight_days_does_not():
    """A day where only the person wrote gets factor 1.0 when the owner wrote within
    `closeness_reply_days` (default 7, before or after), and `closeness_one_way_in_pct / 100`
    (0.25) when the nearest owner message is 8 days away."""
    o = TODAY.toordinal()
    # Owner replies 7 days after: both days get full weight (1.0 each, 600 chars = 100 words -> day_weight 1.0).
    _, w_7_after = closeness._weights({o - 20: [600, 0], o - 13: [0, 600]}, o)
    assert w_7_after == [pytest.approx(1.0), pytest.approx(1.0)]

    # Owner replies 8 days after: person's day gets 0.25, owner's day gets 0.70.
    _, w_8_after = closeness._weights({o - 20: [600, 0], o - 12: [0, 600]}, o)
    assert w_8_after == [pytest.approx(0.25), pytest.approx(0.70)]

    # Symmetric check when owner wrote first and person replied 7 vs 8 days later.
    _, w_7_before = closeness._weights({o - 20: [0, 600], o - 13: [600, 0]}, o)
    assert w_7_before == [pytest.approx(1.0), pytest.approx(1.0)]
    _, w_8_before = closeness._weights({o - 20: [0, 600], o - 12: [600, 0]}, o)
    assert w_8_before == [pytest.approx(0.70), pytest.approx(0.25)]

    # Widening `closeness_reply_days` to 10 turns the 8-day gap into a full-weight exchange.
    settings.save({"closeness_reply_days": 10})
    _, w_8_widened = closeness._weights({o - 20: [600, 0], o - 12: [0, 600]}, o)
    assert w_8_widened == [pytest.approx(1.0), pytest.approx(1.0)]


def test_owner_only_day_weighs_seventy_percent_and_follows_preferences():
    """An unanswered owner-only day weighs 70% by default, and changing
    `closeness_one_way_out_pct` (or `closeness_one_way_in_pct`) changes both the day weight
    and the stored closeness score."""
    o = TODAY.toordinal()
    _, w_default = closeness._weights({o - 10: [0, 600]}, o)
    assert w_default == [pytest.approx(0.70)]

    # End-to-end check on stored scores against a steady two-way reference person.
    con = _base_con()
    _add_person(con, 2, "Referência Par", "ref@amigos.example")
    _add_person(con, 3, " Sócio Calado", "calado@amigos.example")
    mid = 1
    for k in range(6):
        d = TODAY - timedelta(days=10 + k * 20)
        _send_mail(con, mid, d, 2, False, "a" * 600)
        _send_mail(con, mid + 1, d, 2, True, "b" * 600)
        mid += 2
    # Person 3 has one balanced day (so recent share >= MIN_SHARE) plus isolated owner-only days.
    _send_mail(con, mid, TODAY - timedelta(days=120), 3, False, "a" * 600)
    _send_mail(con, mid + 1, TODAY - timedelta(days=120), 3, True, "b" * 600)
    mid += 2
    for d_off in (10, 30, 50):
        _send_mail(con, mid, TODAY - timedelta(days=d_off), 3, True, "b" * 600)
        mid += 1

    identity._derive(con)
    closeness.build(con, today=TODAY)
    score_70 = con.execute("SELECT today FROM closeness WHERE person_id = 3").fetchone()[0]

    settings.save({"closeness_one_way_out_pct": 30})
    closeness.build(con, today=TODAY)
    score_30 = con.execute("SELECT today FROM closeness WHERE person_id = 3").fetchone()[0]

    settings.save({"closeness_one_way_out_pct": 100})
    closeness.build(con, today=TODAY)
    score_100 = con.execute("SELECT today FROM closeness WHERE person_id = 3").fetchone()[0]

    assert score_30 < score_70 < score_100

    # `closeness_one_way_in_pct` likewise controls person-only unanswered days.
    settings.save({"closeness_one_way_in_pct": 50})
    assert closeness._weights({o - 10: [600, 0]}, o)[1] == [pytest.approx(0.50)]


def test_message_cap_treats_5000_chars_like_600_and_follows_preference():
    """With the default 100-word (600-char) cap, a 5,000-character message weighs the exact
    same as a 600-character message; raising `closeness_message_cap_words` raises the weight."""
    con = _base_con()
    _add_person(con, 2, "Referência Topo", "topo@amigos.example")
    _add_person(con, 3, " Clara Média", "media@amigos.example")
    _add_person(con, 4, " Bruno Longo", "longo@amigos.example")

    mid = 1
    # Reference person with many full days so neither Clara nor Bruno hits the 100.0 ceiling.
    for k in range(15):
        d = TODAY - timedelta(days=2 + k * 7)
        _send_mail(con, mid, d, 2, False, "r" * 600)
        _send_mail(con, mid + 1, d, 2, True, "r" * 600)
        mid += 2

    # Clara sends 600 chars and receives 600 chars on one day; Bruno sends 5,000 and receives 600 on the same day.
    d_contact = TODAY - timedelta(days=15)
    _send_mail(con, mid, d_contact, 3, False, "m" * 600)
    _send_mail(con, mid + 1, d_contact, 3, True, "m" * 600)
    _send_mail(con, mid + 2, d_contact, 4, False, "L" * 5000)
    _send_mail(con, mid + 3, d_contact, 4, True, "m" * 600)

    identity._derive(con)
    interactions.build(con, quiet=True)
    closeness.build(con, today=TODAY)

    by_pid = dict(con.execute("SELECT person_id, today FROM closeness").fetchall())
    assert by_pid[3] == by_pid[4] < 100.0
    assert closeness.person_days(con, 3) == closeness.person_days(con, 4)

    # Raising the cap to 400 words (2,400 chars) lets Bruno's long message weigh more on that day
    # (note: with 2,400 in + 600 out, Bruno's share is exactly 600 / 3,000 = 0.20 = MIN_SHARE,
    # so balance stays 1.0 while day_weight rises up to MAX_DAY_WEIGHT = 2.0).
    settings.save({"closeness_message_cap_words": 400})
    closeness.build(con, today=TODAY)
    by_pid_raised = dict(con.execute("SELECT person_id, today FROM closeness").fetchall())
    assert by_pid_raised[4] > by_pid_raised[3]


def test_balanced_past_turning_one_way_in_last_year_drops_today_not_peak():
    """A relationship that was balanced years ago and became one-sided in the last year sees
    its `today` score drop sharply (both from unanswered-day weights and from recent balance),
    while `peak` from the balanced years does not fall."""
    con = _base_con()
    _add_person(con, 2, "Referência Fixa", "fixa@amigos.example")
    _add_person(con, 3, "Marcos Antigo", "marcos@amigos.example")

    mid = 1
    # Reference person: steady two-way contact 3 years ago defining a fixed archive maximum.
    for k in range(30):
        d = TODAY - timedelta(days=3 * 365 + k * 10)
        _send_mail(con, mid, d, 2, False, "r" * 600)
        _send_mail(con, mid + 1, d, 2, True, "r" * 600)
        mid += 2

    # Marcos: active, balanced two-way exchange 5 years ago.
    for k in range(20):
        d = TODAY - timedelta(days=5 * 365 + k * 12)
        _send_mail(con, mid, d, 3, False, "a" * 600)
        _send_mail(con, mid + 1, d, 3, True, "b" * 600)
        mid += 2

    identity._derive(con)
    closeness.build(con, today=TODAY)
    _, peak_before = con.execute("SELECT today, peak FROM closeness WHERE person_id = 3").fetchone()

    # Now compare two versions of the last year for Marcos:
    # - in `con` (one-way in the last year: Marcos sends 12 updates of 600 chars, owner never replies);
    # - in `con_two_way` (balanced in the last year with the same total daily chars: 300 in + 300 out).
    con_two_way = _base_con()
    _add_person(con_two_way, 2, "Referência Fixa", "fixa@amigos.example")
    _add_person(con_two_way, 3, "Marcos Antigo", "marcos@amigos.example")
    mid2 = 1
    for k in range(30):
        d = TODAY - timedelta(days=3 * 365 + k * 10)
        _send_mail(con_two_way, mid2, d, 2, False, "r" * 600)
        _send_mail(con_two_way, mid2 + 1, d, 2, True, "r" * 600)
        mid2 += 2
    for k in range(20):
        d = TODAY - timedelta(days=5 * 365 + k * 12)
        _send_mail(con_two_way, mid2, d, 3, False, "a" * 600)
        _send_mail(con_two_way, mid2 + 1, d, 3, True, "b" * 600)
        mid2 += 2

    for k in range(12):
        d = TODAY - timedelta(days=10 + k * 25)
        _send_mail(con, mid, d, 3, False, "u" * 600)
        mid += 1
        _send_mail(con_two_way, mid2, d, 3, False, "u" * 300)
        _send_mail(con_two_way, mid2 + 1, d, 3, True, "v" * 300)
        mid2 += 2

    identity._derive(con)
    identity._derive(con_two_way)
    closeness.build(con, today=TODAY)
    closeness.build(con_two_way, today=TODAY)

    today_one_way, peak_after = con.execute("SELECT today, peak FROM closeness WHERE person_id = 3").fetchone()
    today_two_way, _ = con_two_way.execute("SELECT today, peak FROM closeness WHERE person_id = 3").fetchone()

    assert peak_after == peak_before       # peak from the balanced era did not drop
    assert today_one_way < today_two_way / 3


def test_yearly_ends_at_today_and_past_years_ignore_future_messages():
    """`yearly()` ends at the exact `today` score stored by `build`, and adding future messages
    (even a reply on Jan 2 to a Dec 30 message, or a later one-sided flood) does not alter any
    earlier year's score."""
    con = _base_con()
    _add_person(con, 2, "Referência", "ref@amigos.example")
    _add_person(con, 3, "Sofia Nunes", "sofia@amigos.example")

    mid = 1
    # Reference person active in 2022 so the global reference stays constant when 2025-2026 messages are added to Sofia.
    for k in range(25):
        d = date(2022, 1, 5) + timedelta(days=k * 10)
        _send_mail(con, mid, d, 2, False, "r" * 600)
        _send_mail(con, mid + 1, d, 2, True, "r" * 600)
        mid += 2

    # Sofia in 2023 and 2024, ending with an unanswered message on 2024-12-30.
    for d in (date(2023, 4, 10), date(2023, 9, 15), date(2024, 5, 20)):
        _send_mail(con, mid, d, 3, False, "s" * 600)
        _send_mail(con, mid + 1, d, 3, True, "t" * 600)
        mid += 2
    _send_mail(con, mid, date(2024, 12, 30), 3, False, "s" * 600)
    mid += 1

    identity._derive(con)
    interactions.build(con, quiet=True)
    closeness.build(con, today=TODAY)
    before = {pt["year"]: pt["score"] for pt in closeness.yearly(con, 3)}
    stored_before = con.execute("SELECT today FROM closeness WHERE person_id = 3").fetchone()[0]
    assert before[TODAY.year] == stored_before

    # Now add a reply on 2025-01-02 (3 days after 2024-12-30!) plus a flood of one-sided 2026 messages.
    _send_mail(con, mid, date(2025, 1, 2), 3, True, "t" * 600)
    mid += 1
    for k in range(8):
        _send_mail(con, mid, date(2026, 3, 1) + timedelta(days=k * 20), 3, False, "u" * 600)
        mid += 1

    identity._derive(con)
    interactions.build(con, quiet=True)
    closeness.build(con, today=TODAY)
    after = {pt["year"]: pt["score"] for pt in closeness.yearly(con, 3)}
    stored_after = con.execute("SELECT today FROM closeness WHERE person_id = 3").fetchone()[0]

    assert after[TODAY.year] == stored_after
    assert after[2023] == before[2023]
    assert after[2024] == before[2024]
    assert after[2025] > before[2025]


def test_days_sql_and_person_days_agree_by_day_and_direction_with_and_without_voice():
    """`days_sql` and `person_days` yield identical per-day `[in_chars, out_chars]` and lifetime
    `[in_chars, out_chars]`, with and without voice transcriptions, and transcribed voice lifts
    closeness just like typed text of the same length."""
    con = _base_con()
    _add_person(con, 2, "Referência", "ref@amigos.example", "+5511991000002")
    tid_3 = _add_person(con, 3, "Voz Transcrita", "voz@amigos.example", "+5511991000003")
    tid_4 = _add_person(con, 4, "Texto Igual", "texto@amigos.example", "+5511991000004")

    mid = 1
    for k in range(12):
        d = TODAY - timedelta(days=3 + k * 10)
        _send_mail(con, mid, d, 2, False, "r" * 600)
        _send_mail(con, mid + 1, d, 2, True, "r" * 600)
        mid += 2

    d1 = TODAY - timedelta(days=20)
    d2 = TODAY - timedelta(days=10)
    # Person 3: untranscribed voice on d1 (owner) and transcribed 300-char voice on d2 (person) + two media rows.
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text)"
        " VALUES (101, ?, ?, NULL, 1, 'voice', NULL), (102, ?, ?, 31, 0, 'voice', NULL)",
        (tid_3, _ts(d1), tid_3, _ts(d2)),
    )
    sha_untranscribed = "a" * 64
    sha_transcribed = "b" * 64
    sha_extra_media = "c" * 64
    con.executemany(
        "INSERT INTO chat_media(message_id, kind, sha256, seconds) VALUES (?, ?, ?, ?)",
        [
            (101, "voice", sha_untranscribed, 15),
            (102, "voice", sha_transcribed, 32),
            (102, "photo", sha_extra_media, None),
        ],
    )
    con.execute(
        "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, 'pt', 'test', 'small', 32, ?)",
        (sha_transcribed, "f" * 300, _ts(TODAY)),
    )

    # Person 4: same days, with a 30-char text on d1 (matching untranscribed voice MEDIA_CHARS=30)
    # and a (300 + MEDIA_CHARS)-char text on d2 (matching 300-char voice + MEDIA_CHARS).
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text)"
        " VALUES (201, ?, ?, NULL, 1, 'text', ?), (202, ?, ?, 41, 0, 'text', ?)",
        (tid_4, _ts(d1), "x" * closeness.MEDIA_CHARS, tid_4, _ts(d2), "y" * (300 + closeness.MEDIA_CHARS)),
    )

    identity._derive(con)
    interactions.build(con, quiet=True)
    closeness.build(con, today=TODAY)

    for pid in (2, 3, 4):
        by_day = defaultdict(lambda: [0, 0])
        written = [0, 0]
        for p, day, chars, from_me in con.execute(closeness.days_sql(con)):
            if p == pid and day >= "1990-01-01":
                side = 1 if from_me else 0
                by_day[date.fromisoformat(day).toordinal()][side] += chars
                written[side] += chars
        assert closeness.person_days(con, pid) == (dict(by_day), written)

    p3_days, p3_written = closeness.person_days(con, 3)
    assert p3_days == {
        d1.toordinal(): [0, closeness.MEDIA_CHARS],
        d2.toordinal(): [300 + closeness.MEDIA_CHARS, 0],
    }
    assert p3_written == [300 + closeness.MEDIA_CHARS, closeness.MEDIA_CHARS]

    row_3 = con.execute("SELECT today, peak, days FROM closeness WHERE person_id = 3").fetchone()
    row_4 = con.execute("SELECT today, peak, days FROM closeness WHERE person_id = 4").fetchone()
    assert row_3 == row_4
    assert closeness.yearly(con, 3) == closeness.yearly(con, 4)


def test_a_sender_of_long_notices_stays_out_whatever_the_cap_of_the_score():
    """Who only broadcasts is judged on the whole text. Thirty long notices and four short
    answers are a broadcast (under 5% of the text is the owner's); the lower cap of the score
    alone would make it look like a conversation (10%) and bring it into the ranking."""
    con = _base_con()
    _add_person(con, 2, "Colégio Aurora", "secretaria@avisos.example")
    _add_person(con, 3, "Marta Lins", "marta@amigos.example")
    mid = 1
    for k in range(30):
        day = TODAY - timedelta(days=10 + k * 20)
        _send_mail(con, mid, day, 2, False, "n" * 5000)
        mid += 1
        if k < 4:
            _send_mail(con, mid, day, 2, True, "r" * 500)
            mid += 1
    for k in range(6):                                   # someone the owner does talk with
        day = TODAY - timedelta(days=7 + k * 30)
        _send_mail(con, mid, day, 3, False, "x" * 400)
        _send_mail(con, mid + 1, day, 3, True, "y" * 400)
        mid += 2
    identity._derive(con)
    interactions.build(con, quiet=True)
    closeness.build(con, today=TODAY)
    assert [r[0] for r in con.execute("SELECT person_id FROM closeness")] == [3]

    # with chats only (no mail tables at all) the same judgement still runs
    chat = _base_con()
    tid = _add_person(chat, 4, "Ivo Brandão", "ivo@amigos.example", phone="+5511911112222")
    for k in range(5):
        ts = _ts(TODAY - timedelta(days=3 + k * 9))
        chat.execute("INSERT INTO chat_messages(thread_id, ts, from_me, text, kind) VALUES (?, ?, 0, ?, 'text')", (tid, ts, "oi " * 20))
        chat.execute("INSERT INTO chat_messages(thread_id, ts, from_me, text, kind) VALUES (?, ?, 1, ?, 'text')", (tid, ts + 60, "olá " * 20))
    for table in ("message_labels", "message_addresses", "messages"):
        chat.execute(f"DROP TABLE IF EXISTS {table}")
    interactions.build(chat, quiet=True)
    closeness.build(chat, today=TODAY)
    assert [r[0] for r in chat.execute("SELECT person_id FROM closeness")] == [4]
