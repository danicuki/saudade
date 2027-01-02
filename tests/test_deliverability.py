"""Deliverability tests on a synthetic mailbox. Every name, address and domain
here is invented; DNS is faked, nothing goes to the network."""

import argparse
import json
import sqlite3
import subprocess
from datetime import date, datetime, timezone

import pytest

from contacts import closeness, db, identity, paths
from contacts import deliverability as dl

OWNER = "owner@example.com"
TODAY = date(2026, 11, 1)
NOW = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp())


def ts(year: int, month: int = 6) -> int:
    return int(datetime(year, month, 1, tzinfo=timezone.utc).timestamp())


# --- synthetic notices --------------------------------------------------------

POSTFIX = b"""From: MAILER-DAEMON@mx.example.org (Mail Delivery System)
To: owner@example.com
Subject: Undelivered Mail Returned to Sender
MIME-Version: 1.0
Content-Type: multipart/report; report-type=delivery-status; boundary="BB"

--BB
Content-Type: text/plain

This is the mail system at host mx.example.org.

I'm sorry to have to inform you that your message could not
be delivered to one or more recipients.

<ana@example.net>: host mx.example.net said: 550 5.1.1 <ana@example.net>:
    Recipient address rejected: User unknown

--BB
Content-Type: message/delivery-status

Reporting-MTA: dns; mx.example.org

Final-Recipient: rfc822; ana@example.net
Action: failed
Status: 5.1.1
Diagnostic-Code: smtp; 550 5.1.1 User unknown

--BB
Content-Type: message/rfc822

From: owner@example.com
To: ana@example.net
Cc: carla@example.org
Subject: oi

Oi Ana, a Carla (carla@example.org) mandou um abraco.
--BB--
"""

QMAIL = b"""From: MAILER-DAEMON@mail.example.net
To: owner@example.com
Subject: failure notice

Hi. This is the qmail-send program at mail.example.net.
I'm afraid I wasn't able to deliver your message to the following addresses.
This is a permanent error; I've given up. Sorry it didn't work out.

<beto@example.net>:
Sorry, no mailbox here by that name. (#5.1.1)

--- Below this line is a copy of the message.

Return-Path: <owner@example.com>
To: beto@example.net
Cc: joao@example.org

Fala Beto, o Joao (joao@example.org) does not exist mais no grupo, user unknown.
"""

GMAIL_FULL = b"""From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>
To: owner@example.com
X-Failed-Recipients: ines@example.net
Subject: Delivery Status Notification (Failure)
Content-Type: text/plain; charset=UTF-8

Delivery to the following recipient failed permanently:

     ines@example.net

Technical details of permanent failure:
The email account that you tried to reach is over quota. 552 5.2.2

----- Original message -----

To: ines@example.net
Cc: carla@example.org
"""

GMAIL_DELAY = b"""From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>
To: owner@example.com
Subject: Delivery Status Notification (Delay)
Content-Type: text/plain; charset=UTF-8

This is an automatically generated Delivery Status Notification

THIS IS A WARNING MESSAGE ONLY.

Delivery to the following recipient has been delayed:

     joao@example.org

Message will be retried for 2 more day(s)

Technical details of temporary failure:
The recipient server did not accept our requests to connect. 421 4.4.0 timed out
"""

EXCHANGE_BODY = """Delivery has failed to these recipients or groups:

otto@example.com
The e-mail address you entered couldn't be found. Please check the recipient's e-mail address.

Diagnostic information for administrators:
Remote Server returned '550 5.1.1 RESOLVER.ADR.RecipNotFound; not found'

Original message headers:

To: otto@example.com
Cc: carla@example.org
"""

CRON = b"""From: root@server.example.com
To: owner@example.com
Subject: Cron <root@server> logwatch

Rejected: carla@example.org user unknown 550 5.1.1
"""


def test_postfix_report_names_only_the_failed_recipient():
    assert dl.read_notice(POSTFIX) == {"ana@example.net": ("hard", "5.1.1")}


def test_forwarding_address_fails_with_its_target():
    raw = POSTFIX.replace(b"Final-Recipient: rfc822; ana@example.net",
                          b"Original-Recipient: rfc822;ana@example.net\nFinal-Recipient: rfc822; ana@old.example")
    assert dl.read_notice(raw) == {"ana@example.net": ("hard", "5.1.1"), "ana@old.example": ("hard", "5.1.1")}


def test_text_notice_ignores_addresses_in_the_copy_of_the_message():
    assert dl.read_notice(QMAIL) == {"beto@example.net": ("hard", "5.1.1")}


def test_gmail_over_quota_is_a_full_mailbox():
    assert dl.read_notice(GMAIL_FULL) == {"ines@example.net": ("full", "5.2.2")}


def test_delay_is_soft():
    assert dl.read_notice(GMAIL_DELAY) == {"joao@example.org": ("soft", "4.4.0")}


