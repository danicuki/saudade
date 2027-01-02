"""The answers the iPhone app reads, from a fresh demo base: invented people only.

    uv run --no-sync python tools/ios_fixtures.py            write ios/Contract/<name>.json
    uv run --no-sync python tools/ios_fixtures.py --check    compare the server with what the app reads

`ios/Contract/reads.json` is the list of fields the app reads of each answer. The app's own code
writes it (`SAVE_READS=1 swift test` in ios/SaudadeCore), so it is never edited by hand. This
script asks the web server each question the app asks, on a demo base built in a temporary folder:

- to write the files, it keeps of each answer only the fields of that list. The app shows them when
  it runs with `-demo`, and its tests read them;
- with `--check` it writes nothing and says what the app would miss: a field that is gone, or that
  changed its type. tests/test_phone_contract.py runs it.

A "?" at the end of a type means the app can do without the field: it may be null or missing, but
somewhere in the demo it must appear, or a renamed field would go unseen. The ones the demo cannot
show are named in NOT_IN_DEMO.
"""

from __future__ import annotations

import argparse
import base64
import itertools
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "ios" / "Contract"
READS = CONTRACT / "reads.json"
PEOPLE = 170          # of the showcase demo: enough for every kind of answer
SHOWN = 30            # people, and conversations, in the lists the app shows without a computer
MESSAGES = 40         # of each conversation there
TONE = ROOT / "ios" / "SaudadeCore" / "Tests" / "SaudadeCoreTests" / "Files" / "tone.ogg"

# Fields the app reads when they are there, and that no demo base has: blocks and mutes in an app,
# facts from a web page, a story in another language or with an unproven claim, a voice message
# with its length, a role guessed by rules, a local model that reads the questions and an index that
# reads the meaning of the messages.
NOT_IN_DEMO: dict[str, set[str]] = {
    # A likely pair comes without its reasons, and the other pairs without an answer to start with.
    "likely": {"items[].facts", "items[].facts[]", "items[].a.identities[].handle", "items[].b.identities[].handle"},
    "pairs": {"items[].start", "items[].a.identities[].handle", "items[].b.identities[].handle"},
    "same_name": {"items[].profiles[].identities[].handle"},
    "who_is": {"items[].hub.identities[].handle"} | {f"items[].candidates[].{field}" for field in (
        "first", "last", "identities[].handle", "work[]", "work[].org", "work[].origin", "work[].title", "work[].when")},
    "joined": {f"items[].{side}.{field}" for side in "ab" for field in ("cards[].city", "identities[].handle")} | {"items[].shared_groups[]"},
    "list": {"rows[].shut_reason", "rows[].duplicate", "rows[].duplicate.id", "rows[].duplicate.n", "rows[].duplicate.other", "rows[].roles[].reason"},
    "list_addresses": {"items[].holder", "items[].holder.me", "items[].holder.name", "items[].holder.uid"},
    "list_evidence": {"items[].group"},
    "map_job": {"error"},
    # A tie gets the name of a relation when the ties are worked out again after the owner said it.
    "person_ties": {"ties[].relation", "ties[].relation_label"},
    "tie_path": {f"{tie}.{field}" for tie in ("direct", "links[]") for field in ("relation", "relation_label")},
    "deduced": {f"{kind}[].{side}.today" for kind in ("items", "conflicts") for side in "ab"} | {
        "items[].conflict", "conflicts[].a.has_photo", "conflicts[].b.has_photo", "conflicts[].ask_kin"},
    "deductions": {f"{kind}[].{side}.today" for kind in ("items", "conflicts") for side in "ab"} | {
        "items[].conflict", "conflicts[].a.has_photo", "conflicts[].b.has_photo", "conflicts[].ask_kin"},
    "company": {"shut_reason"},      # a company kept out by a list of blocked accounts
    "relations": {"items[].a.me", "items[].b.me", "items[].conflict"},
    "sources": {"running_job.detail", "running_job.error", "running_job.result", "running_job.result.message", "running_job.result.stories", "running_job.meta.uid", "running_job.total"},
    # Nothing runs while a preference is saved, and no value of the file is wrong.
    "preferences": {"running_job.error", "running_job.result", "running_job.result.message", "running_job.result.stories", "running_job.meta.uid", "settings[].problem"},
    "save_preferences": {"settings[].problem", "running_job", "running_job.result.message", "running_job.result.stories", "running_job.meta.kind", "running_job.meta.uid"} | {
        f"running_job.{field}" for field in ("detail", "done", "error", "id", "label", "meta", "result", "status", "total")},
    "voice_status": {"engine.active_model", "job", "job.done", "job.kind", "job.status", "job.total"},      # there is no model that hears
    "current_job": {"job.detail", "job.error", "job.result", "job.result.message", "job.result.stories", "job.total"},
    "answer": {"result.needs_index", "result.planned_by"},
    "index_job": {"meta.eta_seconds"},
    "memory": {"eta_seconds", "vector_model_installed", "job.detail", "job.error", "job.meta.eta_seconds", "job.meta.passages_total"},
    "newsletter": {"skipped[]", "skipped[].name", "skipped[].reason", "skipped[].uid"},     # everybody has an email address
    "campaign_job": {"result.coverage"},       # there are no vectors to compare the piece with
    "campaign_person": {"groups", "groups[]", "groups[].app", "groups[].status", "groups[].title"},        # only in the whole campaign
    "act": {"updated[].roles[].reason", "updated[].shut_reason"},
    "people": {"rows[].shut_reason"},
    "person": {"facts[].url", "identities[].handle", "story.low_support", "story.notice", "story.unsupported[]", "web.shut_reason",
               "web.wrong_facts[].url", "web.wrong_facts[].when"},
    "preview": {"items[].seconds"},
    "reconnect": {"items[].roles[].reason"},
    "uncertain_roles": {"items[].tags[].reason", "items[].tags[].source"},
}

