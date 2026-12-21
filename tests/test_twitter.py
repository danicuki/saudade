"""Twitter/X archive import, on a synthetic archive with invented people."""

import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from contacts import db, sources_twitter as tw

OWNER = "100"
T0 = datetime(2011, 6, 1, 12, 0, tzinfo=timezone.utc)


def tweet_time(dt: datetime) -> str:
    return dt.strftime("%a %b %d %H:%M:%S +0000 %Y")


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def source(app: str) -> str:
    return f'<a href="https://example.com/{app.replace(" ", "")}" rel="nofollow">{app}</a>'


def tweet(tid, when, app, text, mentions=(), reply_to=None, urls=(), reply_status=None):
    return {"tweet": {
        "id_str": str(tid), "created_at": tweet_time(when), "source": source(app), "full_text": text,
        "in_reply_to_user_id_str": reply_to, "in_reply_to_screen_name": None,
        "in_reply_to_status_id_str": reply_status,
        "entities": {"user_mentions": [{"id_str": i, "screen_name": h, "name": n} for i, h, n in mentions],
                     "urls": [{"expanded_url": u} for u in urls]},
    }}


def dm(mid, when, sender, recipient, text, media=(), urls=()):
    return {"messageCreate": {"id": str(mid), "createdAt": iso(when), "senderId": sender,
                              "recipientId": recipient, "text": text, "mediaUrls": list(media),
                              "urls": list(urls), "reactions": []}}


ANA = ("201", "anasouza", "Ana Souza")
BETO = ("202", "betolima", "Beto Lima")
CAIO = ("203", "caio", "Caio Prado")


def archive() -> dict[str, list]:
    tweets = [
        tweet(1, datetime(2015, 3, 1, tzinfo=timezone.utc), "Twitter for iPhone", "@anasouza @betolima bora?",
              mentions=[ANA, BETO], reply_to="201"),
        tweet(2, datetime(2015, 3, 2, tzinfo=timezone.utc), "Twitter Web Client", "olha isso @caio", mentions=[CAIO]),
        tweet(3, datetime(2015, 3, 3, tzinfo=timezone.utc), "Twitter for iPhone", "RT @betolima: algo bom",
              mentions=[BETO]),
        tweet(4, datetime(2015, 3, 4, tzinfo=timezone.utc), "Twitter for iPhone", "concordo",
              urls=["https://twitter.com/anasouza/status/999"]),
        tweet(5, datetime(2015, 3, 5, tzinfo=timezone.utc), "Twitter for iPhone", "continuando o fio",
              reply_to=OWNER),
        tweet(6, datetime(2016, 3, 5, tzinfo=timezone.utc), "IFTTT", "Curti um vídeo de @canalx",
              mentions=[("700", "canalx", "Canal X")]),
        # Someone else's tweet, retweeted: only its author is someone the owner dealt with.
        tweet(7, datetime(2015, 3, 6, tzinfo=timezone.utc), "Twitter for iPhone", "RT @betolima: parabéns @zeca",
              mentions=[BETO, ("777", "zeca", "Zeca Stranger")]),
    ]
    # The bot: thirty strangers thanked in fifteen minutes, from an app of its own.
    for n in range(30):
        who = (str(1000 + n), f"user{n}", f"Stranger {n}")
        tweets.append(tweet(100 + n, T0 + timedelta(seconds=30 * n), "FollowMagic",
                            f"@user{n} Thanks for following! Check out my blog http://x.example/{n}",
                            mentions=[who], reply_to=None))
    # ... and Caio too, whom the owner also talks to himself.
    tweets.append(tweet(130, T0 + timedelta(minutes=16), "FollowMagic",
                        "@caio Thanks for following! Check out my blog http://x.example/c", mentions=[CAIO]))
    # A person repeating a birthday greeting over the years is not a bot.
    for n in range(12):
        who = (str(300 + n), f"friend{n}", f"Friend {n}")
        tweets.append(tweet(200 + n, datetime(2013, 1, 1, tzinfo=timezone.utc) + timedelta(days=40 * n),
                            "Twitter for iPhone", f"@friend{n} Feliz aniversário, muita saúde e paz!",
                            mentions=[who]))
    deleted = [tweet(9, datetime(2016, 1, 1, tzinfo=timezone.utc), "Twitter for Android", "e aí @caio",
                     mentions=[CAIO])]
    names = ["Joana", "Marcos", "Lucia", "Pedro", "Rita", "Tiago", "Vera", "Igor", "Olga", "Hugo", "Nina", "Davi"]
    ana_chat = {"dmConversation": {"conversationId": "100-201", "messages": [
        dm(1, datetime(2015, 1, 1, 10, tzinfo=timezone.utc), "201", OWNER, "Oi!"),
        dm(2, datetime(2015, 1, 1, 11, tzinfo=timezone.utc), OWNER, "201", "Tudo bem? veja https://t.co/a",
           urls=[{"url": "https://t.co/a", "expanded": "https://example.com/a"}]),
        dm(3, datetime(2015, 1, 1, 12, tzinfo=timezone.utc), "201", OWNER, "https://t.co/img",
           media=["https://example.com/img.jpg"]),
    ]}}
    bot_chats = []
    for n, name in enumerate(names):
        other = str(2000 + n)
        messages = [dm(10 + n, T0 + timedelta(days=1, minutes=4 * n), OWNER, other,
                       f"Hi {name}, thanks for the follow! Check my blog at https://t.co/x{n}")]
        if n == 0:
            messages.append(dm(50, T0 + timedelta(days=2), other, OWNER, "thanks, you too"))
        bot_chats.append({"dmConversation": {"conversationId": f"{OWNER}-{other}", "messages": messages}})
    group = {"dmConversation": {"conversationId": "g1", "messages": [
        {"joinConversation": {"initiatingUserId": "202", "participantsSnapshot": [OWNER, "201", "202"],
                              "createdAt": iso(datetime(2016, 5, 1, tzinfo=timezone.utc))}},
        {"conversationNameUpdate": {"initiatingUserId": "202", "name": "Amigos",
                                    "createdAt": iso(datetime(2016, 5, 1, 1, tzinfo=timezone.utc))}},
        dm(60, datetime(2016, 5, 1, 2, tzinfo=timezone.utc), "202", None, "Olá grupo"),
        dm(61, datetime(2016, 5, 1, 3, tzinfo=timezone.utc), OWNER, None, "oi"),
    ]}}
    return {
        "account": [{"account": {"accountId": OWNER, "username": "eu"}}],
        "tweets": tweets,
        "deleted-tweets": deleted,
        "direct-messages": [ana_chat, *bot_chats],
        "direct-messages-group": [group],
        "follower": [{"follower": {"accountId": a}} for a in ("201", "202", "500")],
        "following": [{"following": {"accountId": a}} for a in ("201", "203", "501", "1588833400000000000")],
        "block": [{"blocking": {"accountId": "600"}}],
        "mute": [{"muting": {"accountId": a}} for a in ("601", "202")],
        "like": [{"like": {"tweetId": "1", "fullText": "x"}}, {"like": {"tweetId": "2", "fullText": "y"}}],
        "contact": [{"contact": {"emails": ["ze@example.com"]}}, {"contact": {"phoneNumbers": ["+5511987654321"]}}],
    }