def test_stored_text_when_the_raw_message_is_missing():
    found = dl.read_notice(None, EXCHANGE_BODY, "Undeliverable: oi")
    assert found == {"otto@example.com": ("hard", "5.1.1")}


def test_policy_rejection_is_soft_and_unknown_user_is_hard():
    assert dl.failure_kind("550 5.7.1 Message rejected as spam") == "soft"
    assert dl.failure_kind("550 Requested action not taken: mailbox unavailable") == "hard"
    assert dl.failure_kind("550 5.7.1 Requested action not taken: mailbox unavailable") == "soft"
    assert dl.failure_kind("550 5.7.1 Recipient address rejected: user unknown") == "hard"
    assert dl.failure_kind("Conta de usuário inexistente") == "hard"
    assert dl.failure_kind("A caixa postal está cheia") == "full"
    assert dl.failure_kind("Obrigado pela mensagem") is None


def test_what_looks_like_a_bounce():
    assert dl.looks_like_bounce("mailer-daemon@googlemail.com", "Mail Delivery Subsystem", "x")
    assert dl.looks_like_bounce("postmaster@example.org", None, "Undeliverable: oi")
    assert dl.looks_like_bounce("someone@example.org", None, "Mensagem não entregue")
    assert not dl.looks_like_bounce("ana@example.net", "Ana", "Re: Undeliverable: oi")
    assert not dl.looks_like_bounce("root@server.example.com", None, "Cron <root@server> logwatch")


# --- DNS ------------------------------------------------------------------------

NULL_MX = """;; Got answer:
;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 751
;; flags: qr rd ra; QUERY: 1, ANSWER: 1, AUTHORITY: 0, ADDITIONAL: 1

;; ANSWER SECTION:
example.com.\t\t300\tIN\tMX\t0 .
"""


def test_parse_dig():
    assert dl.parse_dig(NULL_MX, "MX") == ("NOERROR", ["0 ."])
    assert dl.parse_dig(";; ->>HEADER<<- opcode: QUERY, status: NXDOMAIN, id: 1\n", "MX") == ("NXDOMAIN", [])
    assert dl.parse_dig(";; communications error: timed out\n", "MX") == (None, [])


def test_resolve(monkeypatch):
    answers = {}
    monkeypatch.setattr(dl, "_dig", lambda domain, rtype: answers[(domain, rtype)])
    answers[("a.example", "MX")] = ("NXDOMAIN", [])
    answers[("b.example", "MX")] = ("NOERROR", ["0 ."])
    answers[("c.example", "MX")] = ("NOERROR", [])
    answers[("c.example", "A")] = ("NOERROR", ["192.0.2.1"])
    answers[("d.example", "MX")] = ("SERVFAIL", [])
    answers[("e.example", "MX")] = ("NOERROR", ["10 mx.e.example."])
    assert dl.resolve("a.example") == (0, 0, 0, "NXDOMAIN")
    assert dl.resolve("b.example") == (0, None, 1, "NOERROR")
    assert dl.resolve("c.example") == (0, 1, 0, "NOERROR")
    assert dl.resolve("d.example") == (None, None, None, "SERVFAIL")
    assert dl.resolve("e.example") == (1, None, 0, "NOERROR")
    states = [dl.domain_state(dl.resolve(f"{c}.example")) for c in "abcde"]
    assert states == ["gone", "no_mx", "ok", "unknown", "ok"]


def test_ascii_domain():
    assert dl.ascii_domain("Example.COM.") == "example.com"
    assert dl.ascii_domain("-bad.example") is None
    assert dl.ascii_domain("localhost") is None


def test_known_purgers():
    assert dl.known_purger("hotmail.com.br") == "Microsoft"
    assert dl.known_purger("yahoo.co.uk") == "Yahoo"
    assert dl.known_purger("aol.com") == "AOL"
    assert dl.known_purger("gmail.com") is None
    assert dl.known_purger("live.example.edu") is None


# --- rules ----------------------------------------------------------------------


def judge(**kw):
    base = dict(last_in=None, last_out=None, bounces=[], domain="ok", purge=None, newer=None, now=NOW)
    return dl.verdict(**{**base, **kw})[:2]


def test_verdict_rules():
    assert judge(last_in=ts(2010), bounces=[(ts(2012), "hard", "5.1.1")]) == ("dead", "bounce")
    assert judge(last_in=ts(2025), bounces=[(ts(2012), "hard", "")]) == ("active", "inbound")
    assert judge(last_in=ts(2025), domain="gone") == ("dead", "no_domain")
    assert judge(last_in=ts(2016), domain="no_mx") == ("dead", "no_mx")
    assert judge(last_in=ts(2010), newer=ts(2020)) == ("stale", "superseded")
    assert judge(last_in=ts(2018), newer=ts(2018, 9)) == ("valid", "ok")  # used side by side
    assert judge(last_in=ts(2014), bounces=[(ts(2016), "full", "")]) == ("stale", "full")
    assert judge(last_in=ts(2019), bounces=[(ts(2021), "soft", "")]) == ("valid", "ok")
    assert judge(last_in=ts(2015), purge="a Microsoft apaga contas paradas") == ("stale", "purge")
    assert judge(last_out=ts(2020), kept_since=ts(2008, 1)) == ("valid", "ok")
    assert judge() == ("unknown", "no_history")
    assert judge(last_in=ts(2015), domain="unknown") == ("unknown", "dns_error")


