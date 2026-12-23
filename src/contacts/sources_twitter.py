"""Import the Twitter/X archive (sources/twitter/*.zip) into the common format.

The archive is a zip of `data/<name>.js` files, each a JavaScript assignment
(`window.YTD.<name>.part0 = [...]`) around plain JSON; it is read in place.

- Every account met (in a DM, replied to, mentioned, retweeted or quoted, a follower,
  followed, blocked, muted) becomes an identity ("twitter", numeric account id).
- Only an account the owner dealt with himself gets a card, and so can become a person:
  someone in a DM conversation that holds a message he typed or one they wrote that
  was not an answer to an automated DM, or someone he replied to, mentioned or quoted in a
  tweet not posted by automation. The rest (reached only by automation, met only through
  follows, blocks and mutes, only retweeted: a page, a brand, a celebrity; named only
  inside someone else's retweet) keep their identity and nothing else. The @handle
  goes to the card's nickname. The display name is self-chosen and is kept as the
  card's name only when the owner himself named the account in a tweet (or retweeted
  it), so strangers cannot join people by name.
- The archive names nobody the owner only wrote to in DMs: those accounts are a bare
  number. What their public profiles say can be put beside it, one JSON object per line in
  sources/twitter/recentes/profiles.jsonl (`id`, `handle`, `name`, `bio`, `location`,
  `website`, `category`, `on`). It fills the card of an account the owner dealt with (the
  name only when the archive has none), and twitter_profiles; it never makes a card. Whoever
  collects that file is a tool of the owner's own: this project does not visit X.
- Direct messages, one-to-one and in groups, become chat threads and messages. A
  conversation read twice (two archives in the folder, a file and its -partN copy) is
  imported once.
- The owner's replies, mentions, retweets and quotes, follows both ways, blocks and
  mutes become social_events, for accounts with a card only: a card is the only way an
  identity reaches a person, so an event about anyone else could never be shown.
  Likes are only counted: the archive does not say whose tweet was liked. So is the
  address book uploaded to Twitter (contact.js): each entry holds a single email or
  phone and no name, so it links nothing.

Some people ran a "growth" bot or an automation service on their own account (to gain
followers, to thank new ones, to repost a feed). That is not the owner talking to people,
so it is found and kept apart (setting `twitter_bot_detection`, on by default; off, only
the apps named in "twitter_bot_sources" count as bots and no DM is set aside):
- Tweets carry the client app that posted them. An app that is not a known human
  client and that sends templated text, or bursts of mentions to many accounts within
  minutes, is a bot: every tweet it posted is marked automated, as is everything posted
  by automation services (IFTTT and the like). The owner can name bot apps, or clear a
  false alarm, in the settings ("twitter_bot_sources", "twitter_human_sources").
- A template is text that, once the words rare across recipients are dropped (names,
  details), went out identical to many accounts, several of them on a single day (a DM
  too short for that, as a bare link, is compared whole). The
  owner's templated tweets and DMs are automated whatever app sent them, except what is
  plainly him: a reply typed in a person's app to someone's tweet, a DM answering what
  the other side wrote just before (the bot only ever wrote first), and a template that
  went mostly to people he also deals with by hand (a holiday greeting to friends).
- Automated DMs are left out of chat_messages, because every consumer of that table
  counts the owner's messages toward the relationship whatever their `kind`. They are
  kept in twitter_bot_dms, without text. So is what came back to them: a conversation
  the bot started counts from the first message the owner typed himself, and in one
  already going, an answer that soon after a bot DM answers the bot.
- Follows cannot be dated (following.js has no dates), so they are only counted, with
  the creation year of each account as a lower bound for when the follow happened.
Console output is aggregate numbers only (client app names are not personal).
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone

from . import db, i18n
from .paths import SOURCES

FILES = {  # archive file -> what it holds
    "account": "account", "tweets": "tweets", "tweet": "tweets", "deleted-tweets": "deleted",
    "direct-messages": "dms", "direct-message": "dms", "direct-messages-group": "group_dms",
    "direct-message-group": "group_dms", "follower": "followers",
    "following": "following", "block": "blocks", "mute": "mutes", "like": "likes", "contact": "contacts",
}
_MEMBER = re.compile(r"(?:^|/)data/([a-z-]+?)(?:-part\d+)?\.js$")

# Clients people type into. Anything else that mentions people in bulk is suspect.
HUMAN_CLIENTS = {c.lower() for c in (
    "web", "txt", "Mobile Web", "Mobile Web (M2)", "Mobile Web (M5)", "Twitter Web Client",
    "Twitter Web App", "Twitter for Websites", "Twitter Media Studio", "TweetDeck", "TweetDeck Web App",
    "Tweetie", "Tweetie for Mac", "Twitterrific", "Twitterrific for Mac", "Twitterrific for iOS",
    "Echofon", "Tweetbot for Mac", "Twitterfon", "Seesmic", "Seesmic Desktop", "TwitPic", "Gravity",
)}
HUMAN_PREFIXES = ("twitter for ", "tweetbot", "x for ")
# Services that post on their own once set up (applets, feeds): never the owner typing.
AUTOMATION_CLIENTS = {"ifttt", "twitterfeed", "dlvr.it", "zapier"}

TEMPLATE_MIN_WORDS = 4
TEMPLATE_KEEP = 0.7            # share of a message's words that must be template words
TEMPLATE_MIN_TARGETS = 10      # different recipients of the same template
TEMPLATE_DAY_TARGETS = 5       # ... of which this many within one day
BURST_SECONDS = 600
BURST_TARGETS = 8              # different accounts addressed within BURST_SECONDS
CLIENT_MIN_INTERACTIONS = 20   # too few tweets to judge an app below this
CLIENT_BOT_SHARE = 0.3         # templated or bursty share that makes an app a bot
REPLY_WINDOW = 2 * 86400       # an owner DM this soon after the other side wrote answers them: never the bot
ANSWER_WINDOW = 7 * 86400      # what comes back this soon after a bot DM (before the owner writes) answers the bot
TEMPLATE_FRIENDS_SHARE = 0.5   # a DM template sent mostly to people the owner deals with himself is his
SNOWFLAKE_EPOCH_MS = 1288834974657

SCHEMA = """
DROP TABLE IF EXISTS twitter_bot_dms;
CREATE TABLE twitter_bot_dms (       -- the owner's DMs judged automated, left out of chat_messages
    identity_id INTEGER,             -- recipient; NULL in a group conversation
    ts INTEGER,
    conversation TEXT,               -- conversationId in the archive
    template INTEGER                 -- template number, within one import
);
CREATE INDEX idx_twitter_bot_dms_identity ON twitter_bot_dms(identity_id);
DROP TABLE IF EXISTS twitter_clients;
CREATE TABLE twitter_clients (       -- one row per app that posted the owner's tweets
    client TEXT PRIMARY KEY,
    n_tweets INTEGER,
    n_interactions INTEGER,          -- replies, mentions, retweets
    templated REAL,                  -- share of its replies/mentions that follow a template
    burst REAL,                      -- share of its interactions sent in bursts
    first_year INTEGER,
    last_year INTEGER,
    bot INTEGER NOT NULL,
    reason TEXT                      -- config | automation | heuristic | human (owner cleared it) | NULL
);
DROP TABLE IF EXISTS twitter_profiles;
CREATE TABLE twitter_profiles (      -- what the public profile said (recentes/profiles.jsonl)
    identity_id INTEGER PRIMARY KEY,
    handle TEXT NOT NULL,
    name TEXT,                       -- as the person writes it
    bio TEXT,
    location TEXT,
    website TEXT,                    -- as shown: host and path, without the scheme
    category TEXT,                   -- the profession or kind of page they chose
    seen_on TEXT                     -- ISO date of the reading
);
"""


# --- reading the archive ----------------------------------------------------------------


def read_js(raw: bytes) -> list:
    """`window.YTD.tweets.part0 = [...]` -> the list."""
    text = raw.decode("utf-8-sig")
    return json.loads(text[text.index("=") + 1:])


def load_archive(paths) -> dict[str, list]:
    """The relevant data files of one or more archive zips, newest zip first."""
    data: dict[str, list] = defaultdict(list)
    taken = set()
    for path in sorted(paths, reverse=True):
        with zipfile.ZipFile(path) as z:
            for member in z.namelist():
                m = _MEMBER.search(member)
                inner = member[m.start():].lstrip("/") if m else None
                if m and m.group(1) in FILES and inner not in taken:
                    taken.add(inner)
                    data[FILES[m.group(1)]].extend(read_js(z.read(member)))
    return data


_NAME_TAIL = re.compile(r"\s(?:[|/~»–—-]|//)\s.*$|\s*[|•·●▪].*$|,\s.*$")


def display_name(raw: str | None) -> str:
    """A self-written display name -> the name in it: fancy letters made plain, emoji and
    whatever follows a separator ("Ana Souza | dev", "Ana Souza - em férias") dropped. '' when
    nothing readable is left: the card then shows the @."""
    text = unicodedata.normalize("NFKC", raw or "")
    text = "".join(" " if unicodedata.category(c) in ("So", "Sk", "Cs", "Co", "Cn", "Cf", "Mn", "Me") else c
                   for c in unicodedata.normalize("NFC", text))
    text = " ".join(text.split())
    return _NAME_TAIL.sub("", text).strip(" .,;:!*_\"'")


def load_profiles(folder) -> dict[str, dict]:
    """Public profiles by account id (recentes/profiles.jsonl), the last reading of each."""
    out: dict[str, dict] = {}
    path = folder / "profiles.jsonl"
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue   # a line cut short by an interrupted collector
        if not isinstance(row, dict):
            continue
        account, handle = _account(row.get("id")), str(row.get("handle") or "").strip().lstrip("@")
        if account and re.fullmatch(r"\w{1,15}", handle):
            out[account] = {"handle": handle, **{k: " ".join(str(row.get(k) or "").split())
                                                for k in ("name", "bio", "location", "website", "category", "on")}}
    return out


def handles(con, identity_ids) -> dict[int, str]:
    """The @handle of each X account among these identities, where one is known."""
    ids = list(identity_ids)
    if not ids or not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'card_identities'").fetchone():
        return {}
    return dict(con.execute(
        "SELECT ci.identity_id, k.nickname FROM cards k JOIN card_identities ci ON ci.card_id = k.id"
        " WHERE k.origin = 'twitter' AND k.nickname != '' AND ci.identity_id IN (SELECT value FROM json_each(?))",
        (json.dumps(ids),)))


def client_name(source: str | None) -> str:
    """'<a href="..." rel="nofollow">Twitter for iPhone</a>' -> 'Twitter for iPhone'."""
    text = re.sub(r"<[^>]*>", "", source or "").strip()
    return text or "(desconhecido)"


def is_human_client(name: str) -> bool:
    name = name.lower()
    return name in HUMAN_CLIENTS or name.startswith(HUMAN_PREFIXES)


def _account(value) -> str | None:
    value = str(value or "").strip()
    return value if value.isdigit() and int(value) > 0 else None


def _tweet_ts(text: str | None) -> int | None:
    try:
        return int(datetime.strptime(text or "", "%a %b %d %H:%M:%S %z %Y").timestamp())
    except ValueError:
        return None


def _iso_ts(text: str | None) -> int | None:
    try:
        return int(datetime.fromisoformat((text or "").replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _year(ts: int | None) -> int | None:
    return datetime.fromtimestamp(ts, timezone.utc).year if ts else None


def creation_year(account: str) -> int | None:
    """Accounts created since ~2016 have time-based ids; older ones are sequential."""
    n = int(account)
    return _year(((n >> 22) + SNOWFLAKE_EPOCH_MS) // 1000) if n > 10**15 else None


_QUOTE = re.compile(r"(?:twitter|x)\.com/(\w{1,15})/status(?:es)?/\d+", re.I)


def parse_tweet(t: dict, deleted: bool = False) -> dict:
    mentions = []  # (account, handle, name), in order, deduplicated
    for m in (t.get("entities") or {}).get("user_mentions") or []:
        account = _account(m.get("id_str") or m.get("id"))
        if account and account not in {x[0] for x in mentions}:
            mentions.append((account, m.get("screen_name") or "", m.get("name") or ""))
    text = t.get("full_text") or t.get("text") or ""
    retweet_of = None
    if text.startswith("RT @"):
        handle = re.match(r"RT @(\w+)", text)
        handle = handle.group(1).lower() if handle else ""
        retweet_of = next((m[0] for m in mentions if m[1].lower() == handle), mentions[0][0] if mentions else None)
    quotes = [m.group(1) for u in (t.get("entities") or {}).get("urls") or []
              if (m := _QUOTE.search(u.get("expanded_url") or ""))]
    return {
        "id": str(t.get("id_str") or t.get("id") or ""),
        "ts": _tweet_ts(t.get("created_at")),
        "client": client_name(t.get("source")),
        "text": text,
        "reply_to": _account(t.get("in_reply_to_user_id_str") or t.get("in_reply_to_user_id")),
        "reply_handle": t.get("in_reply_to_screen_name") or "",
        "reply_status": str(t.get("in_reply_to_status_id_str") or t.get("in_reply_to_status_id") or "") or None,
        "mentions": mentions,
        "retweet_of": retweet_of,
        "quotes": quotes,
        "deleted": deleted,
    }


def parse_dms(rows: list, group: bool) -> list[dict]:
    """dmConversation entries -> {id, group, members, title, messages[{id, ts, sender, recipient, text, ...}]}."""
    out = []
    for row in rows:
        conv = row.get("dmConversation") or {}
        members, title, messages = set(), None, []
        for item in conv.get("messages") or []:
            for key, ev in item.items():
                if not isinstance(ev, dict):
                    continue
                for field in ("participantsSnapshot", "userIds"):
                    members.update(filter(None, map(_account, ev.get(field) or [])))
                if key == "conversationNameUpdate" and ev.get("name"):
                    title = ev["name"]
                if key not in ("messageCreate", "welcomeMessageCreate"):
                    continue
                text = ev.get("text") or ""
                for url in ev.get("urls") or []:
                    if url.get("url") and url.get("expanded"):
                        text = text.replace(url["url"], url["expanded"])
                media = ev.get("mediaUrls") or []
                if media and not re.sub(r"https?://\S+", "", text).strip():
                    text = ""
                sender = _account(ev.get("senderId"))
                members.update(filter(None, (sender, _account(ev.get("recipientId")))))
                messages.append({
                    "id": str(ev.get("id") or ""), "ts": _iso_ts(ev.get("createdAt")), "sender": sender,
                    "recipient": _account(ev.get("recipientId")), "text": text.strip() or None,
                    "n_att": len(media), "n_reactions": len(ev.get("reactions") or []),
                })
        cid = str(conv.get("conversationId") or "")
        if not group:
            members.update(filter(None, map(_account, cid.split("-"))))
        out.append({"id": cid, "group": group, "members": members, "title": title,
                    "messages": sorted(messages, key=lambda m: m["ts"] or 0)})
    return out


def merge_conversations(conversations: list[dict]) -> list[dict]:
    """The same conversation read more than once (two archives in the folder; a file and
    its -partN or old-name copy) -> one. The first copy leads (load_archive reads the
    newest zip first); messages are joined by id, members too, and a title is kept."""
    out: dict[str, dict] = {}
    unnamed = []
    for c in conversations:
        if not c["id"]:
            unnamed.append(c)
            continue
        first = out.get(c["id"])
        if first is None:
            out[c["id"]] = {**c, "members": set(c["members"]), "messages": list(c["messages"])}
            continue
        first["members"] |= c["members"]
        first["title"] = first["title"] or c["title"]
        seen = {m["id"] or (m["ts"], m["sender"], m["text"]) for m in first["messages"]}
        first["messages"] += [m for m in c["messages"] if (m["id"] or (m["ts"], m["sender"], m["text"])) not in seen]
        first["messages"].sort(key=lambda m: m["ts"] or 0)
    return [*out.values(), *unnamed]


# --- automation ------------------------------------------------------------------------

_URL = re.compile(r"https?://\S+|www\.\S+")
_HANDLE = re.compile(r"[@＠]\w+")
_WORD = re.compile(r"[^\W\d_]+")


def words(text: str | None) -> list[str]:
    """Lowercase words, without @handles, links and numbers."""
    return _WORD.findall(_HANDLE.sub(" ", _URL.sub(" ", (text or "").lower())))


def exact(text: str | None) -> str:
    """A message as sent, for one too short to have a shape: lowercase, without @handles,
    whitespace collapsed; links kept (a DM's links come expanded)."""
    return " ".join(_HANDLE.sub(" ", (text or "").lower()).split())


def dense(items: list[tuple[int, str]], seconds: int, n_targets: int) -> list[bool]:
    """For (ts, target) items sorted by time: is each one inside a window of `seconds`
    that reaches at least `n_targets` different targets?"""
    flags = [False] * len(items)
    end = 0
    for start in range(len(items)):
        end = max(end, start)
        while end < len(items) and items[end][0] - items[start][0] <= seconds:
            end += 1
        if len({target for _, target in items[start:end]}) >= n_targets:
            flags[start:end] = [True] * (end - start)
    return flags


def templates(items: list[tuple[str, str, int, str]], short: bool = False) -> dict[str, int]:
    """Messages that follow a template -> template number.

    `items` are (message id, recipient, ts, text). Words that reach fewer than
    TEMPLATE_MIN_TARGETS recipients are dropped (a name, a detail); a message made
    mostly of what is left has that as its shape. A shape that went to many recipients,
    several of them on one day, is a template: people repeat greetings over the years,
    a bot repeats itself to dozens in an afternoon.

    A common first name reaches many recipients too and splits one template into
    variants, so shapes that share most of their words are one template, and any
    message made mostly of a template's words (and holding most of them) joins it.

    With `short` (DMs), a message under TEMPLATE_MIN_WORDS words (a bare link: the bot's
    welcome) has its exact text (see `exact`) as its shape, under the same rule. Such a
    shape is a template of its own: no other message joins it by its words."""
    tokens = {mid: words(text) for mid, _, _, text in items}
    reach: defaultdict[str, set] = defaultdict(set)
    for mid, target, _, _ in items:
        for word in set(tokens[mid]):
            reach[word].add(target)
    by_shape: defaultdict[tuple, list] = defaultdict(list)
    for mid, target, ts, text in items:
        ws = tokens[mid]
        shape = tuple(w for w in ws if len(reach[w]) >= TEMPLATE_MIN_TARGETS)
        if len(ws) >= TEMPLATE_MIN_WORDS:
            if len(shape) >= TEMPLATE_KEEP * len(ws):
                by_shape[shape].append((ts or 0, target, mid))
        elif short and (text := exact(text)):
            by_shape[("", text)].append((ts or 0, target, mid))  # "" is never a word: no clash with word shapes
    found: dict[str, int] = {}
    vocab: list[tuple[int, set]] = []  # (template number, its words), for templates with a word shape
    n_templates = 0
    for shape, group in sorted(by_shape.items(), key=lambda x: -len(x[1])):
        group.sort()
        if len({t for _, t, _ in group}) < TEMPLATE_MIN_TARGETS:
            continue
        if any(dense([(ts, t) for ts, t, _ in group], 86400, TEMPLATE_DAY_TARGETS)):
            is_exact = shape[:1] == ("",)
            number = None if is_exact else _closest(set(shape), vocab)
            if number is None:
                n_templates += 1
                number = n_templates
                if not is_exact:
                    vocab.append((number, set(shape)))
            found.update((mid, number) for _, _, mid in group)
    for mid, _, _, _ in items:
        if mid not in found and len(tokens[mid]) >= TEMPLATE_MIN_WORDS:
            if (number := _closest(set(tokens[mid]), vocab)) is not None:
                found[mid] = number
    return found


def _closest(ws: set, vocab: list[tuple[int, set]]) -> int | None:
    """Number of the template whose words make up most of `ws` and are mostly in it."""
    for number, template in vocab:
        common = len(ws & template)
        if common >= TEMPLATE_KEEP * len(ws) and common >= TEMPLATE_KEEP * len(template):
            return number
    return None


def _target(t: dict) -> str | None:
    return t["reply_to"] or t["retweet_of"] or (t["mentions"][0][0] if t["mentions"] else None)


def _answer(t: dict) -> bool:
    """A reply typed in a person's app to someone's tweet: the owner answering ("Feliz Natal
    pra você também" to each friend who wrote one), never a template."""
    return bool(t.get("reply_status")) and is_human_client(t["client"])


def detection_on(config: dict) -> bool:
    """Setting `twitter_bot_detection` (on unless the config says false)."""
    return config.get("twitter_bot_detection") is not False


def judge_clients(tweets: list[dict], owner: str | None, config: dict) -> dict[str, dict]:
    """Per client app: counts, templated and burst shares, and whether it is a bot. With
    detection off (`detection_on`), only the apps the config names are bots."""
    detect = detection_on(config)
    bot_cfg = {c.lower() for c in config.get("twitter_bot_sources") or []}
    human_cfg = {c.lower() for c in config.get("twitter_human_sources") or []}
    conversational = [t for t in tweets if not t["retweet_of"] and _target(t) not in (None, owner) and not _answer(t)]
    tmpl = templates([(t["id"], _target(t), t["ts"], t["text"]) for t in conversational]) if detect else {}

    # A template sent mostly to people he also addresses by hand is his greeting (as in bot_dms).
    def typed(t: dict) -> bool:
        name = t["client"].lower()
        return name not in bot_cfg and (name in human_cfg or is_human_client(t["client"]))

    by_hand = {a for t in tweets if typed(t) and not t["retweet_of"] and t["id"] not in tmpl
               for a in (t["reply_to"], *(m[0] for m in t["mentions"]))}
    targets: defaultdict[int, set] = defaultdict(set)
    for t in conversational:
        if (number := tmpl.get(t["id"])) is not None:
            targets[number].add(_target(t))
    his = {n for n, ts in targets.items() if len(ts & by_hand) >= TEMPLATE_FRIENDS_SHARE * len(ts)}
    tmpl = {key: n for key, n in tmpl.items() if n not in his}
    for t in tweets:
        t["template"] = tmpl.get(t["id"])
    by_client: defaultdict[str, list] = defaultdict(list)
    for t in tweets:
        by_client[t["client"]].append(t)
    stats: dict[str, dict] = {}
    for client, mine in sorted(by_client.items()):
        talk = sorted((t["ts"] or 0, _target(t)) for t in mine if _target(t) not in (None, owner))
        conv = [t for t in mine if not t["retweet_of"] and _target(t) not in (None, owner)]
        burst = sum(dense(talk, BURST_SECONDS, BURST_TARGETS)) / len(talk) if talk else 0.0
        templated = sum(t["template"] is not None for t in conv) / len(conv) if conv else 0.0
        years = [y for t in mine if (y := _year(t["ts"]))]
        name = client.lower()
        if name in bot_cfg:
            bot, reason = True, "config"
        elif name in human_cfg:
            bot, reason = False, "human"
        elif not detect:
            bot, reason = False, None
        elif name in AUTOMATION_CLIENTS:
            bot, reason = True, "automation"
        elif not is_human_client(client) and len(talk) >= CLIENT_MIN_INTERACTIONS and max(burst, templated) >= CLIENT_BOT_SHARE:
            bot, reason = True, "heuristic"
        else:
            bot, reason = False, None
        stats[client] = {"n_tweets": len(mine), "n_interactions": len(talk), "templated": templated,
                         "burst": burst, "first_year": min(years, default=None),
                         "last_year": max(years, default=None), "bot": bot, "reason": reason}
    for t in tweets:
        t["automated"] = stats[t["client"]]["bot"] or t["template"] is not None
    return stats


def _dm_key(c: dict, m: dict) -> str:
    return f"{c['id']}/{m['id']}"


def _dm_target(c: dict, m: dict) -> str:
    return m["recipient"] if not c["group"] and m["recipient"] else c["id"]


def bot_dms(conversations: list[dict], owner: str | None, dealt: set) -> dict[str, int]:
    """The owner's DMs written by a bot on the account -> template number.

    A DM template (see `templates`) is the bot's, save for what is plainly the owner:
    - a DM sent within REPLY_WINDOW of the other side's message answers it. The bot only
      ever wrote first, so an answer never counts toward a template;
    - a template that went mostly to people the owner deals with himself (`dealt`: in his
      own tweets, or by a DM of his that is plainly typed: an answer, or one no template
      took whose text went to fewer than TEMPLATE_MIN_TARGETS people) is a greeting he
      typed to friends again and again, as on a holiday. The bot wrote to every follower
      alike, strangers by far the most; a bare link it sent to dozens makes nobody someone
      he deals with, even when it was too spread out in time to count as a template."""
    answers = set()
    for c in conversations:
        last_in = None
        for m in c["messages"]:  # sorted by time in parse_dms
            if m["sender"] != owner:
                last_in = m["ts"]
            elif last_in is not None and m["ts"] is not None and m["ts"] - last_in <= REPLY_WINDOW:
                answers.add(_dm_key(c, m))
    items = [(_dm_key(c, m), _dm_target(c, m), m["ts"], m["text"])
             for c in conversations for m in c["messages"]
             if m["sender"] == owner and m["text"] and _dm_key(c, m) not in answers]
    found = templates(items, short=True)
    sent_to: defaultdict[str, set] = defaultdict(set)  # exact text -> recipients
    for _, target, _, text in items:
        if key := exact(text):
            sent_to[key].add(target)

    def typed(c: dict, m: dict) -> bool:
        key = _dm_key(c, m)
        return m["sender"] == owner and key not in found and (
            key in answers or len(sent_to[exact(m["text"])]) < TEMPLATE_MIN_TARGETS)

    by_hand = set(dealt)
    for c in conversations:
        if not c["group"] and any(typed(c, m) for m in c["messages"]):
            by_hand.update(c["members"])
    recipients: defaultdict[int, set] = defaultdict(set)
    for c in conversations:
        for m in c["messages"]:
            if (number := found.get(_dm_key(c, m))) is not None:
                recipients[number].add(_dm_target(c, m))
    his = {n for n, rs in recipients.items() if len(rs & by_hand) >= TEMPLATE_FRIENDS_SHARE * len(rs)}
    return {key: n for key, n in found.items() if n not in his}


def split_dms(c: dict, owner: str | None, bot: dict[str, int]) -> tuple[list, list, list]:
    """One conversation -> (messages kept, the bot's DMs, what came back to the bot).

    The bot did not talk to anyone, so what answers it is no conversation either. In a
    conversation the bot started, nothing counts until the owner first writes himself;
    in one already going, what the other side wrote within ANSWER_WINDOW of a bot DM,
    before the owner wrote again, answers the bot."""
    kept, by_bot, to_bot = [], [], []
    going = False    # a message from a person (either side) is already kept
    last_bot = None  # time of the bot's DM the owner has not followed up himself
    for m in c["messages"]:
        mine = m["sender"] == owner
        if mine and _dm_key(c, m) in bot:
            by_bot.append(m)
            last_bot = m["ts"] or 0
        elif mine:
            kept.append(m)
            going, last_bot = True, None
        elif last_bot is not None and (not going or (m["ts"] or 0) - last_bot <= ANSWER_WINDOW):
            to_bot.append(m)
        else:
            kept.append(m)
            going = True
    return kept, by_bot, to_bot


# --- import ----------------------------------------------------------------------------


def _config() -> dict:
    from . import settings

    return dict(settings.raw())


def _owner(data: dict, conversations: list[dict]) -> str | None:
    for row in data.get("account") or []:
        if owner := _account((row.get("account") or {}).get("accountId")):
            return owner
    # Without account.js: the owner is in every conversation.
    seen = Counter(m for c in conversations for m in c["members"])
    return seen.most_common(1)[0][0] if seen else None


def import_twitter(con, config: dict | None = None) -> dict | None:
    """Import the archive; return the aggregate numbers (also printed)."""
    config = _config() if config is None else config
    paths = sorted((SOURCES / "twitter").glob("*.zip"))
    if not paths:
        print(i18n.t("Twitter: nenhum zip em sources/twitter/"))
        return None
    try:
        data = load_archive(paths)
    except (zipfile.BadZipFile, OSError):
        print(i18n.t("Twitter: o zip não abre (download incompleto?); mantendo o que já foi importado"))
        return None
    conversations = (merge_conversations(parse_dms(data["dms"], False))
                     + merge_conversations(parse_dms(data["group_dms"], True)))
    owner = _owner(data, conversations)
    tweets, seen_ids = [], set()
    for key, deleted in (("tweets", False), ("deleted", True)):
        for row in data[key]:
            t = parse_tweet(row.get("tweet", row), deleted)
            if t["id"] not in seen_ids:
                seen_ids.add(t["id"])
                tweets.append(t)
    clients = judge_clients(tweets, owner, config)

    # Everyone met, with the latest handle seen. The display name only when the owner named
    # the account himself: not a bot of his, and not someone named inside a tweet he retweeted.
    accounts: dict[str, dict] = {}

    def meet(account: str | None, handle: str = "", name: str = "", ts: int | None = None, human: bool = False):
        if not account or account == owner:
            return
        a = accounts.setdefault(account, {"handle": "", "name": "", "ts": -1})
        if (ts or 0) >= a["ts"]:
            a["handle"] = handle or a["handle"]
            if human:
                a["name"] = name or a["name"]
            a["ts"] = ts or 0

    for t in sorted(tweets, key=lambda t: t["ts"] or 0):
        for account, handle, name in t["mentions"]:
            # In a retweet the owner dealt with the author only; the others are named in someone else's words.
            own = not t["retweet_of"] or account == t["retweet_of"]
            meet(account, handle, name, t["ts"], own and not t["automated"])
        meet(t["reply_to"], t["reply_handle"], "", t["ts"])
    by_handle = {a["handle"].lower(): account for account, a in accounts.items() if a["handle"]}
    for c in conversations:
        for account in c["members"]:
            meet(account)
    follower_ids = [a for r in data["followers"] if (a := _account((r.get("follower") or {}).get("accountId")))]
    following_ids = [a for r in data["following"] if (a := _account((r.get("following") or {}).get("accountId")))]
    blocked = [a for r in data["blocks"] if (a := _account((r.get("blocking") or {}).get("accountId")))]
    muted = [a for r in data["mutes"] if (a := _account((r.get("muting") or {}).get("accountId")))]
    for account in (*follower_ids, *following_ids, *blocked, *muted):
        meet(account)

    # Whom the owner dealt with himself in his tweets: automated and other people's words aside.
    # A retweet counts toward telling his DMs from automated ones (`dealt`), but alone it makes
    # nobody a person (`carded`): a retweeted page, brand or celebrity is no relationship.
    dealt: set[str] = set()
    carded: set[str] = set()
    for t in tweets:
        if t["automated"]:
            continue
        if t["retweet_of"]:
            dealt.add(t["retweet_of"])
        else:
            carded.add(t["reply_to"])
            carded.update(m[0] for m in t["mentions"])
            carded.update(by_handle.get(h.lower()) for h in t["quotes"])
    dealt |= carded
    # Direct messages: the bot's are kept apart, without text, and so is what came back to them.
    bot = bot_dms(conversations, owner, dealt) if detection_on(config) else {}
    split = [split_dms(c, owner, bot) for c in conversations]
    # A growth script may have followed and unfollowed people to gain followers and thanked
    # them in DMs and tweets, and the archive does not date follows: none of that is a
    # relationship. Only an account the owner dealt with himself (not by a retweet alone)
    # gets a card, so the rest never become people. They keep their identity (the bot's DMs
    # point at it), but no social events: a card is the only way an identity reaches a person.
    met = set(carded)
    for c, (kept, _, _) in zip(conversations, split):
        if kept:
            met.update(c["members"])
    met.intersection_update(accounts)  # not the owner, not None

    # Everything is known: replace the previous import in one transaction (no executescript,
    # which would commit the clears on their own and leave the source empty if interrupted).
    db.clear_chats(con, "twitter")
    db.clear_cards(con, "twitter")
    db.clear_social(con, "twitter")
    db.ddl(con, SCHEMA)
    source = paths[-1].name
    iid: dict[str, int] = {}
    profiles = load_profiles(SOURCES / "twitter" / "recentes")
    n_unnamed = n_profiled = 0
    for account in sorted(accounts, key=int):
        a = accounts[account]
        iid[account] = db.identity_id(con, "twitter", account)
        if account not in met:
            continue
        n_unnamed += not a["handle"] and not a["name"]
        p = profiles.get(account)
        if p:
            n_profiled += 1
            con.execute("INSERT INTO twitter_profiles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (iid[account], p["handle"], p["name"], p["bio"], p["location"], p["website"], p["category"],
                         p["on"]))
        p = p or {"handle": "", "name": "", "location": ""}
        db.add_card(con, "twitter", source, [("twitter", account, "", "")],
                    name=a["name"] or display_name(p["name"]), nickname=p["handle"] or a["handle"],
                    city=p["location"] or None)
    if owner:
        db.set_meta(con, "twitter_owner_id", owner)

    counts: Counter[str] = Counter()
    rows, bot_rows, per_year = [], [], defaultdict(Counter)
    for c, (kept, by_bot, to_bot) in zip(conversations, split):
        others = sorted(m for m in c["members"] if m != owner and m in iid)
        if not others:
            continue
        for m in by_bot:
            bot_rows.append((None if c["group"] else iid.get(m["recipient"] or others[0]), m["ts"], c["id"],
                             bot[_dm_key(c, m)]))
            per_year[_year(m["ts"])]["dm_bot"] += 1
        for m in to_bot:
            per_year[_year(m["ts"])]["dm_to_bot"] += 1
        if not kept:
            continue
        cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('twitter', ?, ?, ?)",
                          (c["id"], c["title"] if c["group"] else None, int(c["group"])))
        con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(cur.lastrowid, iid[o]) for o in others])
        for m in kept:
            mine = m["sender"] == owner
            kind = "text" if m["text"] else ("media" if m["n_att"] else "other")
            rows.append((cur.lastrowid, m["ts"], None if mine else iid.get(m["sender"]), int(mine), kind, m["text"],
                         m["n_att"], m["n_reactions"]))
            per_year[_year(m["ts"])]["dm_mine" if mine else "dm_in"] += 1
        counts["grupos" if c["group"] else "conversas"] += 1
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.executemany("INSERT INTO twitter_bot_dms VALUES (?, ?, ?, ?)", bot_rows)

    # Social events: what the owner did toward others in his tweets, then the follow graph,
    # for accounts with a card only (the others are counted).
    events = []
    for t in tweets:
        ref, auto = f"tweet:{t['id']}", int(t["automated"])
        year = _year(t["ts"])
        per_year[year]["tweets"] += 1
        per_year[year]["auto"] += auto
        if t["retweet_of"]:
            targets = [("retweet", t["retweet_of"])]
        else:
            targets = [("reply", t["reply_to"])] if t["reply_to"] else []
            targets += [("mention", m[0]) for m in t["mentions"] if m[0] != t["reply_to"]]
            targets += [("retweet", by_handle.get(h.lower())) for h in t["quotes"]]
        firsts = {}  # one event per account and tweet: the strongest kind
        for kind, account in targets:
            firsts.setdefault(account, kind)
        for account, kind in firsts.items():
            if account in iid:
                per_year[year]["interactions"] += 1
                if account in met:
                    events.append(("twitter", kind, t["ts"], iid[account], "out", auto, ref))
                else:
                    counts["unrecorded"] += 1
    followers, following = set(follower_ids), set(following_ids)
    for account in sorted(followers | following, key=int):
        if account not in met:
            counts["unrecorded"] += 1
            continue
        kind, direction = (("follow", "mutual") if account in followers and account in following
                           else ("follow", "out") if account in following else ("follower", "in"))
        events.append(("twitter", kind, None, iid[account], direction, 0, f"follow:{account}"))
    for kind, group in (("block", blocked), ("mute", muted)):
        for a in sorted(set(group)):
            if a in met:
                events.append(("twitter", kind, None, iid[a], "out", 0, f"{kind}:{a}"))
            else:
                counts["unrecorded"] += 1
    con.executemany(
        "INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)", events)
    con.executemany("INSERT INTO twitter_clients VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        (name, s["n_tweets"], s["n_interactions"], round(s["templated"], 3), round(s["burst"], 3),
         s["first_year"], s["last_year"], int(s["bot"]), s["reason"]) for name, s in clients.items()])
    now = int(time.time())
    db.set_meta(con, "imported_at:twitter", now)
    db.record_seen(con, now)
    con.commit()
    from . import sources as _sources, text_index

    if not _sources._IN_IMPORT_ALL:
        text_index.sync_if_present(con, chat=True, email=False)

    by_kind = Counter((e[1], e[4]) for e in events)
    auto_kind = Counter((e[1], e[4]) for e in events if e[5])
    stats = {
        "owner_found": owner is not None, "accounts": len(accounts), "cards": len(met),
        "named": sum(1 for a in met if accounts[a]["name"]), "unnamed": n_unnamed, "profiled": n_profiled,
        "threads": counts["conversas"], "groups": counts["grupos"],
        "dm_mine": sum(r[3] for r in rows), "dm_in": sum(1 - r[3] for r in rows), "dm_bot": len(bot_rows),
        "dm_to_bot": sum(len(s[2]) for s in split), "dm_templates": len(set(bot.values())),
        "unrecorded_events": counts["unrecorded"], "tweets": len(tweets),
        "deleted": sum(t["deleted"] for t in tweets), "auto_tweets": sum(t["automated"] for t in tweets),
        # counted once each when two archives (or a file and its part copy) hold them
        "likes": len({json.dumps(r, sort_keys=True) for r in data["likes"]}), "followers": len(followers),
        "following": len(following), "mutual": len(followers & following), "blocked": len(set(blocked)),
        "muted": len(set(muted)), "uploaded_contacts": len({json.dumps(r, sort_keys=True) for r in data["contacts"]}),
        "events": {f"{k}/{d}": n for (k, d), n in sorted(by_kind.items())},
        "events_auto": {f"{k}/{d}": n for (k, d), n in sorted(auto_kind.items())},
        "clients": clients, "per_year": {y: dict(c) for y, c in sorted(per_year.items(), key=lambda x: x[0] or 0)},
        "following_created": Counter(creation_year(a) for a in following),
        "followers_created": Counter(creation_year(a) for a in followers),
    }
    report(stats)
    return stats