def write_archive(folder, files: dict[str, list]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / "twitter-2026-11-22-abc.zip", "w") as z:
        for name, rows in files.items():
            z.writestr(f"data/{name}.js", f"window.YTD.{name.replace('-', '_')}.part0 = " + json.dumps(rows))
        z.writestr("data/tweets_media/1-a.jpg", b"\xff\xd8")
        z.writestr("Your archive.html", "<html></html>")


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(tw, "SOURCES", tmp_path)
    write_archive(tmp_path / "twitter", archive())
    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    return c


def events(con, automated=None) -> list[tuple]:
    sql = ("SELECT e.kind, e.direction, i.value, e.automated FROM social_events e"
           " JOIN identities i ON i.id = e.identity_id WHERE e.source = 'twitter'")
    return sorted(con.execute(sql).fetchall())


def cards(con) -> dict[str, str]:
    """Twitter account -> 'name|nickname' of its card."""
    return dict(con.execute("SELECT i.value, c.name || '|' || c.nickname FROM cards c"
                            " JOIN card_identities ci ON ci.card_id = c.id JOIN identities i ON i.id = ci.identity_id"
                            " WHERE c.origin = 'twitter'"))


def import_archive(tmp_path, monkeypatch, files: dict, config: dict | None = None):
    """Import a custom synthetic archive into a fresh in-memory database."""
    monkeypatch.setattr(tw, "SOURCES", tmp_path)
    write_archive(tmp_path / "twitter", files)
    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    return c, tw.import_twitter(c, config=config or {})


def thread(con, ext_id: str) -> list[tuple]:
    """(from_me, text) of a thread's messages, in order; [] when the thread was left out."""
    return con.execute("SELECT m.from_me, m.text FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
                       " WHERE t.ext_id = ? ORDER BY m.ts", (ext_id,)).fetchall()


def test_helpers():
    assert tw.read_js(b"window.YTD.tweets.part0 = [{\"a\": 1}]") == [{"a": 1}]
    assert tw.client_name(source("Twitter for iPhone")) == "Twitter for iPhone"
    assert tw.client_name("web") == "web"
    assert tw.is_human_client("Twitter for iPad") and not tw.is_human_client("FollowMagic")
    assert tw.words("@ana Oi, veja https://x.com/1 às 10h!") == ["oi", "veja", "às", "h"]
    assert tw.creation_year("201") is None and tw.creation_year("1588833400000000000") == 2022