def test_no_bounce_proves_nothing_before_the_mailbox_kept_them_or_after_ten_years():
    kept = ts(2008, 1)
    full = lambda **kw: dl.verdict(**{**dict(last_in=None, last_out=None, bounces=[], domain="ok",  # noqa: E731
                                            purge=None, newer=None, now=NOW), **kw})
    # Written once in 1997, never answered: the mailbox did not keep failures back then.
    status, rule, reason = full(last_out=ts(1997), kept_since=kept)
    assert (status, rule) == ("unknown", "unanswered") and "nenhum erro de entrega" not in reason
    assert judge(last_out=ts(2015)) == ("unknown", "unanswered")       # the mailbox never kept enough notices
    assert judge(last_out=ts(2007, 12), kept_since=kept) == ("unknown", "unanswered")
    # A send the mailbox would have seen fail is proof, for ten years.
    status, rule, reason = full(last_out=ts(2020), kept_since=kept)
    assert (status, rule) == ("valid", "ok") and "2020-06" in reason and "sem erro de entrega" in reason
    assert judge(last_out=ts(2012), kept_since=kept) == ("unknown", "old")
    # Mail from the address is proof too, for ten years.
    assert judge(last_in=ts(2010)) == ("unknown", "old")
    assert judge(last_in=ts(2010), last_out=ts(2010, 7), kept_since=kept) == ("unknown", "old")
    status, rule, reason = full(last_in=ts(1999), last_out=ts(2020), kept_since=kept)
    assert (status, rule) == ("valid", "ok") and "2020-06" in reason and "1999-06" in reason
    edge = NOW - dl.OLD_DAYS * dl.DAY
    assert judge(last_in=edge) == ("valid", "ok")
    assert judge(last_in=edge - dl.DAY) == ("unknown", "old")
    # The stronger rules still come first.
    assert judge(last_in=ts(2001), purge="a Yahoo apaga contas paradas") == ("stale", "purge")
    assert judge(last_out=ts(1997), domain="gone") == ("dead", "no_domain")
    assert {"unanswered", "old"} <= set(dl.RULES)


KEPT = ts(2008, 1)
PURGES = "a Microsoft apaga contas paradas"


def test_a_recent_tested_send_lifts_the_purge_verdict():
    # Wrote in 2022, the owner wrote last month with no failure: the account is still there.
    assert judge(last_in=ts(2022), last_out=ts(2026, 10), purge=PURGES, kept_since=KEPT) == ("valid", "ok")
    # Over a year since that send: the provider may have deleted it by now, and the reason says so.
    status, rule, reason = dl.verdict(last_in=ts(2022), last_out=ts(2024), bounces=[], domain="ok", purge=PURGES,
                                      newer=None, now=NOW, kept_since=KEPT)
    assert (status, rule) == ("stale", "purge") and "2024-06" in reason and PURGES in reason
    # A send from before the mailbox kept failures proves nothing.
    assert judge(last_in=ts(2022), last_out=ts(2026, 10), purge=PURGES) == ("stale", "purge")
    edge = NOW - dl.PURGE_IDLE_DAYS * dl.DAY
    assert judge(last_in=ts(2020), last_out=edge, purge=PURGES, kept_since=KEPT) == ("valid", "ok")
    assert judge(last_in=ts(2020), last_out=edge - dl.DAY, purge=PURGES, kept_since=KEPT) == ("stale", "purge")


def test_a_tested_send_well_after_a_full_mailbox_lifts_it():
    full = [(ts(2016), "full", "5.2.2")]
    assert judge(last_in=ts(2014), last_out=ts(2020), bounces=full, kept_since=KEPT) == ("valid", "ok")
    # A send right after the notice may still be the same full mailbox.
    assert judge(last_in=ts(2014), last_out=ts(2016) + 10 * dl.DAY, bounces=full, kept_since=KEPT) == ("stale", "full")
    assert judge(last_in=ts(2014), last_out=ts(2020), bounces=full) == ("stale", "full")   # not a tested send


def test_a_hard_bounce_stays_dead_but_says_the_owner_wrote_later():
    hard = [(ts(2012), "hard", "5.1.1")]
    status, rule, reason = dl.verdict(last_in=ts(2010), last_out=ts(2020), bounces=hard, domain="ok", purge=None,
                                      newer=None, now=NOW, kept_since=KEPT)
    assert (status, rule) == ("dead", "bounce")
    assert "2012-06 (5.1.1)" in reason and "você escreveu em 2020-06 depois, sem novo erro registrado" in reason
    _, _, reason = dl.verdict(last_in=ts(2010), last_out=ts(2011), bounces=hard, domain="ok", purge=None,
                              newer=None, now=NOW, kept_since=KEPT)
    assert "depois, sem novo erro" not in reason


