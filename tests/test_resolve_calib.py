"""Calibration of duplicate-match probabilities from the owner's own decisions."""

import json
import sqlite3

from contacts import closeness, db, resolve, resolve_calib, settings


def _make_db(tmp_path):
    con = sqlite3.connect(tmp_path / "calib.db")
    con.executescript(
        db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + db.CARD_SCHEMA + db.CHAT_SCHEMA + db.RAW_SCHEMA + closeness.SCHEMA
    )
    resolve.ensure_schema(con)
    return con


def _add_pair(con, pid_a, pid_b, kind_a, kind_b, features, prior, status="pending", verdict=None, close_val=20.0):
    ia = db.identity_id(con, kind_a, f"id-{pid_a}@{kind_a}.example" if kind_a == "email" else f"+55119{pid_a:08d}" if kind_a == "phone" else f"acct-{pid_a}")
    ib = db.identity_id(con, kind_b, f"id-{pid_b}@{kind_b}.example" if kind_b == "email" else f"+55119{pid_b:08d}" if kind_b == "phone" else f"acct-{pid_b}")
    for pid, iid in ((pid_a, ia), (pid_b, ib)):
        con.execute("INSERT OR IGNORE INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, 'pessoa')",
                    (pid, f"u{pid}", f"Pessoa {pid}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        if close_val > 0:
            con.execute(
                "INSERT OR IGNORE INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
                " VALUES (?, ?, ?, '2024-01', '2025-01', '2024-01-01', '2026-01-01', 10)",
                (pid, close_val, close_val),
            )
    a, b = min(ia, ib), max(ia, ib)
    cur = con.execute(
        "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        (f"u{pid_a}", f"u{pid_b}", a, b, json.dumps(features), prior, status),
    )
    if verdict is not None:
        con.execute("INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, ?)", (a, b, int(verdict)))
    return cur.lastrowid, a, b


def test_few_decisions_keep_calibration_inactive(tmp_path):
    con = _make_db(tmp_path)
    for i in range(6):
        _add_pair(con, i * 2 + 1, i * 2 + 2, "email", "email",
                  {"evidence": "name", "relation": "same", "names": "agree", "mutual": 0}, 0.80,
                  status="rejected", verdict=False)
    cid, _, _ = _add_pair(con, 100, 101, "email", "email",
                          {"evidence": "name", "relation": "same", "names": "agree", "mutual": 0}, 0.80,
                          status="pending")
    con.commit()

    res = resolve_calib.train_and_score(con)
    assert res["active"] is False and res["scored"] == 0
    assert resolve_calib.scores(con) == {}
    q = resolve.review_queue(con, limit=10)
    assert [c["id"] for c in q] == [cid]
    assert q[0]["p_calibrated"] is None and round(q[0]["p"], 2) == 0.80
    con.close()


def test_calibration_learns_kind_pairs_measures_cv_cutoffs_respects_slices_and_auto_switch(tmp_path, capsys):
    con = _make_db(tmp_path)
    pid = 1

    # 20 rejected email+email homonyms (high prior 0.82, zero mutuals -> owner says NO).
    for _ in range(20):
        _add_pair(con, pid, pid + 1, "email", "email",
                  {"evidence": "name", "relation": "same", "names": "agree",
                   "rarity": {"class": "common", "carriers": 8, "expected": 3.0}, "mutual": 0},
                  0.82, status="rejected", verdict=False)
        pid += 2

    # 20 confirmed linkedin+phone pairs (same name, complementary, mutuals -> owner says YES).
    for _ in range(20):
        _add_pair(con, pid, pid + 1, "linkedin", "phone",
                  {"evidence": "name", "relation": "same", "names": "agree", "complementary": True,
                   "rarity": {"class": "uncommon", "carriers": 2, "expected": 0.4}, "mutual": 4, "mutual_expected": 0.2},
                  0.82, status="confirmed", verdict=True)
        pid += 2

    # 10 mixed email+phone pairs (half yes, half no) so there is a genuine middle band too.
    for j in range(10):
        yes = j % 2 == 0
        _add_pair(con, pid, pid + 1, "email", "phone",
                  {"evidence": "name", "relation": "same", "names": "agree", "complementary": yes,
                   "rarity": {"class": "usual", "carriers": 3, "expected": 1.0}, "mutual": 2 if yes else 0},
                  0.65, status="confirmed" if yes else "rejected", verdict=yes)
        pid += 2

    # Pending test pairs:
    # 1) email+email homonym -> calibrated LOW, leaves default queue as likely_different
    cid_low, _, _ = _add_pair(con, pid, pid + 1, "email", "email",
                              {"evidence": "name", "relation": "same", "names": "agree",
                               "rarity": {"class": "common", "carriers": 8, "expected": 3.0}, "mutual": 0},
                              0.82, status="pending")
    pid += 2
    # 2) linkedin+phone match -> calibrated HIGH, auto-merges ONLY when switch is on
    cid_high, hi_a, hi_b = _add_pair(con, pid, pid + 1, "linkedin", "phone",
                                     {"evidence": "name", "relation": "same", "names": "agree", "complementary": True,
                                      "rarity": {"class": "uncommon", "carriers": 2, "expected": 0.4},
                                      "mutual": 4, "mutual_expected": 0.2},
                                     0.82, status="pending")
    pid += 2
    # 3) linkedin+phone with conflict -> must NEVER auto-merge even when switch is on
    cid_conflict, _, _ = _add_pair(con, pid, pid + 1, "linkedin", "phone",
                                   {"evidence": "name", "relation": "same", "names": "agree", "complementary": True,
                                    "rarity": {"class": "uncommon", "carriers": 2, "expected": 0.4},
                                    "mutual": 4, "mutual_expected": 0.2, "conflict": "linkedin"},
                                   0.82, status="pending")
    pid += 2
    # 4) unseen kind pair (telegram+twitter, 0 decisions < MIN_SLICE) -> NOT calibrated, keeps fixed prior
    cid_unseen, _, _ = _add_pair(con, pid, pid + 1, "telegram", "twitter",
                                 {"evidence": "name", "relation": "same", "names": "agree", "mutual": 0},
                                 0.60, status="pending")
    con.commit()

    assert settings.get("review_calib_auto_merge") is False
    first = resolve.apply_calibration(con)
    assert first["active"] is True and first["reused"] is False
    assert first["auc"] > 0.90
    assert first["low_cutoff"] is not None and first["high_cutoff"] is not None
    assert first["auto_promoted"] == 0  # switch is OFF by default

    # Second run is incremental by hash: reused without retraining.
    second = resolve.apply_calibration(con)
    assert second["active"] is True and second["reused"] is True

    sc = resolve_calib.scores(con)
    assert sc[cid_low][1] == "low" and sc[cid_low][0] <= first["low_cutoff"]
    assert sc[cid_high][1] == "high" and sc[cid_high][0] >= first["high_cutoff"]
    assert cid_unseen not in sc  # slice had 0 decisions: untouched

    # Default review queue hides calibrated 'low', keeps 'high' (since auto_merge is off) and 'unseen'.
    q = resolve.review_queue(con, limit=20)
    by_id = {c["id"]: c for c in q}
    assert cid_low not in by_id
    assert cid_high in by_id and by_id[cid_high]["p_calibrated"] == sc[cid_high][0] and by_id[cid_high]["calib_reason"]
    assert cid_unseen in by_id and by_id[cid_unseen]["p_calibrated"] is None and round(by_id[cid_unseen]["p"], 2) == 0.60

    # include_unlikely=True shows the hidden low pair flagged likely_different.
    q_all = {c["id"]: c for c in resolve.review_queue(con, limit=20, include_unlikely=True)}
    assert q_all[cid_low]["likely_different"] is True

    # X-ray includes calibration summary and matches queue count.
    xray = resolve.print_xray(con)
    assert xray["summary"]["queue"] == len(q)
    assert "CALIBRAÇÃO NAS SUAS DECISÕES" in capsys.readouterr().out

    # Turning on review_calib_auto_merge promotes cid_high (not cid_conflict!) to auto with evidence='calib'.
    settings.save({"review_calib_auto_merge": True})
    promoted = resolve.apply_calibration(con)
    assert promoted["auto_promoted"] == 1
    assert con.execute("SELECT status FROM match_candidates WHERE id = ?", (cid_high,)).fetchone()[0] == "auto"
    assert con.execute("SELECT status FROM match_candidates WHERE id = ?", (cid_conflict,)).fetchone()[0] == "pending"
    links = {frozenset((a, b)): ev for a, b, ev in resolve.extra_links(con)}
    assert links[frozenset((hi_a, hi_b))] == "calib"

    # Turning the switch back off reopens calib_auto pairs cleanly.
    settings.save({"review_calib_auto_merge": False})
    reopened = resolve.apply_calibration(con)
    assert reopened["calib_reopened"] == 1
    assert con.execute("SELECT status FROM match_candidates WHERE id = ?", (cid_high,)).fetchone()[0] == "pending"
    con.close()


def test_a_calibrated_merge_survives_a_small_move_of_the_cutoff(tmp_path, monkeypatch):
    """Each training moves the cutoff and the scores a little. A pair above the cutoff merges;
    afterwards only a clear drop, or evidence against it, undoes the merge."""
    con = _make_db(tmp_path)
    resolve.ensure_schema(con)
    settings.save({"review_calib_auto_merge": True})
    cid, _, _ = _add_pair(con, 1, 2, "linkedin", "phone", {"evidence": "name", "names": "agree"}, 0.8, status="pending")
    con.commit()
    now = {"cutoff": 0.92, "score": 0.93}
    monkeypatch.setattr(resolve_calib, "train_and_score", lambda *a, **k: {"active": True})
    monkeypatch.setattr(resolve_calib, "state", lambda _con: {"high_cutoff": now["cutoff"]})
    monkeypatch.setattr(resolve_calib, "scores", lambda _con: {
        cid: (now["score"], "high" if now["cutoff"] and now["score"] >= now["cutoff"] else "mid", "motivo")})

    def status(cutoff, score):
        now.update(cutoff=cutoff, score=score)
        resolve.apply_calibration(con)
        return con.execute("SELECT status FROM match_candidates WHERE id = ?", (cid,)).fetchone()[0]

    assert status(0.94, 0.93) == "pending"      # never above the cutoff: not merged
    assert status(0.92, 0.93) == "auto"
    assert status(0.94, 0.92) == "auto"         # the cutoff rose past it: still merged
    assert status(0.94, 0.89) == "pending"      # a clear drop
    assert status(0.94, 0.92) == "pending"      # and it takes the full cutoff to merge again
    assert status(0.92, 0.93) == "auto"
    con.execute("UPDATE match_candidates SET p_judge = 0.2 WHERE id = ?", (cid,))
    assert status(0.92, 0.93) == "pending"      # the judge now says no
    con.execute("UPDATE match_candidates SET p_judge = NULL WHERE id = ?", (cid,))
    assert status(0.92, 0.93) == "auto"
    assert status(None, 0.93) == "pending"      # no cutoff reaches the precision asked for
    con.close()


def test_calibration_doubted_auto_merges_rise_to_top_of_merged_review(tmp_path):
    from contacts import people

    con = _make_db(tmp_path)
    db.ddl(con, people.MERGES_SCHEMA)
    resolve_calib.ensure_schema(con)

    # Person 1: auto-merged by weaker evidence ('judge') with high closeness (40.0), NOT doubted.
    ia1 = db.identity_id(con, "email", "alfa1@ex.example")
    ib1 = db.identity_id(con, "phone", "+5511910000001")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'u1', 'Alfa Teste', 0, 'pessoa')")
    con.executemany("INSERT INTO person_identities VALUES (1, ?)", [(ia1,), (ib1,)])
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (1, 40.0, 40.0)")
    con.execute(
        "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
        " VALUES (1, 1, 'judge', ?, ?, ?, ?)",
        (ia1, ib1, json.dumps([ia1]), json.dumps([ib1])),
    )
    cid_ok = con.execute(
        "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
        " VALUES ('u1', 'u1', ?, ?, '{\"evidence\":\"name\",\"relation\":\"same\"}', 0.90, 'auto', 0)",
        (min(ia1, ib1), max(ia1, ib1)),
    ).lastrowid

    # Person 2: auto-merged by stronger evidence ('written') with lower closeness (5.0),
    # flagged as band='low': closeness still wins over calibration doubt across different people.
    ia2 = db.identity_id(con, "email", "beta1@ex.example")
    ib2 = db.identity_id(con, "email", "beta2@ex.example")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (2, 'u2', 'Beta Teste', 0, 'pessoa')")
    con.executemany("INSERT INTO person_identities VALUES (2, ?)", [(ia2,), (ib2,)])
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (2, 5.0, 5.0)")
    con.execute(
        "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
        " VALUES (2, 1, 'written', ?, ?, ?, ?)",
        (ia2, ib2, json.dumps([ia2]), json.dumps([ib2])),
    )
    cid_doubt_low_close = con.execute(
        "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
        " VALUES ('u2', 'u2', ?, ?, '{\"evidence\":\"written\",\"relation\":\"same\"}', 0.85, 'auto', 0)",
        (min(ia2, ib2), max(ia2, ib2)),
    ).lastrowid

    # Person 3: tied on closeness with Person 1 (40.0), stronger evidence ('written'),
    # BUT calibration flags it as band='low': calibration doubt breaks the closeness tie to #1.
    ia3 = db.identity_id(con, "email", "gama1@ex.example")
    ib3 = db.identity_id(con, "email", "gama2@ex.example")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (3, 'u3', 'Gama Teste', 0, 'pessoa')")
    con.executemany("INSERT INTO person_identities VALUES (3, ?)", [(ia3,), (ib3,)])
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (3, 40.0, 40.0)")
    con.execute(
        "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
        " VALUES (3, 1, 'written', ?, ?, ?, ?)",
        (ia3, ib3, json.dumps([ia3]), json.dumps([ib3])),
    )
    cid_doubt_tie = con.execute(
        "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
        " VALUES ('u3', 'u3', ?, ?, '{\"evidence\":\"written\",\"relation\":\"same\"}', 0.85, 'auto', 0)",
        (min(ia3, ib3), max(ia3, ib3)),
    ).lastrowid

    con.execute(
        "INSERT INTO match_calibration_state(id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
        " VALUES (1, 'h', 1, 20, 20, 0.95, 0.05, 0.20, 0.90, '{}', 1)"
    )
    con.executemany(
        "INSERT INTO match_calibration(candidate_id, p_cal, band, reason, updated_at) VALUES (?, ?, ?, ?, 1)",
        [
            (cid_ok, 0.72, "mid", "calibrado nas suas decisões: nome igual"),
            (cid_doubt_low_close, 0.05, "low", "calibrado como diferentes: dois e-mails com o mesmo nome"),
            (cid_doubt_tie, 0.08, "low", "calibrado como diferentes: nome raro"),
        ],
    )
    con.commit()

    items = resolve.merged_pairs_for_review(con, limit=10)
    assert [it["uid"] for it in items] == ["u3", "u1", "u2"]
    assert items[0]["calib_doubt"] is True
    assert items[0]["p_calibrated"] == 0.08
    assert "diferentes" in items[0]["calib_reason"]
    assert items[0]["candidate"]["calib_doubt"] is True
    assert items[1]["calib_doubt"] is False
    assert items[2]["calib_doubt"] is True
    con.close()


def test_side_context_reads_each_side_from_its_own_entry_even_after_a_merge(tmp_path):
    """A confirmed pair is one person now: each side is still measured on its anchor and the
    entry it shares, so decided and pending pairs are described the same way."""
    from contacts import identity

    con = _make_db(tmp_path)
    con.executescript(identity._DERIVED_SCHEMA)
    email = db.identity_id(con, "email", "ana.souza@empresa.example")
    other = db.identity_id(con, "email", "souza.ana@outra.example")
    db.add_card(con, "linkedin", "linkedin", [("linkedin", "ana-souza", "", "")], name="Ana Souza")
    linkedin = db.identity_id(con, "linkedin", "ana-souza")
    phone_card = db.add_card(con, "agenda", "agenda", [("phone", "+5511900000001", "", ""),
                                                       ("email", "souza.ana@outra.example", "", "")], name="Ana Souza")
    # One person now (the owner said so): both pairs' sides must not be read from it.
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'u1', 'Ana Souza', 0, 'pessoa')")
    for iid in (email, other, linkedin):
        con.execute("INSERT INTO person_identities VALUES (1, ?)", (iid,))
    # Mail: Ana wrote twice from her work address; the owner wrote once to each address,
    # and once to both in the same message.
    ids = {}
    for email_value in ("ana.souza@empresa.example", "souza.ana@outra.example", "eu@exemplo.example"):
        ids[email_value] = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)",
                                       (email_value, email_value.split("@")[1])).lastrowid
    def mail(mid, ts, from_me, sender, rcpts):
        con.execute("INSERT INTO messages(id, ts) VALUES (?, ?)", (mid, ts))
        con.execute("INSERT INTO message_flags(message_id, from_me, is_bulk, is_spam, n_rcpt) VALUES (?, ?, 0, 0, ?)",
                    (mid, from_me, len(rcpts)))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', '')", (mid, ids[sender]))
        for r in rcpts:
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', '')", (mid, ids[r]))
    year = 365 * 86400
    mail(1, 10 * year, 0, "ana.souza@empresa.example", ["eu@exemplo.example"])
    mail(2, 11 * year, 0, "ana.souza@empresa.example", ["eu@exemplo.example"])
    mail(3, 12 * year, 1, "eu@exemplo.example", ["ana.souza@empresa.example"])
    mail(4, 20 * year, 1, "eu@exemplo.example", ["souza.ana@outra.example"])
    mail(5, 21 * year, 1, "eu@exemplo.example", ["ana.souza@empresa.example", "souza.ana@outra.example"])
    con.commit()

    records = [{"id": 1, "ident_a": min(email, linkedin), "ident_b": max(email, linkedin)},
               {"id": 2, "ident_a": min(email, other), "ident_b": max(email, other)}]
    # An archive has more identities in its pairs than SQLite takes values in one question.
    con.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 3)
    ctx = resolve_calib._side_context(con, records)
    named = {k: dict(zip(resolve_calib._SIDE_NAMES, v)) for k, v in ctx.items()}
    # e-mail with LinkedIn: one side writes, the other is silent; the LinkedIn side is seen.
    assert named[1]["one_silent"] == 1 and named[1]["both_active"] == 0 and named[1]["linkedin_side"] == 1
    # two addresses: the second side is its agenda entry (phone + address), they met in one message,
    # the owner wrote to both, and the corporate domains differ.
    two = named[2]
    assert two["agenda_side"] == 1 and two["log_same_email"] > 0 and two["log_owner_wrote_min"] > 0
    assert two["both_email"] == 1 and two["corp_domains_differ"] == 1
    assert two["log_side_size"] > 0 and phone_card
    con.close()