# What docs/IPHONE.md promises and only the phone's own listener answers.
HELLO = {"api": 1, "version": "0.2.0", "name": "Example computer", "lang": "en", "demo": True,
         "addresses": ["192.168.1.20:8768", "100.64.0.5:8768"]}
BY_HAND = {
    "hello": ("GET", "/api/phone/hello", HELLO),
    "pair": ("POST", "/api/phone/pair", {"token": "example-token", "device": {"id": "1", "name": "My iPhone"}, "server": HELLO}),
}


# ---------------------------------------------------------------- the demo server

class Site:
    """The web server over the demo base, asked as the phone asks it."""

    def __init__(self, folder: Path) -> None:
        # Before anything imports contacts.paths: nothing of the person's own is read or written.
        os.environ.update(CONTACTS_ROOT=str(folder), CONTACTS_DEMO="1", CONTACTS_NO_REAL_OLLAMA="1", CONTACTS_LANG="en",
                          CONTACTS_CONFIG=str(folder / "config.json"), CONTACTS_MEMORIA_DB=str(folder / "demo.memoria.db"))
        os.environ.pop("CONTACTS_DB", None)
        os.environ.pop("CONTACTS_REAL_ROOT", None)
        sys.path.insert(0, str(ROOT / "src"))
        from contacts import demo

        demo.generate(folder / "demo.db", n_people=PEOPLE, quiet=True, lang="en", showcase=True)
        from contacts.web import server

        self.server = server.make_server(0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _open(self, path: str, body: dict | None = None, lang: str = "en") -> bytes:
        ask = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers={
            "X-Contatos-Key": self.server.key, "X-Contatos-Lang": lang, "Origin": self.base, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(ask, timeout=120) as answer:
                return answer.read()
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{path}: {error.code} {error.read().decode(errors='replace')[:300]}") from None

    def get(self, path: str) -> dict:
        return json.loads(self._open(path))

    def post(self, path: str, body: dict, lang: str = "en") -> dict:
        return json.loads(self._open(path, body, lang))

    def work(self, job: str) -> dict:
        """The answer of a work, when it ends."""
        while (found := self.get(f"/api/jobs/{job}"))["status"] == "running":
            time.sleep(0.05)
        return found

    def file(self, path: str) -> dict:
        return {"path": path, "base64": base64.b64encode(self._open(path)).decode()}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _life(people: list[str]) -> None:
    """A few invented dated facts, as reading the messages with the local model would leave them."""
    from contacts import db, life_facts, memoria

    con, mem = db.connect(), memoria.connect()
    life_facts.ensure_schema(con)
    for uid in people:
        keys = [key for (key,) in mem.execute(
            "SELECT p.key FROM passages p JOIN passage_people pp ON pp.passage_id = p.id WHERE pp.uid = ? ORDER BY p.ts LIMIT 2", (uid,))]
        for key, kind, what, place, start, end in (
                ("k1", "work", "manager at the Sunny Bakery", "", "2012-03", "2015-06"), ("k2", "home", "", "Lisbon", "2015-07", None),
                ("k3", "trip", "", "Rome", "2016-02-03", None)):
            con.execute("INSERT INTO life_facts VALUES (?, ?, 'them', ?, ?, ?, ?, ?, '2012-03-04', '2016-02-03', ?, 0.9)",
                        (uid, key, kind, what, place, start, end, json.dumps(keys)))
    con.commit()
    mem.close()
    con.close()


def _divide_circle(whole: str, part: str) -> None:
    """One circle becomes a part of another, and the first of its people is more of another one."""
    from contacts import db

    con = db.connect()
    con.execute("UPDATE circles SET parent_key = ?, n_sub = 0 WHERE key = ?", (whole, part))
    con.execute("UPDATE circles SET n_sub = 1 WHERE key = ?", (whole,))
    con.execute("UPDATE circle_members SET core = 0 WHERE rowid = (SELECT MIN(rowid) FROM circle_members"
                " WHERE circle_id = (SELECT id FROM circles WHERE key = ?))", (part,))
    con.commit()
    con.close()


def _voices() -> list[str]:
    """Three messages of a conversation become voice messages: one with its sound and its words, one
    whose sound did not come, and one nobody transcribed yet. Returns the sounds."""
    from contacts import db, voice

    tone = TONE.read_bytes()
    sounds = [voice.store(tone, "ogg")[0], voice.store(tone + b"\0", "ogg")[0]]
    con = db.connect()
    thread, = con.execute("SELECT id FROM chat_threads WHERE source = 'whatsapp' AND NOT is_group ORDER BY id LIMIT 1").fetchone()
    rows = con.execute("SELECT id, text FROM chat_messages WHERE thread_id = ? AND NOT from_me ORDER BY ts DESC, id DESC LIMIT 7", (thread,)).fetchall()
    for (message, text), sound, seconds in ((rows[2], sounds[0], 2), (rows[4], "0" * 64, 14), (rows[6], sounds[1], 2)):
        con.execute("UPDATE chat_messages SET kind = 'voice', text = NULL WHERE id = ?", (message,))
        con.execute("INSERT INTO chat_media VALUES (?, 'voice', ?, 'ogg', 'audio/ogg', ?, ?)", (message, sound, len(tone), seconds))
        if sound != sounds[1]:
            voice.store_transcript(con, sound, text=text, language="en", seconds=seconds)
    con.commit()
    con.close()
    return sounds


# The questions the app offers, each in its two languages, and two that only the local model answers.
QUESTIONS = (("Who did I talk to the most in 2020?", "Com quem eu mais falei em 2020?"),
             ("The emails of the 10 closest people", "Os e-mails das 10 pessoas mais próximas"),
             ("Who do I owe a reply to for more than 30 days?", "A quem estou devendo resposta há mais de 30 dias?"),
             ("Who have I not talked to for over a year?", "Com quem não falo há mais de 1 ano?"))
# And on the page of a person.
ABOUT_ONE = (("When did we first talk?", "Quando a gente se falou pela primeira vez?"),
             ("What did we say about the cottage?", "O que a gente falou sobre o chalé?"),
             ("In which year did we talk the most?", "Em que ano a gente mais conversou?"))
READ = "What did Jessica Elliott say about the cottage?"


def _stand_in_model() -> None:
    """Invented replies in the place of the local model, which is never used here."""
    from contacts import memoria, research, subject_people

    def reply(_model, _messages, schema, **_more):
        wanted = schema["properties"]
        if "frases" in wanted:
            return {"frases": [{"texto": "Jessica sent the options for the family holiday more than once.", "achados": [1]},
                               {"texto": "She has checked the dates and will send the directions.", "achados": [2]}], "falta": "how much it cost"}
        if "achados" in wanted:
            return {"achados": [{"texto": "Jessica sent options of cottages", "citacoes": ["P1"]}, {"texto": "she will send the directions", "citacoes": ["P2"]}], "buscas": []}
        if "buscas" in wanted:
            return {"buscas": [{"texto": "family holiday dates"}, {"texto": "cottage directions", "ano_de": 2020, "ano_ate": 2026}]}
        if "acao" in wanted:
            return {"acao": "responder", "consulta": "", "citacoes": ["P1", "P2"],
                    "resposta": "Jessica compared the cottages for the long weekend [P1] and booked one for the family [P2]."}
        raise OSError("no model here")

    memoria.ollama_json = reply
    memoria.answers_it = research.says_it = lambda *_args, **_more: 1.0
    turn = itertools.count()
    subject_people.shows_it = lambda *_args, **_more: float(next(turn) < 3)     # the others only wrote about it


def _sentences(value):
    """The messages in an answer that the app turns into the person's language (docs/I18N.md)."""
    if isinstance(value, dict):
        if isinstance(key := value.get("k"), (str, list)) and key:
            yield (key if isinstance(key, str) else key[0]).split("|")[0]
        value = value.values()
    elif not isinstance(value, list):
        return
    for inner in value:
        yield from _sentences(inner)


# ---------------------------------------------------------------- what the app asks

def _campaign(site: Site, got, did, out: dict) -> dict[str, list]:
    """What the owner does with a campaign: from its link to who said yes to the newsletter."""
    from contacts import article

    link, other = "https://pier.example/wood", "https://pier.example/madeira"
    page = "<html lang='en'><head><title>Wood and salt</title></head><body><article><p>" + "How a pier is kept: wood, salt and patience. " * 8 + "</p></article></body></html>"
    read, article._public = article.read, lambda url: None      # an invented site, without the network
    article.read = lambda con, url: read(con, url, fetch=lambda _: (200, page.encode(), "utf-8"))
    calls = {"read_link": [did("/api/campaigns/read-link", {"url": link})], "campaign_work": [], "campaign_person": [], "campaign_group": []}
    # Somebody another campaign wrote to, and who is in a group of it.
    groups = next(call for call in out["campaign"] if call["answer"]["groups"])
    mine, key = next((one["uid"], one["groups"][0]["key"]) for one in groups["answer"]["people"]
                     if one["groups"] and one["status"] == "sugerido")
    site.post(f"{groups['path']}/people/{mine}", {"status": "enviado"})
    calls["create_campaign"] = [did("/api/campaigns", {
        "title": "Wood and salt", "kind": "substack", "url": link, "body": "How a pier is kept: wood, salt and patience.",
        "language": "en", "other_language": "pt", "other_title": "Madeira e sal", "other_url": other})]
    here = f"/api/campaigns/{calls['create_campaign'][0]['answer']['id']}"
    jobs = [calls["create_campaign"][0]["answer"]["job"]]
    site.work(jobs[0])
    people = site.get(here)["people"]
    yes, shut, *_ = (one["uid"] for one in people if one["uid"] != mine and one["channel"] == "email")
    move = lambda uid, body: calls["campaign_person"].append(did(f"{here}/people/{uid}", body))  # noqa: E731
    move(yes, {"draft": "An example message.", "subject": "An example"})
    move(yes, {"status": "enviado"})
    move(yes, {"status": "aceitou", "subscribe_email": "reader@mail.example"})
    calls["campaign_person"].append(did(f"{here}/people", {"uid": mine}))
    move(mine, {"status": "pulado", "note": "An example reason"})
    move(shut, {"draft": "An example message."})
    site.post("/api/people/batch", {"uids": [shut, mine], "action": "dnc", "value": True})
    move(shut, {"draft": "Another example."})
    out["campaign"].append({**got(groups["path"]), "check_only": True})
    calls["campaign_group"].append(did(f"{groups['path']}/groups", {"key": key, "draft": "An example."}))
    site.post("/api/people/batch", {"uids": [shut, mine], "action": "dnc", "value": False})
    # The group: sent, which settles its members' own messages, and taken back.
    for body in ({"draft": "An example for everybody."}, {"status": "enviado"}):
        calls["campaign_group"].append(did(f"{groups['path']}/groups", {"key": key, **body}))
    out["campaign"].append({**got(groups["path"]), "check_only": True})
    for body in ({"status": "sugerido"}, {"status": "pulado", "note": "An example reason"}):
        calls["campaign_group"].append(did(f"{groups['path']}/groups", {"key": key, **body}))
    out["campaign"].append({**got(groups["path"]), "check_only": True})
    for path, body in (("drafts", {"uid": mine}), ("drafts", {}), ("suggest", {})):
        calls["campaign_work"].append(did(f"{here}/{path}", body))
        out["campaign"].append({**got(here), "check_only": True})       # while it runs
        jobs.append(calls["campaign_work"][-1]["answer"]["job"])
        site.work(jobs[-1])
    out["campaign_job"] = [{**got(f"/api/jobs/{job}"), "check_only": True} for job in jobs]
    out["campaign"].append({**got(here), "check_only": True})
    out["newsletter"] = [{**got(f"{here}/substack"), "check_only": True}, {**got("/api/campaigns/substack"), "check_only": True}]
    return calls


def ask(site: Site) -> dict[str, dict]:
    """Each question of the app with its answers: name -> {"method", "calls": [{"path", "query"?, "answer"}]}."""
    def got(path: str, query: dict | None = None) -> dict:
        tail = "?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else ""
        return {"path": path, **({"query": query} if query else {}), "answer": site.get(path + tail)}

    def did(path: str, body: dict) -> dict:
        return {"path": path, "body": body, "answer": site.post(path, body)}

    people = got("/api/people", {"size": str(SHOWN)})
    rows = people["answer"]["rows"]
    _life([row["uid"] for row in rows[:3]])
    sounds = _voices()
    conversations = got("/api/messages/threads", {"size": str(SHOWN)})
    threads = [thread["id"] for thread in conversations["answer"]["threads"]]
    spoken = next(thread["id"] for thread in conversations["answer"]["threads"] if thread["source"] == "whatsapp" and thread["count"] > 1000)
    out = {
        "home": [got("/api/home")],
        "reconnect": [got("/api/home/reconnect")],
        "this_day": [got("/api/rewind/today", {"tz": "0"})],
        "uncertain_roles": [got("/api/review/roles")],
        # The plain list comes first: it is the one shown when no other matches the question.
        "people": [people, got("/api/people", {"size": "8", "view": "duplicatas"})],
        "meta": [got("/api/meta")],
        "places": [got("/api/places/filters")],
        "lists": [got("/api/lists")],
        "circles": [got("/api/circles", {"hidden": "1"})],
        "companies": [got("/api/companies", {"q": "", "sort": "volume", "dir": "desc", "size": "50", "page": "1"})],
        "ties": [got("/api/ties", {"n": "100"})],
        "relations": [got("/api/review/relations", {"limit": "30"})],
        "places_page": [got("/api/places"), {**got("/api/places", {"circle": "proximos", "role": "amigo"}), "check_only": True}],
        "world": [got("/api/places/world")],
        "campaigns": [got("/api/campaigns")],
        "life": [got("/api/rewind/life")],
        "preferences": [got("/api/preferences")],
        "own_addresses": [got("/api/preferences/me")],
        "sources": [got("/api/sources")],
        "voice_status": [got("/api/voice/status")],
        "news": [got("/api/news", {"period": period, "limit": "50"}) for period in ("visita", "7d", "30d", "90d")],
        "closeness_map": [got("/api/map")],
        "conversations": [conversations, {**got("/api/messages/threads", {"size": "8", "voice": "1"}), "check_only": True}],
        "conversation": [*(got("/api/messages/thread", {"id": thread, "limit": str(MESSAGES)}) for thread in threads),
                         got("/api/messages/thread", {"id": spoken, "limit": str(MESSAGES), "q": "Sunday"})],
        "voice": [site.file(f"/api/voice/{sound}") for sound in sounds],
        "review_counts": [got("/api/review/counts")],
        "pairs": [got("/api/review/matches", {"limit": "40"})],
        "likely": [got("/api/review/likely", {"limit": "30"})],
        "same_name": [got("/api/review/homonyms", {"limit": "30"})],
        "joined": [got("/api/review/merged", {"limit": "40"})],
    }
    lists = out["lists"][0]["answer"]["lists"]
    out["list"] = [got(f"/api/lists/{one['id']}") for one in lists]
    out["list_suggestions"] = [got(f"/api/lists/{one['id']}/suggestions") for one in lists]
    out["list_suggestions"] = [cut for call in out["list_suggestions"] for cut in (
        {**call, "answer": {**call["answer"], "total": 8, "items": call["answer"]["items"][:8]}}, {**call, "check_only": True})]
    out["list_evidence"] = [got(f"{one['path'].replace('suggestions', 'evidence')}", {"uid": item["uid"]})
                            for one in out["list_suggestions"][::2] for item in one["answer"]["items"]]
    for call in out["list_evidence"]:
        call["answer"]["items"] = call["answer"]["items"][:4]
    out["list_addresses"] = [got(f"/api/lists/{one['id']}/unmatched", {"limit": "40"}) for one in lists]
    out["circle"] = [got(f"/api/circles/{one['key']}") for one in out["circles"][0]["answer"]["circles"]]
    out["ties"] += [got("/api/ties", {"n": "100", "circle": one["key"]}) for one in out["circles"][0]["answer"]["circles"][:3]]
    tied = [node["uid"] for node in out["ties"][0]["answer"]["nodes"][:20]]
    out["person_ties"] = [got(f"/api/ties/person/{one}") for one in tied]
    out["campaign"] = [got(f"/api/campaigns/{one['id']}") for one in out["campaigns"][0]["answer"]["items"]]
    out["tie_path"] = [got("/api/ties/path", {"a": tied[0], "b": other}) for other in tied[1:]]
    for call in out["relations"]:
        call["answer"]["items"] = call["answer"]["items"][:10]
        call["answer"]["total"] = 10
    firms = out["companies"][0]["answer"]["rows"]
    out["company"] = [got(f"/api/companies/{firm['uid']}") for firm in firms]
    joins = out["joined"][0]
    out["joined"] = [{**joins, "answer": {**joins["answer"], "items": joins["answer"]["items"][:12]}}, {**joins, "check_only": True}]
    pairs, namesakes = out["pairs"][0]["answer"]["items"], out["same_name"][0]["answer"]["items"][0]["profiles"]
    # Nobody in the demo is known by one name only: for a moment, one of three namesakes is.
    site.post(f"/api/person/{namesakes[0]['uid']}/name", {"name": namesakes[0]["name"].split()[0]})
    out["who_is"] = [got("/api/review/stars", {"limit": "30"})]
    site.post(f"/api/person/{namesakes[0]['uid']}/name", {"name": None})
    out["pairs"][0]["answer"]["stars"]["groups"] = len(out["who_is"][0]["answer"]["items"])
    # Every person a shown line opens has a page here.
    years = out["this_day"][0]["answer"]["years"]
    out["this_day"][0]["answer"]["years"] = years = years[-8:]
    roles = out["uncertain_roles"][0]["answer"]
    roles["items"] = roles["items"][:10]
    seen = [*rows, *out["people"][1]["answer"]["rows"], *out["reconnect"][0]["answer"]["items"], *roles["items"],
            *out["this_day"][0]["answer"]["traditions"], *(one for year in years for one in year["people"]),
            *(thread["person"] for thread in conversations["answer"]["threads"] if thread["person"]),
            *(pair[side] for pair in pairs[:6] for side in "ab"), *namesakes,
            *(row for call in out["list"] for row in call["answer"]["rows"]), *(item for call in out["list_suggestions"][::2] for item in call["answer"]["items"]),
            *(row for row in rows if row["uid"] in tied), *(item[side] for item in out["relations"][0]["answer"]["items"] for side in "ab"),
            *(one for call in out["circle"] for one in call["answer"]["members"][:5]),
            *(one for call in out["list_addresses"] for item in call["answer"]["items"] for one in item["candidates"])]
    photos = {person["uid"]: bool(person.get("has_photo")) for person in seen}
    out["person"] = [got(f"/api/person/{uid}") for uid in photos]
    for call in out["person"]:      # the ties a page shows first
        call["answer"]["mutual"] = call["answer"]["mutual"][:6]
    out["preview"] = [got(f"/api/person/{uid}/preview", {"n": "20"}) for uid in photos]
    out["life_proof"] = [got(f"/api/person/{row['uid']}/life-fact", {"key": key}) for row in rows[:3] for key in ("k1", "k2", "k3")]
    out["photo"] = [site.file(f"/api/people/{uid}/photo") for uid, has in photos.items() if has]
    catalog = got("/api/i18n", {"lang": "en"})
    out["catalog"] = [catalog]

    uid = rows[0]["uid"]
    close = {"question": ABOUT_ONE[1][0], "uid": uid}

    # Ask: each question starts a work, and its answer comes from the work.
    _stand_in_model()
    asked = []
    for body, lang in [*(({"question": words}, lang) for pair in QUESTIONS for words, lang in zip(pair, ("en", "pt"), strict=True)),
                       *(({"question": words, "uid": uid}, lang) for pair in ABOUT_ONE for words, lang in zip(pair, ("en", "pt"), strict=True)),
                       (close | {"deep": True}, "en"), ({"question": READ}, "en"), ({"question": READ, "deep": True}, "en"), ({"question": "Who knows about cake?"}, "en"),
                       ({"question": "When did I first talk to Jessica?"}, "en")]:
        body = {"uid": None, "groups": True, "deep": False, **body}
        asked.append({"path": "/api/memory/ask", "body": body, "answer": site.post("/api/memory/ask", body, lang)})
        site.work(asked[-1]["answer"]["job"])
    out["answer"] = [got(f"/api/jobs/{call['answer']['job']}") for call in asked]
    last = asked[-1]["answer"]["job"]
    judged = [did("/api/memory/verdict", {"job": last, "verdict": verdict, **more})
              for verdict, more in (("ok", {}), ("errado", {"expected": "An example answer."}), (None, {}))]
    for call, verdict in zip(asked, ("errado", "ok"), strict=False):
        site.post("/api/memory/verdict", {"job": call["answer"]["job"], "verdict": verdict, "expected": "An example answer."})
    out["marked_questions"] = [got("/api/memory/verdicts")]
    for body in ({"question": QUESTIONS[0][0]}, {"question": "Who is the most important person in my life today?"},
                 {"question": "When did we first talk?", "uid": uid}):      # answers with a mark, a first person, somebody fixed
        job = site.post("/api/memory/ask", body)["job"]
        site.work(job)
        out["answer"].append({**got(f"/api/jobs/{job}"), "check_only": True})
    site.post("/api/memory/verdict", {"job": job, "verdict": "ok"})
    out["marked_questions"].append({**got("/api/memory/verdicts"), "check_only": True})
    out["memory"] = [got("/api/memory/status")]
    index = [did("/api/memory/index", {"vectors": False})]
    out["memory"].append({**got("/api/memory/status"), "check_only": True})     # while it is built
    site.work(index[0]["answer"]["job"])
    index.append(did("/api/memory/index", {"vectors": True}))
    site.work(index[1]["answer"]["job"])        # there is no model: it ends with the reason
    out["index_job"] = [{**got(f"/api/jobs/{call['answer']['job']}"), "check_only": True} for call in index]
    out["answer"].append(out["index_job"][-1])

    # The actions, last: they change the demo base.
    topic = next(t for call in out["person"] for t in [*call["answer"]["topics"], *call["answer"]["facts"]] if t.get("ref"))
    person = f"/api/person/{uid}"
    act = [did("/api/people/batch", {"uids": [uid], "action": "dnc", "value": True}),
           did("/api/people/batch", {"uids": [uid], "action": "role", "value": "amigo"}),
           did("/api/people/batch", {"uids": [uid], "action": "role", "value": ""}),
           did("/api/people/batch", {"uids": [uid], "action": "role", "value": "__reset__"}),
           did("/api/people/batch", {"uids": [uid], "action": "kind", "value": "outro"}),
           did("/api/people/batch", {"uids": [uid], "action": "kind", "value": "organizacao"}),
           did("/api/people/batch", {"uids": [uid], "action": "kind", "value": "pessoa"}),
           did("/api/people/batch", {"uids": [uid], "action": "list", "value": out["lists"][0]["answer"]["lists"][0]["id"]})]
    # Who is who: an address by hand, one person who is another, and an address that is somebody else's.
    site.post(f"{person}/add-email", {"email": "another@mail.example"})
    for verdict in ("ok", "morto", None):
        site.post(f"{person}/email", {"email": "another@mail.example", "verdict": verdict})
    out["person"].append({**got(person), "check_only": True})
    site.post(f"{person}/remove-email", {"email": "another@mail.example"})
    other = next(row["uid"] for row in rows if row["uid"] != uid)
    first = out["person"][0]["answer"]["identities"][0]
    made_one = [did(f"{person}/join", {"other": other})]
    out["person"].append({**got(person), "check_only": True})
    site.post("/api/review/undo", {"pairs": made_one[0]["answer"]["undo"]})
    made_two = [did(f"{person}/split", {"identities": [{"kind": first["kind"], "value": first["value"]}]})]
    out["person"].append({**got(person), "check_only": True})
    site.post("/api/review/undo", {"pairs": made_two[0]["answer"]["undo"]})
    # A company that is a person after all, and one not to contact.
    for action, value in (("kind", "pessoa"), ("dnc", True)):
        firm = firms[0]["uid"]
        act.append(did("/api/people/batch", {"uids": [firm], "action": action, "value": value}))
        out["company"].append({**got(f"/api/companies/{firm}"), "check_only": True})
        site.post("/api/people/batch-undo", {"undo": act[-1]["answer"]["undo"]})
    # What the owner says of a family, and what follows from it.
    kin = [row["uid"] for row in site.get("/api/people?size=40&role=familia")["rows"]][:4]
    related = [did("/api/relations", {"a": kin[0], "b": kin[1], "relation": "pai"}), did("/api/relations", {"a": kin[0], "b": kin[2], "relation": "irmao"}),
               did(f"/api/person/{kin[3]}/parentesco", {"kind": "pai"}), did(f"/api/person/{kin[0]}/parentesco", {"kind": "irmao"})]
    deduced = [did("/api/relations/deduce", {})]
    deductions = [got("/api/relations/deductions", {"limit": "40"})]
    related.append(did("/api/relations", {"a": kin[2], "b": kin[1], "relation": "primo"}))      # a father is no cousin
    deduced.append({**did("/api/relations/deduce", {}), "check_only": True})
    deductions.append({**got("/api/relations/deductions", {"limit": "40"}), "check_only": True})
    related += [did("/api/relations", {"a": a, "b": b, "relation": None}) for a, b in ((kin[0], kin[1]), (kin[0], kin[2]), (kin[2], kin[1]))]
    related += [did(f"/api/person/{one}/parentesco", {"kind": None}) for one in (kin[3], kin[0])]
    seen_news = [did("/api/news/seen", {"at": out["news"][0]["answer"]["now"]}), did("/api/news/seen", {"restore": None})]
    last = out["life"][0]["answer"]["span"]["last"]
    out["life_year"] = [got("/api/rewind/year", {"year": str(year)}) for year in range(last - 9, last + 1)]
    circle, member = out["circle"][0]["path"], out["circle"][0]["answer"]["members"][0]["uid"]
    circled = [did(circle, {"name": "Another name"}), did(circle, {"name": None}), did(circle, {"hidden": True}), did(circle, {"hidden": False})]
    circle_member = [did(f"{circle}/member", {"uid": member, "member": False})]
    out["circle"].append({**got(circle), "check_only": True})
    circle_member += [did(f"{circle}/member", {"uid": member, "member": said}) for said in (True, None)]
    made = did("/api/lists", {"name": "Example list", "words": "example, sample"})
    mine = next(call["path"] for call in out["list"] if call["answer"]["n_unmatched"])
    loose = next(item for call in out["list_addresses"] for item in call["answer"]["items"] if item["candidates"])
    linked = did(f"{mine}/link", {"address": loose["address"], "uid": loose["candidates"][0]["uid"]})
    removed = did(f"/api/person/{linked['answer']['uid']}/remove-email", {"email": linked["answer"]["email"]})
    aside = [did(f"{mine}/aside", {"address": loose["address"], "aside": True})]
    out["list_addresses"].append(got(f"{mine}/unmatched", {"aside": "1", "limit": "100"}))
    aside.append(did(f"{mine}/aside", {"address": loose["address"], "aside": False}))
    from contacts import demo_mode

    demo_mode.active = lambda: False        # the demo refuses addresses, and these are invented too
    imported = [did(f"{mine}/addresses", {"text": "zoe@mail.example, max@mail.example", "mode": mode}) for mode in ("add", "replace")]
    campaign = _campaign(site, got, did, out)
    pair, star, joined = pairs[0], out["who_is"][0]["answer"]["items"][0], out["joined"][0]["answer"]["items"][0]
    idents = [pair["a"]["identity_id"], pair["b"]["identity_id"]]
    decided = [did(f"/api/review/matches/{pair['id']}", {"same": True, "idents": idents}),
               did("/api/review/matches/batch", {"decisions": [{"id": pair["id"], "same": False, "idents": idents}]}),
               did("/api/review/stars", {"pairs": [[c["hub_identity_id"], c["identity_id"]] for c in star["candidates"]],
                                         "chosen": [star["candidates"][0]["identity_id"]]}),
               did("/api/review/homonyms", {"piles": [[p["identity_id"]] for p in namesakes]}),
               did(f"/api/review/merged/{joined['ident_a']}-{joined['ident_b']}", {"same": True})]
    for call in reversed(decided):
        site.post("/api/review/undo", {"pairs": call["answer"]["undo"]})
    writes = {
        "decide": decided,
        "ask": asked,
        "seen": seen_news,
        "join": made_one,
        "separate": made_two,
        **campaign,
        "judge_answer": judged,
        "index": index,
        "act": act,
        "undo": [did("/api/people/batch-undo", {"undo": call["answer"]["undo"]}) for call in reversed(act)],
        "rename": [did(f"{person}/name", {"name": "Another Name"}), did(f"{person}/name", {"name": None})],
        "set_roles": [did(f"{person}/roles", {"roles": {"amigo": "atual", "colega": "passado"}}), did(f"{person}/roles", {"reset": True})],
        "set_note": [did(f"{person}/note", {"note": "An example note."})],
        "set_place": [did(f"{person}/place", {"place": "Lisbon, Portugal"}), did(f"{person}/place", {"clear": True}),
                      did(f"{person}/place", {"place": None})],
        "set_gender": [did(f"{person}/gender", {"gender": "none"}), did(f"{person}/gender", {"gender": None})],
        "judge": [did(f"{person}/feedback", {"area": "topic", "ref": topic["ref"], "verdict": verdict}) for verdict in ("ok", "errado", None)],
        "judge_life": [did(f"{person}/life-fact", {"key": "k1", "verdict": verdict}) for verdict in ("right", "wrong", None)],
        "confirm_joins": [did(f"{person}/confirm-joins", {})],
        "set_relation": related,
        "deduced": deduced,
        "deductions": deductions,
        "set_circle": circled,
        "circle_member": circle_member,
        "create_list": [made],
        "list_member": [did(f"/api/lists/{made['answer']['id']}/member", {"uid": uid, "member": member}) for member in (True, False, None)],
        "list_change": [did(f"/api/lists/{made['answer']['id']}", {"name": "Another list", "words": "example"})],
        "list_link": [linked],
        "remove_email": [removed],
        "list_aside": aside,
        "list_import": imported,
        "list_delete": [did(f"/api/lists/{made['answer']['id']}/delete", {})],
    }
    # A page with the owner's word on everything, to check only: the files show the pages before it.
    # Another person's, because a new note above took the first one's story away.
    before = next(call for call in out["person"][1:] if call["answer"]["story"] and call["answer"]["topics"])
    page = before["path"]
    for area, items in (("fact", before["answer"]["facts"]), ("topic", before["answer"]["topics"]), ("story", [before["answer"]["story"]])):
        for item in items:
            site.post(f"{page}/feedback", {"area": area, "ref": item["ref"], "verdict": "ok"})
    site.post(f"{page}/name", {"name": "Another Name"})
    site.post(f"{page}/gender", {"gender": "none"})
    out["person"].append({**got(page), "check_only": True})
    keys = [call["answer"]["key"] for call in out["circle"][:2]]
    site.post(f"{circle}/member", {"uid": member, "member": True})
    _divide_circle(*keys)
    out["circle"] += [{**got(f"/api/circles/{key}"), "check_only": True} for key in keys]
    out["circles"].append({**got("/api/circles", {"hidden": "1"}), "check_only": True})
    # The last of all: the people are put together again. No model answers here, so the names stay.
    writes["rewrite_circles"] = [did("/api/circles/rewrite", {})]
    site.work(writes["rewrite_circles"][0]["answer"]["job"])
    writes["apply"] = [did("/api/people/rebuild", {"uids": []})]
    out["current_job"] = [{**got("/api/jobs/current"), "check_only": True}]
    out["sources"].append({**got("/api/sources"), "check_only": True})
    site.work(writes["apply"][0]["answer"]["job"])
    out["map_job"] = [{**got(f"/api/jobs/{writes['apply'][0]['answer']['job']}"), "check_only": True}]
    out["current_job"].append(got("/api/jobs/current"))
    writes["write_story"] = [did(f"{person}/story", {})]        # no model answers: the story stays
    out["current_job"].append({**got("/api/jobs/current"), "check_only": True})
    site.work(writes["write_story"][0]["answer"]["job"])
    out["map_job"].append({**got(f"/api/jobs/{writes['write_story'][0]['answer']['job']}"), "check_only": True})
    # What the owner wrote about the screens, and how often the answers were right.
    for screen, kind, about, words in (("places", "ideia", None, "An example: show the places of one year only."),
                                       ("person", "dado errado", uid, "An example: this job ended years ago."),
                                       ("messages", "erro", None, "An example: this voice message does not play.")):
        written = site.post("/api/feedback/comment", {"screen": screen, "uid": about, "kind": kind, "text": words})["id"]
    site.post(f"/api/feedback/comment/{written}", {"status": "resolvido"})
    for right, item in enumerate(t for call in out["person"] if not call.get("check_only") for t in call["answer"]["topics"][:2] if t.get("ref")):
        site.post(f"{person}/feedback", {"area": "topic", "ref": item["ref"], "verdict": "ok" if right % 4 else "errado"})
    fact = next((one, item["ref"]) for one, call in ((c["answer"]["uid"], c) for c in out["person"]) for item in call["answer"]["facts"]
                if item.get("ref") and item["source"] != "owner")
    site.post(f"/api/person/{fact[0]}/feedback", {"area": "fact", "ref": fact[1], "verdict": "errado"})
    out["person"].append({**got(f"/api/person/{fact[0]}"), "check_only": True})
    out["comments"], out["quality"] = [got("/api/feedback/comments")], [got("/api/feedback/stats")]
    writes["erase_comment"] = [did(f"/api/feedback/comment/{written}", {"delete": True})]
    writes["this_is_me"] = [did(f"/api/person/{member}/this-is-me", {})]
    site.work(site.post("/api/people/rebuild", {"uids": [member], "identify": True})["job"])
    # A preference that touches the results, and the owner's addresses. There is no need to keep the answers.
    before = next(s["value"] for s in out["preferences"][0]["answer"]["settings"] if s["key"] == "circle_min_members")
    writes["save_preferences"] = [{**did("/api/preferences", {"values": {"circle_min_members": value}}), "check_only": True} for value in (before + 1, before)]
    steps = [step["step"] for step in writes["save_preferences"][0]["answer"]["apply_steps"]]
    writes["apply_preferences"] = [did("/api/preferences/apply", {"steps": steps})]
    out["preferences"].append({**got("/api/preferences"), "check_only": True})
    site.work(writes["apply_preferences"][0]["answer"]["job"])
    writes["say_own_address"] = [did("/api/preferences/me", {"action": "add", "emails": "another@morgan.example"}),
                                 did("/api/preferences/me", {"action": "not_mine", "email": "another@morgan.example"})]
    # One step of the computer's Sources screen, and then all the quick ones together.
    writes["update"] = []
    for step in ("lacos", "tudo_rapido"):
        writes["update"].append(did("/api/sources/run", {"step": step, "confirm": True}))
        site.work(writes["update"][-1]["answer"]["job"])

    # Of the catalog, the sentences these answers use.
    used = set(_sentences([call["answer"] for calls in out.values() for call in calls if "answer" in call]))
    catalog["answer"]["catalog"] = {k: v for k, v in catalog["answer"]["catalog"].items() if k.split("|")[0] in used}

    found = {name: {"method": "GET", "calls": calls} for name, calls in out.items()}
    found |= {name: {"method": "POST", "calls": calls} for name, calls in writes.items()}
    return found


# ---------------------------------------------------------------- the fields the app reads

KINDS = {"string": str, "bool": bool, "object": dict, "dictionary": dict, "list": list}


def _fits(value, kind: str) -> bool:
    if kind == "any":
        return True
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "text":      # ready to show, or a message to translate (docs/I18N.md)
        return isinstance(value, str) or (isinstance(value, dict) and "k" in value)
    return isinstance(value, KINDS[kind])


def _values(answer, path: str) -> list[tuple[bool, object]]:
    """Every place of an answer where a path ("rows[].name", "timeline[]{}") points: (there, value)."""
    here = [(True, answer)]
    for step in re.findall(r"\[\]|\{\}|[^.\[\]{}]+", path):
        inside = []
        for there, value in here:
            if not there or value is None:
                continue
            if step == "[]":
                inside += [(True, item) for item in value] if isinstance(value, list) else []
            elif step == "{}":
                inside += [(True, item) for item in value.values()] if isinstance(value, dict) else []
            elif isinstance(value, dict):
                inside.append((step in value, value.get(step)))
        here = inside
    return here


def problems(name: str, answers: list, reads: dict[str, str]) -> list[str]:
    """What the app would miss in these answers to one question."""
    out = []
    for path, kind in reads.items():
        needed, kind = not kind.endswith("?"), kind.rstrip("?")
        found = [spot for answer in answers for spot in _values(answer, path)]
        known_gap = path in NOT_IN_DEMO.get(name, set())
        if needed and any(not there for there, _ in found):
            out.append(f"{name}: {path} is missing")
        elif needed and any(value is None for _, value in found):
            out.append(f"{name}: {path} is null, and the app does not expect it")
        elif any(value is not None and not _fits(value, kind) for _, value in found):
            wrong = next(value for _, value in found if value is not None and not _fits(value, kind))
            out.append(f"{name}: {path} should be {kind}, and is {type(wrong).__name__}")
        elif not any(value is not None for _, value in found) and not known_gap:
            out.append(f"{name}: {path} never appears (renamed? if the demo cannot have it, say so in NOT_IN_DEMO)")
    return out


def keep(answer, reads: dict[str, str]):
    """Only the fields of `reads`, so a file holds nothing the app does not use."""
    tree: dict = {}
    for path, kind in reads.items():
        at = tree
        for step in re.findall(r"\[\]|\{\}|[^.\[\]{}]+", path):
            at = at.setdefault(step, {})
        if kind.rstrip("?") in ("any", "text"):
            at["*"] = {}

    def cut(value, tree: dict):
        if "*" in tree or not tree:
            return value
        if isinstance(value, list):
            return [cut(item, tree.get("[]", {})) for item in value]
        if isinstance(value, dict):
            if "{}" in tree:
                return {k: cut(v, tree["{}"]) for k, v in value.items()}
            return {k: cut(v, tree[k]) for k, v in value.items() if k in tree}
        return value
    return cut(answer, tree)


def write(found: dict[str, dict], reads: dict[str, dict[str, str]]) -> None:
    for name, (method, path, answer) in BY_HAND.items():
        found[name] = {"method": method, "promised_in": "docs/IPHONE.md", "calls": [{"path": path, "answer": answer}]}
    for old in CONTRACT.glob("*.json"):
        if old != READS and old.stem not in found:
            old.unlink()
    for name, entry in sorted(found.items()):
        entry["calls"] = [call for call in entry["calls"] if not call.get("check_only")]
        for call in entry["calls"]:
            if name in reads and "answer" in call:
                call["answer"] = keep(call["answer"], reads[name])
        calls = ",\n  ".join(json.dumps(call, ensure_ascii=False, separators=(",", ":")) for call in entry["calls"])
        head = {k: v for k, v in entry.items() if k != "calls"}
        text = json.dumps(head, ensure_ascii=False)[:-1] + f', "calls": [\n  {calls}\n]}}\n'
        (CONTRACT / f"{name}.json").write_text(text, encoding="utf-8")
        print(f"{name}: {len(entry['calls'])} answers, {len(text) // 1024} KB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only compare the server with what the app reads")
    args = parser.parse_args()
    reads = json.loads(READS.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="saudade-ios-", ignore_cleanup_errors=True) as folder:
        site = Site(Path(folder))
        try:
            found = ask(site)
        finally:
            site.close()
    wrong = [line for name, fields in reads.items() if name in found
             for line in problems(name, [call["answer"] for call in found[name]["calls"]], fields)]
    wrong += [f"{name}: the app reads it and nothing asks for it here" for name in reads if name not in found and name not in BY_HAND]
    if not args.check:
        write(found, reads)
    for line in wrong:
        print(line)
    raise SystemExit(1 if wrong else 0)


if __name__ == "__main__":
    main()
