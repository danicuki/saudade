"""Reads made once for many people give what the same question asked person by person gives
(the invented demo archive), and a page does not ask the base once per person."""

import time
from collections import defaultdict

import pytest


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    import demo
    from contacts import db, paths

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path_factory.mktemp("fast") / "demo.db", n_people=160, quiet=True)
    con = db.connect()
    yield con
    con.close()
    db.DB, paths.DB = keep


@pytest.fixture
def statements(con):
    """Every statement the base runs from here on."""
    seen = []
    con.set_trace_callback(seen.append)
    yield seen
    con.set_trace_callback(None)


def everyone(con) -> list[int]:
    return [pid for (pid,) in con.execute("SELECT id FROM people ORDER BY id")]


def test_best_emails_is_best_email_for_each_person(con):
    from contacts import deliverability

    pids = everyone(con)
    one_by_one = {pid: deliverability.best_email(con, pid) for pid in pids}
    assert deliverability.best_emails(con, pids) == one_by_one and any(one_by_one.values())
    some = pids[::7]
    assert deliverability.best_emails(con, some) == {pid: one_by_one[pid] for pid in some}


def test_campaign_roles_are_those_of_each_person(con):
    from contacts import campaigns, tags

    roles = campaigns._Roles(con)
    for pid in everyone(con):
        told = tags.owner_said(con, pid)
        model = tags.model_tags(con, pid)
        assert roles.closeness.get(pid) == ((told or {}).get("closeness") or None)
        assert (pid in roles.told) == bool(told and told["roles"])
        assert (pid in roles.assessed) == bool(told and told["roles"] or model)
        known = [r for r in tags.effective_roles(con, pid) if r["source"] != "estimado"]
        assert roles.of.get(pid, {}) == {r["tag"]: "passado" if r["when"] == "passado" else "hoje" for r in known}
    assert roles.of and roles.told


def test_reconnect_reads_the_ways_of_the_dossier_and_asks_little(con, statements):
    """The ways to reach someone are those their page shows; the number of statements does not
    follow the number of people who drifted away."""
    from contacts import campaigns, dossier

    ways, now = campaigns._dossier_ways(con), int(time.time())
    for pid in everyone(con)[::5]:
        whole, part = dossier.build(con, pid, now=now), ways(pid, now=now)
        assert part == {"identities": whole["identities"], "reach": whole["reach"]}
    assert ways(-1) is None

    campaigns.reconnect_suggestions(con, 3)
    del statements[:]
    assert campaigns.reconnect_suggestions(con, 3)
    assert sum("SELECT pi.person_id, i.value" in s for s in statements) == 1   # the best address, for all at once


def test_the_last_message_of_each_chat_is_the_latest_one(con):
    from contacts import campaigns

    latest: dict = defaultdict(dict)
    for iid, source, last in con.execute(
            "SELECT cm.identity_id, t.source, MAX(m.ts) FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
            " JOIN chat_messages m ON m.thread_id = t.id WHERE t.is_group = 0 GROUP BY cm.identity_id, t.source"):
        latest[iid][source] = last
    assert {k: v for k, v in campaigns._Reach(con, {}, 0).chat_last.items() if v} == latest and latest