def test_cutoffs_are_measured_on_pairs_that_look_like_the_waiting_ones():
    import numpy as np

    # 30 decided pairs at 0.95: 28 right. The two wrong ones look like what waits (heavy weight).
    oof = np.full(30, 0.95)
    y = np.ones(30, dtype=int)
    y[:2] = 0
    plain = resolve_calib._measure_cutoffs(oof, y, 0.95, 0.90, min_support=10)
    assert plain[1] == 0.95   # 93% right as decided
    w = np.ones(30)
    w[:2] = 8.0
    weighted = resolve_calib._measure_cutoffs(oof, y, 0.95, 0.90, min_support=10, weights=w)
    assert weighted[1] is None   # 28 / 44 in weight: not good enough for what waits
    # Scores rounded as stored still clear a cutoff drawn from them (0.99527 -> 0.9953).
    oof = np.r_[np.full(20, 0.99527), np.full(20, 0.00473)]
    y = np.r_[np.ones(20, dtype=int), np.zeros(20, dtype=int)]
    low, high, _ = resolve_calib._measure_cutoffs(oof, y, 0.95, 0.98, min_support=10)
    assert low == 0.0047 and high == 0.9953


def test_side_context_counts_who_else_has_the_name_and_reads_the_company_in_the_other_sides_words(tmp_path):
    from contacts import identity

    con = _make_db(tmp_path)
    con.executescript(identity._DERIVED_SCHEMA)
    db.add_card(con, "linkedin", "linkedin", [("linkedin", "bruna-tavolari", "", "")], name="Bruna Tavolari",
                org="Oficina Quimera Ltda")
    db.add_card(con, "linkedin", "linkedin", [("linkedin", "caio-menotti", "", "")], name="Caio Menotti", org="Freelancer")
    for n in (1, 2, 3):      # three others who could be "Caio Menotti"
        db.add_card(con, "whatsapp", "whatsapp", [("phone", f"+551190000000{n}", "", "")], name=f"Caio {'Xyz'[n - 1]}avier Menotti")
    mails = {}
    for value in ("bt@correio.example", "caio@correio.example"):
        mails[value] = db.identity_id(con, "email", value)
        con.execute("INSERT INTO addresses(email, domain) VALUES (?, 'correio.example')", (value,))
    for pid, (iid,) in enumerate(con.execute("SELECT id FROM identities ORDER BY id").fetchall(), start=1):
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, 'x', 0, 'pessoa')", (pid, f"u{pid}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    for mid, (value, name, body) in enumerate((
            ("bt@correio.example", "Bruna Tavolari", "Segue o projeto.\n--\nBruna Tavolari\nOFICINA QUIMERA LTDA"),
            ("caio@correio.example", "Caio Menotti", "Sou freelancer, falamos amanhã.")), start=1):
        con.execute("INSERT INTO messages(id, ts, body) VALUES (?, ?, ?)", (mid, mid * 86400, body))
        con.execute("INSERT INTO message_flags(message_id, from_me, is_bulk, is_spam, n_rcpt) VALUES (?, 0, 0, 0, 1)", (mid,))
        con.execute("INSERT INTO message_addresses SELECT ?, id, 'from', ? FROM addresses WHERE email = ?", (mid, name, value))
    con.commit()

    def pair(cid, slug, value):
        return {"id": cid, "ident_a": db.identity_id(con, "linkedin", slug), "ident_b": mails[value]}
    ctx = resolve_calib._side_context(con, [pair(1, "bruna-tavolari", "bt@correio.example"),
                                            pair(2, "caio-menotti", "caio@correio.example")])
    bruna, caio = (dict(zip(resolve_calib._SIDE_NAMES, ctx[i])) for i in (1, 2))
    assert bruna["log_rivals_max"] == 0 and bruna["org_named"] == 1 and bruna["names_in_common"] == 2
    assert round(2.718281828 ** caio["log_rivals_min"]) == 1 + 3   # the three, not the pair itself
    assert caio["org_named"] == 0                                  # "freelancer" is no company
    con.close()