def test_templates_need_many_recipients_on_one_day():
    day = 1_300_000_000
    bot = [(f"b{n}", f"r{n}", day + 60 * n, f"Oi {name}, obrigado por seguir! Veja meu blog")
           for n, name in enumerate("Ana Beto Caio Davi Eva Fabio Gil Hana Ivo Jade Kai".split())]
    spread = [(f"s{n}", f"q{n}", day + 86400 * 30 * n, "Feliz aniversário, muita saúde e paz!") for n in range(15)]
    few = [(f"f{n}", f"p{n}", day + n, "Valeu demais pela ajuda de ontem") for n in range(5)]
    found = tw.templates(bot + spread + few)
    assert set(found) == {f"b{n}" for n in range(11)}
    assert len(set(found.values())) == 1


def test_template_variants_with_a_common_name_join_the_template():
    day = 1_300_000_000
    text = "Oi {}, obrigado por seguir! Veja meu blog e me conte o que achou"
    bot = [(f"b{n}", f"r{n}", day + 60 * n, text.format(f"Pessoa{chr(65 + n)}")) for n in range(11)]
    # "Maria" is common enough to survive as a template word, splitting off a small variant.
    variant = [(f"v{n}", f"m{n}", day + 900 + n, text.format("Maria")) for n in range(3)]
    human = [(f"h{n}", f"x{n}", day + 86400 * n, f"A Maria mandou um abraço, número {n}") for n in range(9)]
    found = tw.templates(bot + variant + human)
    assert set(found) == {m for m, *_ in bot + variant}
    assert set(found.values()) == {1}


def test_import(con):
    stats = tw.import_twitter(con, config={})
    tw.import_twitter(con, config={})  # idempotent
    assert stats["owner_found"]

    # Threads: Ana and the group. The bot's threads are left out, and so is the one where a
    # stranger only answered the bot: what comes back to the bot is no conversation either.
    assert con.execute("SELECT COUNT(*), SUM(is_group) FROM chat_threads WHERE source = 'twitter'").fetchone() == (2, 1)
    assert con.execute("SELECT title FROM chat_threads WHERE is_group = 1").fetchone() == ("Amigos",)
    ana = con.execute("SELECT t.id FROM chat_threads t WHERE ext_id = '100-201'").fetchone()[0]
    assert con.execute("SELECT from_me, kind, text, n_att FROM chat_messages WHERE thread_id = ? ORDER BY ts",
                       (ana,)).fetchall() == [
        (0, "text", "Oi!", 0), (1, "text", "Tudo bem? veja https://example.com/a", 0), (0, "media", None, 1)]
    assert con.execute("SELECT COUNT(*), SUM(from_me) FROM chat_messages").fetchone() == (5, 2)
    assert con.execute("SELECT COUNT(*), COUNT(DISTINCT identity_id), MAX(template) FROM twitter_bot_dms"
                       ).fetchone() == (12, 12, 1)
    assert stats["dm_to_bot"] == 1
    group = con.execute("SELECT id FROM chat_threads WHERE is_group = 1").fetchone()[0]
    assert sorted(r[0] for r in con.execute(
        "SELECT i.value FROM chat_members m JOIN identities i ON i.id = m.identity_id WHERE thread_id = ?",
        (group,))) == ["201", "202"]

    got = events(con)
    human = [e for e in got if not e[3]]
    assert ("reply", "out", "201", 0) in human and ("mention", "out", "202", 0) in human
    assert ("mention", "out", "201", 0) not in human  # the reply already covers Ana in that tweet
    assert ("retweet", "out", "202", 0) in human and ("retweet", "out", "201", 0) in human  # retweet, quote
    assert sum(1 for e in human if e[:3] == ("mention", "out", "203")) == 2  # one from a deleted tweet
    friends = {str(300 + n) for n in range(12)}
    assert sum(1 for e in human if e[0] == "mention" and e[2] in friends) == 12  # birthdays: human
    # The bot's thank-yous to strangers and the automation service's mention reach no card, so
    # they are not recorded; the one to Caio, a person, is, marked automated.
    assert [e for e in got if e[3]] == [("mention", "out", "203", 1)]
    assert ("follow", "mutual", "201", 0) in got
    assert ("follow", "out", "203", 0) in got and ("follower", "in", "202", 0) in got
    assert ("mute", "out", "202", 0) in got
    # A follower, a block and a mute of accounts the owner never dealt with: no card, no event.
    assert not any(e[2] in ("500", "501", "600", "601", "700", "777") or e[2].startswith("10") for e in got)
    assert stats["unrecorded_events"] == 30 + 1 + 3 + 2  # bot mentions, IFTTT, follow-only accounts, block and mute
    assert not any(e[2] == OWNER for e in got)  # self-replies and the owner never appear

    names = cards(con)
    assert names["201"] == "Ana Souza|anasouza"
    assert names["203"] == "Caio Prado|caio"
    assert "1005" not in names  # met only by the bot's tweets
    assert "2000" not in names and "2005" not in names  # only the bot DM'd them; 2000 only answered it
    assert "500" not in names  # a follower only: the owner's follow script makes that no tie
    assert "700" not in names  # only a tweet posted by an automation service
    assert OWNER not in names
    assert stats["cards"] == len(names) == 15  # Ana, Beto, Caio and the twelve friends greeted on birthdays
    assert con.execute("SELECT COUNT(*) FROM identities WHERE kind = 'twitter'").fetchone()[0] > len(names)
    assert db.get_meta(con, "imported_at:twitter") is not None

    clients = {r[0]: r[1:] for r in con.execute("SELECT client, bot, reason FROM twitter_clients")}
    assert clients["FollowMagic"] == (1, "heuristic")
    assert clients["Twitter for iPhone"] == (0, None)
    assert clients["IFTTT"] == (1, "automation")
    assert stats["uploaded_contacts"] == 2  # counted, not imported: one identity and no name each
    assert con.execute("SELECT COUNT(*) FROM identities WHERE kind != 'twitter'").fetchone()[0] == 0
    assert stats["likes"] == 2 and stats["mutual"] == 1 and stats["dm_bot"] == 12
    assert stats["following_created"][2022] == 1