def test_refresh_lets_later_sends_count_against_purge_and_full(tmp_path, capsys):
    b = Box(tmp_path)
    for month in range(1, 7):  # six notices in 2009: from then on, failures were kept
        b.bounce(ts(2009, month), body=EXCHANGE_BODY.replace("otto@example.com", f"z{month}@example.com"),
                 subject="Undeliverable: oi")
    b.exchange("lu@hotmail.com", 2022)
    b.mail(OWNER, "lu@hotmail.com", ts(2026, 10))                  # last month, no failure
    b.exchange("mel@mel.example", 2014)
    b.bounce(ts(2016), GMAIL_FULL.replace(b"ines@example.net", b"mel@mel.example"),
             subject="Delivery Status Notification (Failure)")
    b.mail(OWNER, "mel@mel.example", ts(2020))                     # years after the full mailbox, no failure
    b.exchange("nei@nei.example", 2010)
    b.bounce(ts(2012, 2), POSTFIX.replace(b"ana@example.net", b"nei@nei.example"))
    b.mail(OWNER, "nei@nei.example", ts(2020))                     # after the hard bounce, no new failure
    b.exchange("olga@olga.example", 2010)
    b.bounce(ts(2012, 3), POSTFIX.replace(b"ana@example.net", b"olga@olga.example"))
    b.exchange("olga@olga.example", 2025)                          # wrote again after the bounce
    con = b.finish([["lu@hotmail.com"], ["mel@mel.example"], ["nei@nei.example"], ["olga@olga.example"]])
    summary = dl.refresh(con, resolver=FakeDNS(), mbox=b.mbox_path, today=TODAY, dns=True, config=DNS_ON)
    got = {e: (s, r) for e, s, r in con.execute("SELECT email, status, rule FROM email_status")}
    assert got == {"lu@hotmail.com": ("valid", "ok"), "mel@mel.example": ("valid", "ok"),
                   "nei@nei.example": ("dead", "bounce"), "olga@olga.example": ("active", "inbound")}
    reason = con.execute("SELECT reason FROM email_status WHERE email = 'nei@nei.example'").fetchone()[0]
    assert "você escreveu em 2020-06 depois" in reason
    capsys.readouterr()
    dl.report(con, summary)
    assert "endereços com erro que voltaram a escrever depois: 1" in capsys.readouterr().out   # Olga, not Mel


def test_purge_evidence_counts_sends_after_a_year_of_silence():
    timelines = {
        "kai@oldisp.example": [(ts(2009), True), (ts(2013), False)],
        "lia@oldisp.example": [(ts(2009), True), (ts(2013), False)],
        "max@oldisp.example": [(ts(2009), True), (ts(2013), False)],
        "nina@oldisp.example": [(ts(2012, 12), True), (ts(2013), False)],  # not silent: not a test
        "rui@big.example": [(ts(2009), True), (ts(2013), False)],
    }
    bounces = {"kai@oldisp.example": [(ts(2013, 7), "hard", "")], "lia@oldisp.example": [(ts(2013, 7), "full", "")]}
    evidence = dl.purge_evidence(timelines, bounces, ts(2010))
    assert evidence == {"oldisp.example": (2, 3), "big.example": (0, 1)}
    assert dl.purge_evidence(timelines, bounces, ts(2014)) == {}  # bounces were not kept back then
    assert dl.purge_evidence(timelines, bounces, None) == {}


# --- the whole thing on a synthetic mailbox ---------------------------------------