# --- report ----------------------------------------------------------------------------


def _pct(part: float, whole: float) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "-"


def _years(counter: Counter) -> str:
    known = sorted((y, n) for y, n in counter.items() if y)
    old = counter.get(None, 0)
    old_part = [i18n.t("até ~2015 (id antigo): {n}", n=i18n.fmt_num(old))] if old else []
    return ", ".join(old_part + [f"{y}: {i18n.fmt_num(n)}" for y, n in known]) or "-"


_CLIENT_REASON = {
    "config": i18n.N_("ROBÔ (config)"),
    "automation": i18n.N_("automação"),
    "heuristic": i18n.N_("ROBÔ (heurística)"),
    "human": i18n.N_("humano (config)"),
}


def report(s: dict) -> None:
    if not s["owner_found"]:
        print(i18n.t("Twitter: aviso: account.js não encontrado; o dono foi deduzido das conversas."))
    print(i18n.t(
        "Twitter: {accounts} contas, {cards} com quem você lidou ({named} com nome; as outras "
        "só pelo robô, por seguir ou por retweets: sem ficha); {threads} conversas individuais, "
        "{groups} grupos, {dm_mine} mensagens suas e {dm_in} recebidas; "
        "{dm_bot} mensagens suas automáticas ({dm_templates} modelo(s)) e {dm_to_bot} "
        "respostas a elas ficaram de fora.",
        accounts=i18n.fmt_num(s["accounts"]),
        cards=i18n.fmt_num(s["cards"]),
        named=i18n.fmt_num(s["named"]),
        threads=i18n.fmt_num(s["threads"]),
        groups=i18n.fmt_num(s["groups"]),
        dm_mine=i18n.fmt_num(s["dm_mine"]),
        dm_in=i18n.fmt_num(s["dm_in"]),
        dm_bot=i18n.fmt_num(s["dm_bot"]),
        dm_templates=i18n.fmt_num(s["dm_templates"]),
        dm_to_bot=i18n.fmt_num(s["dm_to_bot"]),
    ))
    if s["profiled"] or s["unnamed"]:
        print(i18n.t(
            "Twitter: {unnamed} contas vieram do arquivo só com o número; {profiled} fichas "
            "completadas com o perfil público (sources/twitter/recentes/profiles.jsonl).",
            unnamed=i18n.fmt_num(s["unnamed"]),
            profiled=i18n.fmt_num(s["profiled"]),
        ))
    print(i18n.t(
        "Twitter: {tweets} tweets ({deleted} apagados), {auto_tweets} automáticos "
        "({pct}); {likes} curtidas (sem autor no arquivo, não importadas).",
        tweets=i18n.fmt_num(s["tweets"]),
        deleted=i18n.fmt_num(s["deleted"]),
        auto_tweets=i18n.fmt_num(s["auto_tweets"]),
        pct=_pct(s["auto_tweets"], s["tweets"]),
        likes=i18n.fmt_num(s["likes"]),
    ))
    print(i18n.t(
        "Twitter: seguindo {following}, seguidores {followers}, mútuos {mutual}, "
        "bloqueados {blocked}, silenciados {muted}; "
        "{uploaded} contatos da agenda enviada ao Twitter (um e-mail ou telefone cada, "
        "sem nome: não importados).",
        following=i18n.fmt_num(s["following"]),
        followers=i18n.fmt_num(s["followers"]),
        mutual=i18n.fmt_num(s["mutual"]),
        blocked=i18n.fmt_num(s["blocked"]),
        muted=i18n.fmt_num(s["muted"]),
        uploaded=i18n.fmt_num(s["uploaded_contacts"]),
    ))
    print("\n" + i18n.t("Eventos sociais (tipo/direção: total, automáticos):"))
    for key, n in s["events"].items():
        print(f"  {key:<16} {i18n.fmt_num(n):>9}  {i18n.fmt_num(s['events_auto'].get(key, 0)):>9}")
    total = sum(s["events"].values())
    auto = sum(s["events_auto"].values())
    print(f"  {i18n.t('total'):<16} {i18n.fmt_num(total):>9}  {i18n.fmt_num(auto):>9} ({_pct(auto, total)})")
    print("  " + i18n.t(
        "{n} sinais de contas sem ficha (robô, seguir, bloquear, retweet) não foram registrados.",
        n=i18n.fmt_num(s["unrecorded_events"]),
    ))

    print("\n" + i18n.t("Por aplicativo (tweets, interações, % modelo, % rajada, anos, robô?):"))
    ranked = sorted(s["clients"].items(), key=lambda x: -x[1]["n_tweets"])
    for name, c in ranked[:30]:
        years = f"{c['first_year']}–{c['last_year']}" if c["first_year"] else "-"
        reason_key = _CLIENT_REASON.get(c["reason"])
        flag = i18n.t(reason_key) if reason_key else ""
        print(f"  {name[:34]:<34} {i18n.fmt_num(c['n_tweets']):>8} {i18n.fmt_num(c['n_interactions']):>8} "
              f"{100 * c['templated']:>5.0f}% {100 * c['burst']:>5.0f}%  {years:<10} {flag}")
    if len(ranked) > 30:
        rest = ranked[30:]
        print("  " + i18n.t(
            "... mais {apps} aplicativos com {tweets} tweets",
            apps=len(rest),
            tweets=i18n.fmt_num(sum(c["n_tweets"] for _, c in rest)),
        ))

    print("\n" + i18n.t("Por ano (tweets, automáticos, interações; DMs suas, automáticas, recebidas, respostas ao robô):"))
    for year, c in s["per_year"].items():
        y_lbl = year or i18n.t("sem data")
        print(f"  {y_lbl}  {i18n.fmt_num(c.get('tweets', 0)):>7} {i18n.fmt_num(c.get('auto', 0)):>7} {i18n.fmt_num(c.get('interactions', 0)):>7}"
              f"   {i18n.fmt_num(c.get('dm_mine', 0)):>7} {i18n.fmt_num(c.get('dm_bot', 0)):>7} {i18n.fmt_num(c.get('dm_in', 0)):>7} {i18n.fmt_num(c.get('dm_to_bot', 0)):>7}")
    print("\n" + i18n.t("Seguir não tem data no arquivo. Ano de criação das contas (o follow é desse ano ou depois):"))
    print("  " + i18n.t("seguindo:   {years}", years=_years(s["following_created"])))
    print("  " + i18n.t("seguidores: {years}", years=_years(s["followers_created"])))
    print(i18n.t(
        'Para marcar um aplicativo como robô (ou desmarcar): Preferências > Robôs e automação na interface '
        '(ou "twitter_bot_sources" / "twitter_human_sources" em data/config.json), e rode de novo.'
    ))


# --- command line ----------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("twitter", help="importa o arquivo do Twitter/X (sources/twitter/*.zip) e mostra o que foi robô")
    return ["twitter"]


def run(args) -> None:
    if args.cmd == "twitter":
        from . import text_index

        con = db.connect()
        import_twitter(con)
        text_index.sync(con, chat=True, email=False)
        con.close()