def write_profiles(tmp_path, *rows) -> None:
    folder = tmp_path / "twitter" / "recentes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profiles.jsonl").write_text(
        "".join((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n" for r in rows), encoding="utf-8")


def test_public_profiles_name_the_accounts_known_only_by_number(tmp_path, monkeypatch):
    """Lia is only in a DM: a number. Her public profile names her card. An account the archive
    names keeps that name and takes the @ of today; one the owner never dealt with gets nothing."""
    files = archive()
    files["direct-messages"].append({"dmConversation": {"conversationId": f"{OWNER}-900", "messages": [
        dm(70, datetime(2016, 1, 1, tzinfo=timezone.utc), "900", OWNER, "oi, tudo bem?"),
        dm(71, datetime(2016, 1, 2, tzinfo=timezone.utc), OWNER, "900", "tudo, e você?")]}})
    write_profiles(
        tmp_path,
        {"id": "900", "handle": "lia_old", "name": "Lia"},
        {"id": "900", "handle": "liamontenegro", "name": "𝓛𝓲𝓪 Montenegro 🚀 | maker", "bio": "Faço  pão\ne código",
         "location": "Vila Exemplo", "website": "lia.example", "category": "Baker", "on": "2026-01-02"},
        {"id": "201", "handle": "ana_nova", "name": "Aninha"},
        {"id": "500", "handle": "follower", "name": "Only Follows"},
        {"id": "x", "handle": "bad"}, {"id": "902", "handle": "not a handle"}, '{"id": "90',
    )
    con, stats = import_archive(tmp_path, monkeypatch, files)
    assert cards(con)["900"] == "Lia Montenegro|liamontenegro"
    assert cards(con)["201"] == "Ana Souza|ana_nova"
    assert "500" not in cards(con)
    assert (stats["unnamed"], stats["profiled"]) == (1, 2)
    assert con.execute("SELECT x.name, x.bio, x.location, x.website, x.category, x.seen_on FROM twitter_profiles x"
                       " JOIN identities i ON i.id = x.identity_id WHERE i.value = '900'").fetchone() == (
        "𝓛𝓲𝓪 Montenegro 🚀 | maker", "Faço pão e código", "Vila Exemplo", "lia.example", "Baker", "2026-01-02")
    assert con.execute("SELECT city FROM cards WHERE nickname = 'liamontenegro'").fetchone() == ("Vila Exemplo",)
    lia = db.identity_id(con, "twitter", "900")
    assert tw.handles(con, [lia]) == {lia: "liamontenegro"} and tw.handles(con, []) == {}


@pytest.mark.parametrize("raw, name", [
    ("Ana Souza", "Ana Souza"), ("Ana Souza 🇧🇷✨", "Ana Souza"), ("Ana Souza - em férias", "Ana Souza"),
    ("ANA SOUZA, PhD", "ANA SOUZA"), ("Ana Maria-Clara", "Ana Maria-Clara"), ("José da Conceição", "José da Conceição"),
    ("🚀🚀", ""), ("", ""), (None, ""),
])
def test_display_name(raw, name):
    assert tw.display_name(raw) == name


def test_config_names_bots_and_clears_false_alarms(con):
    tw.import_twitter(con, config={"twitter_bot_sources": ["twitter web client"],
                                   "twitter_human_sources": ["FollowMagic"]})
    clients = {r[0]: r[1:] for r in con.execute("SELECT client, bot, reason FROM twitter_clients")}
    assert clients["Twitter Web Client"] == (1, "config")
    assert clients["FollowMagic"] == (0, "human")
    got = events(con)
    # Caio: the tweet from the app named as a bot, and the thank-you of the app that was
    # cleared: its templated tweets are still the bot's. The deleted tweet is human.
    assert [e for e in got if e[:3] == ("mention", "out", "203")] == [
        ("mention", "out", "203", 0), ("mention", "out", "203", 1), ("mention", "out", "203", 1)]
    assert not any(a.startswith("10") for a in cards(con))  # its thank-yous still make nobody a person


def test_unreadable_zip_keeps_previous_import(con, tmp_path):
    tw.import_twitter(con, config={})
    before = con.execute("SELECT COUNT(*) FROM social_events").fetchone()[0]
    db.set_meta(con, "imported_at:twitter", 1_000_000_000)
    (tmp_path / "twitter" / "twitter-2026-11-22-abc.zip").write_bytes(b"PK\x03\x04 still downloading")
    assert tw.import_twitter(con, config={}) is None
    assert con.execute("SELECT COUNT(*) FROM social_events").fetchone()[0] == before
    assert db.get_meta(con, "imported_at:twitter") == "1000000000"  # Sources must not show it as imported today


def test_bot_conversations_count_from_the_first_message_the_owner_typed(tmp_path, monkeypatch):
    files = archive()
    bot_text = "Hi {}, thanks for the follow! Check my blog at https://t.co/y"
    first_bot = T0 + timedelta(days=1)

    def conv(other, *messages):
        return {"dmConversation": {"conversationId": f"{OWNER}-{other}", "messages": list(messages)}}

    files["direct-messages"] += [
        # A stranger wrote first, a month before the bot thanked them: they wrote to him, it counts.
        conv("2100", dm(100, first_bot - timedelta(days=30), "2100", OWNER, "Olá, gostei do seu texto"),
             dm(101, first_bot + timedelta(minutes=50), OWNER, "2100", bot_text.format("Xavi"))),
        # The bot started it and the stranger answered; then the owner wrote himself, and from there it counts.
        conv("2200", dm(110, first_bot + timedelta(minutes=51), OWNER, "2200", bot_text.format("Yara")),
             dm(111, first_bot + timedelta(hours=2), "2200", OWNER, "Obrigada! Adoro seu blog"),
             dm(112, first_bot + timedelta(days=1), OWNER, "2200", "Que bom! Vamos marcar um café?"),
             dm(113, first_bot + timedelta(days=1, hours=1), "2200", OWNER, "Vamos sim")),
        # The bot started it; the stranger wrote back years later, and the owner never wrote: nobody he dealt with.
        conv("2300", dm(120, first_bot + timedelta(minutes=52), OWNER, "2300", bot_text.format("Wil")),
             dm(121, first_bot + timedelta(days=1000), "2300", OWNER, "oi, lembra de mim?")),
        # A conversation already going: the answer to the bot is left out, what came months later is not.
        conv("2400", dm(130, datetime(2010, 5, 1, 10, tzinfo=timezone.utc), OWNER, "2400", "Oi, tudo certo?"),
             dm(131, datetime(2010, 5, 1, 11, tzinfo=timezone.utc), "2400", OWNER, "tudo!"),
             dm(132, first_bot + timedelta(minutes=53), OWNER, "2400", bot_text.format("Vito")),
             dm(133, first_bot + timedelta(hours=1), "2400", OWNER, "valeu"),
             dm(134, first_bot + timedelta(days=180), "2400", OWNER, "e aí, vamos nos ver?")),
    ]
    con, stats = import_archive(tmp_path, monkeypatch, files)
    assert stats["dm_bot"] == 12 + 4
    assert thread(con, "100-2100") == [(0, "Olá, gostei do seu texto")]
    assert thread(con, "100-2200") == [(1, "Que bom! Vamos marcar um café?"), (0, "Vamos sim")]
    assert thread(con, "100-2300") == [] and thread(con, "100-2000") == []
    assert thread(con, "100-2400") == [(1, "Oi, tudo certo?"), (0, "tudo!"), (0, "e aí, vamos nos ver?")]
    names = cards(con)
    assert {"2100", "2200", "2400"} <= names.keys()
    assert not {"2000", "2005", "2300"} & names.keys()
    assert stats["dm_to_bot"] == 1 + 1 + 1 + 1  # 2000, 2200, 2300 and 2400 answered the bot


def test_names_inside_a_retweet_are_not_people(con):
    """'RT @betolima: parabéns @zeca': the owner dealt with Beto, not with Zeca, whose
    self-chosen display name could otherwise join a friend of the same name."""
    tw.import_twitter(con, config={})
    names = cards(con)
    assert names["202"] == "Beto Lima|betolima"
    assert "777" not in names
    zeca = con.execute("SELECT id FROM identities WHERE kind = 'twitter' AND value = '777'").fetchone()
    assert zeca is not None  # the identity stays: met, just not dealt with
    assert con.execute("SELECT COUNT(*) FROM social_events WHERE identity_id = ?", zeca).fetchone()[0] == 0
    assert ("retweet", "out", "202", 0) in events(con)


def test_greetings_the_owner_types_to_friends_are_not_the_bot(tmp_path, monkeypatch):
    def conv(other, *messages):
        return {"dmConversation": {"conversationId": f"{OWNER}-{other}", "messages": list(messages)}}

    answer = "Feliz Natal pra você também, um grande abraço"
    greeting = "Feliz Natal e um ótimo ano novo, um grande abraço"
    dms = []
    # Ten friends write first on Christmas (five in 2018, five in 2019) and the owner answers each.
    for n in range(10):
        day = datetime(2018 + n // 5, 12, 25, 10, tzinfo=timezone.utc) + timedelta(minutes=10 * n)
        dms.append(conv(str(400 + n), dm(400 + 2 * n, day, str(400 + n), OWNER, "Feliz Natal!! Muita paz"),
                        dm(401 + 2 * n, day + timedelta(minutes=20), OWNER, str(400 + n), answer)))
    # Twelve friends he talks with: he greets all of them himself on Christmas Eve, unprompted.
    for n in range(12):
        talk = datetime(2019, 11, 1, 9, tzinfo=timezone.utc) + timedelta(hours=n)
        dms.append(conv(str(500 + n), dm(500 + 3 * n, talk, str(500 + n), OWNER, "oi, tudo bem? quanto tempo"),
                        dm(501 + 3 * n, talk + timedelta(hours=1), OWNER, str(500 + n), "tudo ótimo, e você?"),
                        dm(502 + 3 * n, datetime(2019, 12, 24, 10, 5 * n, tzinfo=timezone.utc), OWNER, str(500 + n),
                           greeting)))
    # The bot, the same year: twelve strangers thanked within the hour.
    for n in range(12):
        dms.append(conv(str(2000 + n), dm(900 + n, datetime(2019, 6, 1, 12, 4 * n, tzinfo=timezone.utc), OWNER,
                                          str(2000 + n), f"Hi P{n}, thanks for the follow! Check my blog at https://t.co/z")))
    # Tweets: he answers ten friends' Christmas tweets, from his phone.
    tweets = [tweet(700 + n, datetime(2018, 12, 25, 12, n, tzinfo=timezone.utc), "Twitter for iPhone",
                    f"@amigo{n} Feliz Natal pra você também, um grande abraço!",
                    mentions=[(str(600 + n), f"amigo{n}", f"Amigo {n}")], reply_to=str(600 + n),
                    reply_status=str(9000 + n)) for n in range(10)]
    # ... and greets twelve others first, people he mentions by hand during the year.
    for n in range(12):
        who = (str(620 + n), f"colega{n}", f"Colega {n}")
        tweets.append(tweet(740 + n, datetime(2018, 12, 24, 9, 3 * n, tzinfo=timezone.utc), "Twitter for iPhone",
                            f"@colega{n} Feliz Natal e um ótimo ano novo, um grande abraço!", mentions=[who]))
        tweets.append(tweet(760 + n, datetime(2018, 3, 1 + n, tzinfo=timezone.utc), "Twitter Web App",
                            f"@colega{n} valeu pela dica de ontem", mentions=[who]))
    # The bot's thank-you tweets, the same week: strangers, all of them.
    for n in range(12):
        tweets.append(tweet(780 + n, datetime(2018, 12, 26, 9, n, tzinfo=timezone.utc), "Twitter for iPhone",
                            f"@novo{n} Thanks for following! Check out my blog", mentions=[(str(3000 + n), f"novo{n}", "")]))

    # The plain template rule alone would take all of them for the bot.
    assert len(tw.templates([(str(n), str(n), 1_545_732_000 + 600 * n, answer) for n in range(10)])) == 10
    assert len(tw.templates([(str(n), str(n), 1_577_181_900 + 300 * n, greeting) for n in range(12)])) == 12

    files = {"account": [{"account": {"accountId": OWNER}}], "tweets": tweets, "direct-messages": dms}
    con, stats = import_archive(tmp_path, monkeypatch, files)
    assert stats["dm_bot"] == 12 and stats["dm_templates"] == 1
    mine = [t for (t,) in con.execute("SELECT text FROM chat_messages WHERE from_me = 1")]
    assert mine.count(answer) == 10 and mine.count(greeting) == 12
    assert con.execute("SELECT COUNT(*) FROM twitter_bot_dms WHERE identity_id IN"
                       " (SELECT id FROM identities WHERE value BETWEEN '400' AND '599')").fetchone()[0] == 0
    got = events(con)
    assert sorted(e[2] for e in got if e[0] == "reply") == [str(600 + n) for n in range(10)]
    assert len([e for e in got if e[2].startswith("62") or e[2].startswith("63")]) == 24
    assert not any(e[3] for e in got)  # his answers and greetings are him, not automation
    names = cards(con)
    assert names["600"] == "Amigo 0|amigo0" and names["620"] == "Colega 0|colega0"
    assert not any(a.startswith("20") or a.startswith("30") for a in names)  # the bot's, even typed in his app
    assert stats["auto_tweets"] == 12


def test_interrupted_reimport_keeps_the_previous_import(tmp_path, monkeypatch):
    """A re-import is one transaction: Ctrl-C or an error halfway leaves the previous rows."""
    monkeypatch.setattr(tw, "SOURCES", tmp_path)
    write_archive(tmp_path / "twitter", archive())
    path = tmp_path / "contacts.db"
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    tw.import_twitter(con, config={})
    tables = ("cards", "card_identities", "chat_threads", "chat_members", "chat_messages", "social_events",
              "twitter_bot_dms", "twitter_clients")

    def counts() -> list[int]:
        other = sqlite3.connect(path)
        try:
            return [other.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables]
        finally:
            other.close()

    before = counts()
    assert all(before)
    add_card, calls = db.add_card, []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return add_card(*args, **kwargs)

    monkeypatch.setattr(db, "add_card", failing)
    with pytest.raises(KeyboardInterrupt):
        tw.import_twitter(con, config={})
    con.close()  # the process ends without committing
    assert counts() == before


def test_link_only_bot_dms_are_the_bot_and_do_not_vouch_for_its_later_templates(tmp_path, monkeypatch):
    """The bot welcomed forty followers with a bare link, five a day, then sent twenty of them
    a promotion. A bare link has no words to make a shape of: compared whole, it is a template
    too, and it makes nobody someone the owner deals with, so the promotion is the bot's."""
    def conv(other, *messages):
        return {"dmConversation": {"conversationId": f"{OWNER}-{other}", "messages": list(messages)}}

    link = [{"url": "https://t.co/w", "expanded": "https://example.com/blog"}]
    promo = ("Oi! Lancei meu curso novo de fotografia com desconto especial para quem me segue aqui, "
             "veja os detalhes no site")
    start = datetime(2017, 3, 1, 9, tzinfo=timezone.utc)
    dms = []
    for n in range(40):
        messages = [dm(5000 + n, start + timedelta(days=n // 5, minutes=n % 5), OWNER, str(3000 + n),
                       "https://t.co/w", urls=link)]
        if n < 20:
            messages.append(dm(6000 + n, datetime(2017, 4, 1, 9, n, tzinfo=timezone.utc), OWNER, str(3000 + n), promo))
        dms.append(conv(str(3000 + n), *messages))
    # A bare link spread over weeks (never five a day) to twelve others, then a promotion to them.
    shop = "Olá! Minha loja online abriu hoje com frete grátis para todo o país, aproveite as ofertas da semana"
    shop_link = [{"url": "https://t.co/v", "expanded": "https://example.com/loja"}]
    for n in range(12):
        dms.append(conv(str(3100 + n),
                        dm(7000 + n, datetime(2019, 1, 1, tzinfo=timezone.utc) + timedelta(days=3 * n), OWNER,
                           str(3100 + n), "https://t.co/v", urls=shop_link),
                        dm(7100 + n, datetime(2019, 3, 1, 9, n, tzinfo=timezone.utc), OWNER, str(3100 + n), shop)))
    # A friend he writes to himself: still a conversation.
    dms.append(conv("201", dm(8000, datetime(2017, 5, 1, tzinfo=timezone.utc), OWNER, "201", "Oi Ana, tudo bem?"),
                    dm(8001, datetime(2017, 5, 1, 1, tzinfo=timezone.utc), "201", OWNER, "Tudo ótimo!")))
    files = {"account": [{"account": {"accountId": OWNER}}], "direct-messages": dms}
    con, stats = import_archive(tmp_path, monkeypatch, files)
    assert stats["dm_bot"] == 40 + 20 + 12
    assert con.execute("SELECT COUNT(*) FROM twitter_bot_dms WHERE identity_id IN"
                       " (SELECT id FROM identities WHERE value BETWEEN '3000' AND '3039')").fetchone()[0] == 60
    assert not any(a.startswith("30") for a in cards(con)) and "201" in cards(con)
    assert not con.execute("SELECT 1 FROM chat_threads WHERE ext_id LIKE '100-30%'").fetchall()
    # The spread-out link is not a template (kept as his), but sent to twelve it vouches for
    # nobody: the promotion to the same twelve is still the bot's.
    assert con.execute("SELECT COUNT(*) FROM twitter_bot_dms WHERE identity_id IN"
                       " (SELECT id FROM identities WHERE value BETWEEN '3100' AND '3111')").fetchone()[0] == 12
    assert thread(con, "100-3100") == [(1, "https://example.com/loja")]
    # The rule alone: a link-only welcome sent five a day to forty is a template; a bare link
    # spread over weeks is not, and short texts are compared whole only when asked (DMs).
    welcome = [(str(n), str(n), 1_488_358_800 + 86400 * (n // 5) + 60 * (n % 5), "https://example.com/blog")
               for n in range(40)]
    assert len(tw.templates(welcome, short=True)) == 40 and tw.templates(welcome) == {}


def test_an_account_only_retweeted_is_not_a_person(tmp_path, monkeypatch):
    """Retweeting a page, a brand or a celebrity is no relationship: no card. Someone he
    also mentions himself keeps theirs, and the retweet is recorded for them."""
    famous = ("800", "famoso", "Famoso Oficial")
    tweets = [
        tweet(1, datetime(2015, 3, 1, tzinfo=timezone.utc), "Twitter for iPhone", "RT @famoso: novidade", mentions=[famous]),
        tweet(2, datetime(2015, 3, 2, tzinfo=timezone.utc), "Twitter for iPhone", "RT @betolima: algo bom", mentions=[BETO]),
        tweet(3, datetime(2015, 3, 3, tzinfo=timezone.utc), "Twitter for iPhone", "valeu @betolima", mentions=[BETO]),
        tweet(4, datetime(2015, 3, 4, tzinfo=timezone.utc), "Twitter for iPhone", "concordo",
              urls=["https://twitter.com/betolima/status/999"]),
    ]
    con, stats = import_archive(tmp_path, monkeypatch, {"account": [{"account": {"accountId": OWNER}}], "tweets": tweets})
    assert set(cards(con)) == {"202"}
    assert con.execute("SELECT COUNT(*) FROM identities WHERE kind = 'twitter' AND value = '800'").fetchone()[0] == 1
    got = events(con)
    assert not any(e[2] == "800" for e in got)
    assert ("retweet", "out", "202", 0) in got and ("mention", "out", "202", 0) in got
    assert stats["unrecorded_events"] == 1  # the retweet of the account without a card


def write_zip(path, files: dict[str, list]) -> None:
    """A zip with the given inner data files ('direct-messages-part1' and the like)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, rows in files.items():
            z.writestr(f"data/{name}.js", f"window.YTD.{name.replace('-', '_')}.part0 = " + json.dumps(rows))


def test_a_conversation_in_two_files_or_two_archives_is_imported_once(tmp_path, monkeypatch):
    def conv(cid, *messages):
        return {"dmConversation": {"conversationId": cid, "messages": list(messages)}}

    when = datetime(2015, 1, 1, 10, tzinfo=timezone.utc)
    hello = dm(1, when, "201", OWNER, "Oi!")
    answer = dm(2, when + timedelta(hours=1), OWNER, "201", "Tudo bem?")
    later = dm(3, when + timedelta(days=1), "201", OWNER, "Tudo!")
    older = dm(0, when - timedelta(days=1), OWNER, "201", "Feliz ano novo")
    group_hello = dm(10, when, "202", None, "Olá grupo")
    group_reply = dm(11, when + timedelta(minutes=5), OWNER, None, "oi")
    named = {"conversationNameUpdate": {"initiatingUserId": "202", "name": "Amigos", "createdAt": iso(when)}}
    account = [{"account": {"accountId": OWNER}}]
    like = [{"like": {"tweetId": "1", "fullText": "x"}}]
    monkeypatch.setattr(tw, "SOURCES", tmp_path)
    # One archive split in parts that overlap (a file and its -part1 copy).
    write_zip(tmp_path / "twitter" / "twitter-2026-11-22.zip", {
        "account": account, "direct-messages": [conv("100-201", hello, answer)],
        "direct-messages-part1": [conv("100-201", answer, later)],
        "direct-messages-group": [conv("g1", group_hello)], "direct-messages-group-part1": [conv("g1", group_hello, group_reply)],
        "like": like})
    # And an older archive left in the folder, with the old file names.
    write_zip(tmp_path / "twitter" / "twitter-2020-01-01.zip", {
        "account": account, "direct-message": [conv("100-201", older, hello)],
        "direct-message-group": [conv("g1", named, group_hello)], "like": like})
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    stats = tw.import_twitter(con, config={})
    assert con.execute("SELECT COUNT(*), SUM(is_group) FROM chat_threads WHERE source = 'twitter'").fetchone() == (2, 1)
    assert thread(con, "100-201") == [(1, "Feliz ano novo"), (0, "Oi!"), (1, "Tudo bem?"), (0, "Tudo!")]
    assert thread(con, "g1") == [(0, "Olá grupo"), (1, "oi")]
    assert con.execute("SELECT title FROM chat_threads WHERE is_group = 1").fetchone() == ("Amigos",)
    assert stats["likes"] == 1


def test_cli_registration():
    import argparse

    sub = argparse.ArgumentParser().add_subparsers(dest="cmd")
    assert tw.register(sub) == ["twitter"]