class Box:
    """A tiny mailbox: SQLite tables as `ingest` and `identify` leave them, plus an mbox."""

    def __init__(self, tmp_path):
        self.con = sqlite3.connect(tmp_path / "contacts.db")
        self.con.executescript(db.RAW_SCHEMA + db.CURATED_SCHEMA + db.PEOPLE_SCHEMA)
        self.con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
        self.con.execute("INSERT INTO label_kinds VALUES ('Sent', 'sent', 0)")
        self.con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1)", (OWNER,))
        self.mbox_path = tmp_path / "all-mail.mbox"
        self.mbox = bytearray()
        self.ids: dict[str, int] = {}
        self.n = 0

    def _address(self, email: str) -> int:
        if email not in self.ids:
            self.ids[email] = len(self.ids) + 1
            self.con.execute("INSERT INTO addresses VALUES (?, ?, ?)", (self.ids[email], email, email.split("@")[1]))
        return self.ids[email]

    def mail(self, sender, to, when, subject="oi", body="texto", raw=None, name=None):
        self.n += 1
        gm = str(1_000_000 + self.n)
        offset = length = None
        if raw is not None:
            entry = f"From {gm}@xxx Thu Dec 02 15:01:35 +0000 2021\n".encode() + raw
            offset, length = len(self.mbox), len(entry)
            self.mbox += entry + b"\n"
        self.con.execute(
            "INSERT INTO messages(id, gm_msgid, ts, subject, body, body_new, has_unsub, auto_submitted,"
            " mbox_offset, mbox_length) VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?)",
            (self.n, gm, when, subject, body, body, offset, length),
        )
        self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (self.n, self._address(sender), name))
        for rcpt in [to] if isinstance(to, str) else to:
            self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (self.n, self._address(rcpt)))
        if sender == OWNER:
            self.con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (self.n,))

    def exchange(self, other, *years):
        for year in years:
            self.mail(other, OWNER, ts(year, 3))
            self.mail(OWNER, other, ts(year, 4))

    def bounce(self, when, raw=None, body="", subject="Undeliverable"):
        self.mail("mailer-daemon@mx.example.org", OWNER, when, subject, body, raw, "Mail Delivery System")

    def finish(self, people: list[list[str]]):
        self.mbox_path.write_bytes(bytes(self.mbox))
        identity._derive(self.con)
        self.con.executescript(closeness.SCHEMA)
        for pid, emails in enumerate(people, start=1):
            self.con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"p{pid}", f"P{pid}"))
            for email in emails:
                self.con.execute("INSERT INTO person_identities VALUES (?, ?)",
                                 (pid, db.identity_id(self.con, "email", email)))
            self.con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, ?, ?)", (pid, 50.0 - pid, 60.0))
        self.con.commit()
        return self.con


DNS = {
    "gone.example": (0, 0, 0, "NXDOMAIN"),
    "nomail.example": (0, 0, 0, "NOERROR"),
    "flaky.example": (None, None, None, "SERVFAIL"),
}


class FakeDNS:
    def __init__(self):
        self.asked: list[str] = []

    def __call__(self, domain):
        self.asked.append(domain)
        return DNS.get(domain, (1, None, 0, "NOERROR"))


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    b.exchange("ana@example.net", 2010)
    b.mail(OWNER, "ana@example.net", ts(2012, 1))
    b.bounce(ts(2012, 2), POSTFIX)
    b.exchange("beto@example.net", 2010, 2025)
    b.bounce(ts(2012, 3), QMAIL, subject="failure notice")
    b.exchange("carla@example.org", 2024)
    b.exchange("dora@oldjob.example", 2008)
    b.exchange("dora@example.com", 2020)
    b.exchange("edu@hotmail.com", 2015)
    b.exchange("fabio@gone.example", 2016)
    b.exchange("gil@nomail.example", 2016)
    b.exchange("ines@example.net", 2014)
    b.bounce(ts(2016), GMAIL_FULL, subject="Delivery Status Notification (Failure)")
    b.exchange("joao@example.org", 2013, 2019)
    b.bounce(ts(2016, 2), GMAIL_DELAY, subject="Delivery Status Notification (Delay)")
    b.exchange("otto@example.com", 2009)
    b.bounce(ts(2014), body=EXCHANGE_BODY, subject="Undeliverable: oi")  # not in the mbox
    b.exchange("pia@flaky.example", 2012)
    b.mail("root@server.example.com", OWNER, ts(2015), "Cron <root@server> logwatch", raw=CRON)
    b.mail("carla@example.org", OWNER, ts(2017), "Re: Undeliverable: oi", "ana@example.net user unknown")
    people = [["ana@example.net"], ["beto@example.net"], ["carla@example.org"],
              ["dora@oldjob.example", "dora@example.com"], ["edu@hotmail.com"], ["fabio@gone.example"],
              ["gil@nomail.example"], ["ines@example.net"], ["joao@example.org"], ["otto@example.com"],
              ["pia@flaky.example"], ["hugo@example.com"]]
    b.finish(people)
    return b


EXPECTED = {
    "ana@example.net": ("dead", "bounce"),
    "beto@example.net": ("active", "inbound"),
    "carla@example.org": ("active", "inbound"),
    "dora@oldjob.example": ("stale", "superseded"),
    "dora@example.com": ("valid", "ok"),
    "edu@hotmail.com": ("stale", "purge"),
    "fabio@gone.example": ("dead", "no_domain"),
    "gil@nomail.example": ("dead", "no_mx"),
    "ines@example.net": ("stale", "full"),
    "joao@example.org": ("valid", "ok"),
    "otto@example.com": ("dead", "bounce"),
    "pia@flaky.example": ("unknown", "dns_error"),
    "hugo@example.com": ("unknown", "no_history"),
    "root@server.example.com": ("unknown", "old"),  # wrote once, in 2015; not a machine by its name
}
DNS_ON = {"online": {"dns": True}}