def test_side_context_leaves_out_an_address_a_profile_only_lists(tmp_path):
    """A LinkedIn profile that shows an address in its contact window is still "a profile":
    the pair with someone's mailbox address reads the same as before, while an address the
    export itself gives for the connection counts as it always did."""
    from contacts import identity, sources

    con = _make_db(tmp_path)
    con.executescript(identity._DERIVED_SCHEMA)
    db.add_card(con, "linkedin", "export.zip", [("linkedin", "dora-valim", "", "")], name="Dora Valim")
    mail = db.identity_id(con, "email", "dora@trabalho.example")
    con.execute("INSERT INTO addresses(email, domain) VALUES ('dora@trabalho.example', 'trabalho.example')")
    con.commit()
    record = [{"id": 1, "ident_a": db.identity_id(con, "linkedin", "dora-valim"), "ident_b": mail}]
    plain = resolve_calib._side_context(con, record)[1]

    listed = db.add_card(con, "linkedin", sources.CONTACT_INFO_SOURCE,
                         [("linkedin", "dora-valim", "", ""), ("email", "dora.valim.inventada@gmail.com", "linkedin", "")])
    con.commit()
    assert resolve_calib._side_context(con, record)[1] == plain

    con.execute("UPDATE cards SET source = 'export.zip' WHERE id = ?", (listed,))   # the export's own column
    con.commit()
    counted = dict(zip(resolve_calib._SIDE_NAMES, resolve_calib._side_context(con, record)[1]))
    assert counted["both_email"] == 1 and counted["free_mail"] == 1
    assert dict(zip(resolve_calib._SIDE_NAMES, plain))["both_email"] == 0
    con.close()