def test_refresh_end_to_end(box, capsys):
    summary = dl.refresh(box.con, resolver=FakeDNS(), mbox=box.mbox_path, today=TODAY, dns=True, config=DNS_ON)
    con = box.con
    got = {e: (s, r) for e, s, r in con.execute("SELECT email, status, rule FROM email_status")}
    assert got == EXPECTED
    assert summary["notices"] == 5
    bounced = con.execute("SELECT email, kind, code FROM email_bounces ORDER BY email").fetchall()
    assert bounced == [("ana@example.net", "hard", "5.1.1"), ("beto@example.net", "hard", "5.1.1"),
                       ("ines@example.net", "full", "5.2.2"), ("joao@example.org", "soft", "4.4.0"),
                       ("otto@example.com", "hard", "5.1.1")]
    last = con.execute("SELECT last_inbound, last_bounce FROM email_status WHERE email = 'beto@example.net'").fetchone()
    assert last == (ts(2025, 3), ts(2012, 3))

    assert dl.status_of(con, "ANA@example.net")[0] == "dead"
    assert dl.status_of(con, "nobody@example.net")[0] == "unknown"
    assert dl.best_email(con, 1) is None                      # only a dead address
    assert dl.best_email(con, 4) == ("dora@example.com", "valid")
    assert dl.best_email(con, 12) == ("hugo@example.com", "unknown")
    assert dl.best_emails(con, [1, 3, 99]) == {1: None, 3: ("carla@example.org", "active"), 99: None}

    capsys.readouterr()
    dl.report(con, summary)
    out = capsys.readouterr().out
    assert "E-MAILS PESSOAIS: 14" in out
    for secret in [*EXPECTED, *{e.split("@")[1] for e in EXPECTED}, "Mail Delivery"]:
        assert secret not in out  # aggregates only


def test_dns_is_cached_and_failures_are_retried(box):
    dns = FakeDNS()
    ask = lambda today: dl.refresh(box.con, resolver=dns, mbox=box.mbox_path, today=today,  # noqa: E731
                                   dns=True, config=DNS_ON)
    ask(TODAY)
    assert "example.net" in dns.asked and len(dns.asked) == len(set(dns.asked))
    dns.asked.clear()
    ask(TODAY)
    assert dns.asked == ["flaky.example"]
    dns.asked.clear()
    ask(date(2027, 1, 15))
    assert "example.net" in dns.asked  # a month later everything is asked again


def test_a_failed_recheck_never_overwrites_a_cached_answer(box):
    dl.refresh(box.con, resolver=FakeDNS(), mbox=box.mbox_path, today=TODAY, dns=True, config=DNS_ON)
    row = "SELECT has_mx, has_a, null_mx, rcode, checked_at FROM domain_dns WHERE domain = ?"
    gone, example = box.con.execute(row, ("gone.example",)).fetchone(), box.con.execute(row, ("example.org",)).fetchone()
    asked = []

    def down(domain):  # 31 days later every answer is old, and DNS does not answer
        asked.append(domain)
        return None, None, None, "error"

    later = date(2026, 12, 2)
    dl.refresh(box.con, resolver=down, mbox=box.mbox_path, today=later, dns=True, config=DNS_ON)
    assert {"gone.example", "nomail.example", "example.org"} <= set(asked)
    assert box.con.execute(row, ("gone.example",)).fetchone() == gone          # the old answer and its date stay
    assert box.con.execute(row, ("example.org",)).fetchone() == example
    got = {e: (s, r) for e, s, r in box.con.execute("SELECT email, status, rule FROM email_status")}
    assert got["fabio@gone.example"] == ("dead", "no_domain") and got["gil@nomail.example"] == ("dead", "no_mx")
    assert got["joao@example.org"] == ("valid", "ok")
    # A failure over a failure is recorded, and the old answers are asked again next time.
    later_ts = int(datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp())
    assert box.con.execute(row, ("flaky.example",)).fetchone()[3:] == ("error", later_ts)
    dns = FakeDNS()
    dl.refresh(box.con, resolver=dns, mbox=box.mbox_path, today=later, dns=True, config=DNS_ON)
    assert "gone.example" in dns.asked


def test_dns_stops_when_a_whole_batch_gets_no_answer(box, monkeypatch, capsys):
    monkeypatch.setattr(dl, "DNS_BATCH", 3)
    asked = []

    def down(domain):
        asked.append(domain)
        return None, None, None, "SERVFAIL"

    summary = dl.refresh(box.con, resolver=down, mbox=box.mbox_path, today=TODAY, dns=True, config=DNS_ON)
    assert summary["dns_asked"] == len(asked) == 3
    assert [s for *_, s in outbound(box.con)] == ["0 com resposta, 3 sem"]
    assert "não respondeu a nenhum" in capsys.readouterr().out


def test_without_dns_nothing_is_asked(box):
    dns = FakeDNS()
    dl.refresh(box.con, resolver=dns, mbox=box.mbox_path, today=TODAY, dns=False, config=DNS_ON)
    assert dns.asked == []
    assert dl.status_of(box.con, "joao@example.org")[0] == "unknown"
    assert dl.status_of(box.con, "ana@example.net")[0] == "dead"  # bounces need no DNS


def outbound(con):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone():
        return []
    return con.execute("SELECT provider, what, person_uid, status FROM outbound_log ORDER BY id").fetchall()


def test_dns_is_off_unless_the_owner_turns_it_on(box, capsys):
    dns = FakeDNS()
    dl.refresh(box.con, resolver=dns, mbox=box.mbox_path, today=TODAY)  # the default: no DNS at all
    for config in ({}, {"online": {}}, {"online": {"dns": "yes"}}, {"online": {"gravatar": True}}):
        summary = dl.refresh(box.con, resolver=dns, mbox=box.mbox_path, today=TODAY, dns=True, config=config)
        assert summary["dns_asked"] == 0 and summary["dns"] is False
    assert dns.asked == [] and outbound(box.con) == []
    out = capsys.readouterr().out
    assert "DNS desligado" in out and '"online": {"dns": true}' in out
    with pytest.raises(PermissionError):
        dl.check_domains(box.con, {"example.net"}, dns, NOW, config={})
    assert dns.asked == []
    # The cache from an earlier run is still used without asking again.
    box.con.execute("INSERT INTO domain_dns VALUES ('example.org', 1, NULL, 0, 'NOERROR', ?)", (NOW,))
    box.con.commit()
    dl.refresh(box.con, resolver=dns, mbox=box.mbox_path, today=TODAY)
    assert dns.asked == [] and dl.status_of(box.con, "carla@example.org")[0] == "active"
    assert dl.status_of(box.con, "dora@example.com")[0] == "unknown"   # example.com never asked


def test_each_dns_batch_is_logged_before_it_is_sent(box, tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "DNS_BATCH", 3)
    seen = []

    def resolver(domain):  # runs in the lookup threads: reads the log through its own connection
        with sqlite3.connect(tmp_path / "contacts.db") as c:
            seen.append((domain, c.execute(
                "SELECT what, status FROM outbound_log WHERE provider = 'dns' ORDER BY id DESC").fetchone()))
        return DNS.get(domain, (1, None, 0, "NOERROR"))

    summary = dl.refresh(box.con, resolver=resolver, mbox=box.mbox_path, today=TODAY, dns=True, config=DNS_ON)
    asked = [d for d, _ in seen]
    assert summary["dns_asked"] == len(asked) == len(set(asked)) >= 7
    assert all(row is not None and row[1] == "enviando" for _, row in seen)   # logged before it left
    log = outbound(box.con)
    assert len(log) == -(-len(asked) // 3)
    sizes = []
    for provider, what, uid, status in log:
        assert provider == "dns" and uid is None
        n = int(what.removeprefix("domínios de e-mail (").removesuffix(")"))
        sizes.append(n)
        assert status.endswith(" sem") and " com resposta, " in status
        assert not any(d in what or d in status for d in asked) and "@" not in what   # never the values
    assert sum(sizes) == len(asked)
    assert sum(int(s.split()[0]) for *_, s in log) == len(asked) - 1   # flaky.example did not answer


def test_the_command_asks_dns_only_with_the_flag_and_the_switch(box, tmp_path, monkeypatch, capsys):
    calls = []

    def fake_dig(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, ";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1\n"
                                                    "x.example.\t300\tIN\tMX\t10 mx.x.example.\n", "")

    monkeypatch.setattr(dl.subprocess, "run", fake_dig)                 # nothing reaches a resolver
    monkeypatch.setattr(dl.db, "connect", lambda: sqlite3.connect(tmp_path / "contacts.db"))
    real_refresh = dl.refresh
    monkeypatch.setattr(dl, "refresh", lambda con, **kw: real_refresh(con, mbox=box.mbox_path, today=TODAY, **kw))
    config = tmp_path / "config.json"
    monkeypatch.setattr(paths, "CONFIG", config)
    parser = argparse.ArgumentParser()
    dl.register(parser.add_subparsers(dest="cmd"))

    dl.run(parser.parse_args(["emails", "--dns"]))                     # no config file
    config.write_text(json.dumps({"online": {"dns": False}}))
    dl.run(parser.parse_args(["emails", "--dns"]))
    config.write_text(json.dumps({"online": {"dns": True}}))
    dl.run(parser.parse_args(["emails"]))                              # on, but not asked for
    dl.run(parser.parse_args(["emails", "--no-dns"]))                  # the old spelling still runs
    assert calls == [] and outbound(box.con) == []
    dl.run(parser.parse_args(["emails", "--dns"]))
    assert calls and all(c[0] == "dig" for c in calls)
    assert [p for p, *_ in outbound(box.con)] == ["dns"]
    out = capsys.readouterr().out
    assert "DNS desligado" in out and "consultados agora" in out


def test_the_pipeline_passes_the_new_dns_flag(monkeypatch):
    from contacts import cli, pipeline

    seen = []
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(argv))
    parser = argparse.ArgumentParser()
    dl.register(parser.add_subparsers(dest="cmd"))
    for dns, expected in ((False, ["emails"]), (True, ["emails", "--dns"])):
        seen.clear()
        pipeline.run_all(gpu=False, skip_import=True, dns=dns)
        emails = [argv for argv in seen if argv[0] == "emails"]
        assert emails == [expected]
        assert parser.parse_args(expected).dns is dns


def test_without_the_mbox_the_stored_text_is_used(box):
    dl.refresh(box.con, resolver=FakeDNS(), mbox=None, today=TODAY, dns=True, config=DNS_ON)
    # The stored bodies of the synthetic notices are a placeholder, so only the
    # notice whose text was stored counts.
    assert box.con.execute("SELECT email FROM email_bounces").fetchall() == [("otto@example.com",)]


def test_refresh_judges_sends_by_when_the_mailbox_kept_failures(tmp_path):
    b = Box(tmp_path)
    for month in range(1, 7):  # six notices in 2009: from then on, failures were kept
        b.bounce(ts(2009, month), body=EXCHANGE_BODY.replace("otto@example.com", f"z{month}@example.com"),
                 subject="Undeliverable: oi")
    b.mail(OWNER, "vera@uni.example", ts(1997))                    # once, before failures were kept
    b.mail(OWNER, "walt@uni.example", ts(2021))                    # unanswered, but it would have bounced
    b.exchange("xavi@uni.example", 2012)                           # proof, but too old
    b.exchange("yara@uni.example", 2003)
    b.mail(OWNER, "yara@uni.example", ts(2020))                    # a later send the mailbox would have seen fail
    con = b.finish([["vera@uni.example"], ["walt@uni.example"], ["xavi@uni.example"], ["yara@uni.example"]])
    dl.refresh(con, resolver=FakeDNS(), mbox=b.mbox_path, today=TODAY, dns=True, config=DNS_ON)
    got = {e: (s, r) for e, s, r in con.execute("SELECT email, status, rule FROM email_status")}
    assert got == {"vera@uni.example": ("unknown", "unanswered"), "walt@uni.example": ("valid", "ok"),
                   "xavi@uni.example": ("unknown", "old"), "yara@uni.example": ("valid", "ok")}
    reason = con.execute("SELECT reason FROM email_status WHERE email = 'vera@uni.example'").fetchone()[0]
    assert "nenhum erro de entrega" not in reason


def test_register_adds_the_command():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    assert dl.register(sub) == ["emails"]
    assert parser.parse_args(["emails"]).dns is False                  # DNS is opt-in
    assert parser.parse_args(["emails", "--dns"]).dns is True
    assert parser.parse_args(["emails", "--no-dns"]).dns is False


def test_the_owners_word_on_an_address_beats_the_evidence_and_survives(tmp_path):
    import sqlite3
    from contacts import deliverability
    con = sqlite3.connect(tmp_path / "e.db")
    con.executescript(deliverability.SCHEMA)
    con.execute("INSERT INTO email_status VALUES ('ana@velho.example', 'unknown', 'old', 'x', NULL, NULL, NULL, 0)")
    deliverability.set_owner_verdict(con, "Ana@Velho.example", "ok")
    assert con.execute("SELECT status, rule FROM email_status").fetchone() == ("active", "owner")
    assert deliverability.owner_verdicts(con) == {"ana@velho.example": "ok"}
    deliverability.set_owner_verdict(con, "ana@velho.example", None)
    assert deliverability.owner_verdicts(con) == {}
    # Undoing immediately recomputes email_status so rule/reason leave the "você ..." owner state.
    status, rule, reason = con.execute(
        "SELECT status, rule, reason FROM email_status WHERE email = 'ana@velho.example'").fetchone()
    assert rule != "owner" and not reason.startswith("você ") and status == "unknown"
    con.close()

    # Missing email_status table does not crash set_owner_verdict (for either setting or undoing).
    empty = sqlite3.connect(tmp_path / "empty.db")
    deliverability.set_owner_verdict(empty, "nova@velho.example", "morto")
    assert deliverability.owner_verdicts(empty) == {"nova@velho.example": "morto"}
    deliverability.set_owner_verdict(empty, "nova@velho.example", None)
    assert deliverability.owner_verdicts(empty) == {}
    empty.close()


def test_a_new_version_of_the_tables_does_not_commit_the_work_of_who_asked():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("CREATE TABLE mine (x)")
    con.execute("INSERT INTO mine VALUES (1)")
    dl.ensure_schema(con)
    assert con.in_transaction
    con.rollback()
    assert con.execute("SELECT COUNT(*) FROM mine").fetchone()[0] == 0
    dl.ensure_schema(con)
    assert not con.in_transaction
    assert db.get_meta(con, "deliverability_version") == dl.VERSION
    con.close()
