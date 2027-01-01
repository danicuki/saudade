"""Import everything found under sources/ other than the mailbox.

Each platform has its own folder. Importing rebuilds that source's rows from
scratch, so it is safe to re-run after dropping in new files. Each importer replaces
its rows in one transaction and stamps `imported_at:<source>` in it, so the stamp
says when the rows were really rebuilt; it returns True when it did.
Console output is aggregate numbers only.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import sys
import time
import uuid
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from . import db, i18n, markers, voice
from .i18n import N_, t
from .paths import SOURCES
from .phones import normalize_phone
from .text import json_lines
from .vcard import parse_vcards, read_text


def signal_group_ref(master_key: bytes) -> str | None:
    """A Signal group's ref that survives re-imports: a hash of its master key (the key
    itself never leaves the import). The chat id is only valid inside one backup file."""
    return "group:" + hashlib.sha256(master_key).hexdigest()[:24] if master_key else None


def _config() -> dict:
    from . import settings

    return dict(settings.raw())


def _region() -> str:
    """The country phone numbers without a country code are read as (setting `default_region`)."""
    from . import settings

    return settings.get("default_region")


def _email(value: str) -> str | None:
    value = value.strip().strip("<>").lower()
    local, at, domain = value.partition("@")
    return value if at and local and "." in domain and " " not in value else None


_IN_IMPORT_ALL = False


def _stamp(con, origin: str) -> None:
    now = int(time.time())
    db.set_meta(con, f"imported_at:{origin}", now)
    db.record_seen(con, now)
    con.commit()


def _done(con, origin: str) -> bool:
    """Stamp and commit a rebuilt source: Sources shows the date, and it must not move
    when an import kept the old rows (no file, no key, a zip that does not open)."""
    con.execute("DELETE FROM meta WHERE key = ?", (_MARK + origin,))  # import_all writes the new one
    _stamp(con, origin)
    if origin != "agenda" and not _IN_IMPORT_ALL:
        from . import text_index

        text_index.sync_if_present(con, chat=True, email=False)
    return True


# --- a source whose files did not change ---------------------------------------
# An update runs every importer, and most days most files are the same as yesterday's. Reading
# them again gives the same rows under new ids, and then everything kept by id (the search index)
# is done again too. So `import_all` keeps, next to the rows, a mark of all they were made from.

_MARK = "intake_fp:import:"  # + the source, in `meta`
_FOLDERS = {"agenda": ("contacts",), "signal": ("signal", "relay/signal"), "whatsapp": ("whatsapp", "relay/whatsapp")}


def _stat_line(path: str) -> bytes:
    st = os.stat(path)
    return os.fsencode(path) + f"\0{st.st_size}\0{st.st_mtime_ns}\0{st.st_ctime_ns}\n".encode()


@functools.lru_cache(maxsize=1)
def _code_mark() -> bytes:
    """This version of the program: another one may read the same files differently."""
    code = sorted(Path(__file__).parent.glob("*.py")) or [Path(sys.executable)]  # one file when packed as an app
    return b"".join(_stat_line(str(p)) for p in code)


def _inputs_mark(con, origin: str) -> str | None:
    """A hash of all an import of `origin` is made from: its files, the settings, the program and
    what it looks up in the database. None when it has no files or one cannot be looked at."""
    from . import settings

    digest, n_files, seen = hashlib.sha256(), 0, set()
    try:
        for folder in _FOLDERS.get(origin, (origin,)):
            for root, folders, names in os.walk(SOURCES / folder, followlinks=True):
                here = os.stat(root)
                if (here.st_dev, here.st_ino) in seen:  # a link back to a folder above
                    folders.clear()
                    continue
                seen.add((here.st_dev, here.st_ino))
                folders.sort()
                for name in sorted(names):
                    if not name.endswith("-shm"):  # SQLite's own, touched by reading
                        digest.update(_stat_line(os.path.join(root, name)))
                        n_files += 1
        digest.update(_code_mark())
    except OSError:
        return None
    if not n_files:
        return None
    looked_up: list = [_region()]
    if origin == "whatsapp":  # a blocked number is linked when any source knows it
        looked_up += con.execute("SELECT COUNT(*), MAX(id) FROM identities WHERE kind IN ('phone', 'whatsapp')").fetchone()
    elif origin == "icq":  # whose database is whose
        from .sources_icq import _owner_emails, _owner_uins

        looked_up += [sorted(_owner_emails(con)), sorted(_owner_uins(con))]
    digest.update(json.dumps([settings.raw(), looked_up], sort_keys=True, default=str).encode())
    return digest.hexdigest()


def _audio_is_there(con, origin: str) -> bool:
    """Every voice file the source's messages point at is still on disk (an import brings a lost one back)."""
    voice.ensure_schema(con)
    return all(voice.path(sha, ext, sources_dir=SOURCES).is_file() for sha, ext in con.execute(
        "SELECT DISTINCT cm.sha256, cm.ext FROM chat_threads t JOIN chat_messages m ON m.thread_id = t.id"
        " JOIN chat_media cm ON cm.message_id = m.id WHERE t.source = ? AND cm.sha256 IS NOT NULL", (origin,)))


# --- address book -------------------------------------------------------------


def import_agenda(con) -> bool | None:
    region = _region()
    files = sorted((SOURCES / "contacts").glob("*.vcf"))
    if not files:
        print(t("Agenda: nenhum .vcf em sources/contacts/"))
        return None
    if len(files) > 1:
        print(t(
            "Agenda: aviso: {n} arquivos .vcf em sources/contacts/, lidos juntos. Se um deles é uma "
            "exportação antiga, remova a exportação antiga: contatos apagados voltariam e números antigos "
            "virariam fichas à parte.",
            n=len(files),
        ))
    db.clear_cards(con, "agenda")
    n_cards = n_phones = n_bad_phones = n_emails = 0
    for path in files:
        for card in parse_vcards(read_text(path.read_bytes())):
            identities = []
            for entry in card["phones"]:
                phone = normalize_phone(entry["value"], region)
                n_bad_phones += phone is None
                if phone:
                    identities.append(("phone", phone, ",".join(entry["types"]), entry["value"]))
            for entry in card["emails"]:
                if email := _email(entry["value"]):
                    identities.append(("email", email, ",".join(entry["types"]), entry["value"]))
            identities = list({i[:2]: i for i in identities}.values())
            n_phones += sum(1 for i in identities if i[0] == "phone")
            n_emails += sum(1 for i in identities if i[0] == "email")
            place = (card["places"] or [{}])[0]
            db.add_card(
                con, "agenda", path.name, identities,
                name=card["name"], given=card["given"], family=card["family"],
                nickname=card["nickname"], org=card["org"], title=card["title"], note=card["note"],
                birthday=card["birthday"], categories=json.dumps(card["categories"], ensure_ascii=False),
                city=place.get("city"), country=place.get("country"),
            )
            n_cards += 1
    _done(con, "agenda")
    print(t(
        "Agenda: {cards} contatos de {files} arquivo(s); {phones} telefones, "
        "{emails} e-mails; {bad_phones} telefones incompletos (sem DDD/país) ficaram de fora.",
        cards=i18n.fmt_num(n_cards),
        files=len(files),
        phones=i18n.fmt_num(n_phones),
        emails=i18n.fmt_num(n_emails),
        bad_phones=i18n.fmt_num(n_bad_phones),
    ))
    return True


# --- Signal -------------------------------------------------------------------


def _signal_key() -> str | None:
    for name in ("key.txt", "chave.txt", "key"):
        path = SOURCES / "signal" / name
        if path.is_file():
            return path.read_text()
    return None


def _full(given: str, family: str) -> str:
    return " ".join(p for p in (given.strip(), family.strip()) if p)


def import_signal(con) -> bool | None:
    from .proto import signal_backup_pb2 as pb
    from .signal_backup import BadKey, find_backup, open_backup

    folder = SOURCES / "signal"
    desktop = signal_desktop_file()
    stream = ()
    if folder.is_dir() and find_backup(folder) is not None:
        key = _signal_key()
        problem = None
        if key is None:
            problem = t("sem chave em sources/signal/key.txt")
        else:
            try:
                stream = open_backup(folder, key)
            except BadKey as exc:
                problem = str(exc)
        if problem is not None:
            if desktop is None:
                print(t("Signal: {problem}; mantendo o que já foi importado", problem=problem))
                return None
            print(t("Signal: {problem}; o que veio do backup fica, e entra só o que é novo no Signal Desktop",
                    problem=problem))
            return _signal_desktop_on_top(con, desktop)
    elif desktop is None:
        print(t("Signal: nenhum backup em sources/signal/ (nem do sincronizador)"))
        return None
    # Only now, with everything there opening, replace what was imported before.
    db.clear_chats(con, "signal")
    db.clear_cards(con, "signal")
    db.clear_social(con, "signal")

    recipients: dict[int, tuple[str, int | None]] = {}  # recipient id -> (kind, identity id)
    by_aci: dict[bytes, int] = {}
    groups: dict[int, tuple[str, list[bytes]]] = {}  # recipient id -> (title, member ACIs)
    threads: dict[int, int] = {}  # chat id -> thread id
    private: dict[int, int] = {}  # identity id -> its one-to-one thread
    by_ref: dict[str, int] = {}  # group ref -> thread id
    counts: Counter[str] = Counter()
    rows, events = [], []

    for frame in stream:
        if isinstance(frame, pb.BackupInfo):
            continue
        which = frame.WhichOneof("item")
        if which == "recipient":
            r = frame.recipient
            kind = r.WhichOneof("destination")
            if kind == "contact":
                c = r.contact
                identities = []
                if c.HasField("aci"):
                    identities.append(("signal", str(uuid.UUID(bytes=c.aci)), "", ""))
                elif c.HasField("pni"):
                    identities.append(("signal", "pni:" + str(uuid.UUID(bytes=c.pni)), "", ""))
                phone = normalize_phone(f"+{c.e164}") if c.HasField("e164") else None
                if phone:
                    identities.append(("phone", phone, "signal", f"+{c.e164}"))
                if not identities:
                    recipients[r.id] = ("other", None)
                    continue
                profile = _full(c.profileGivenName, c.profileFamilyName)
                system = _full(c.systemGivenName, c.systemFamilyName)
                name = system or _full(c.nickname.given, c.nickname.family) or profile
                db.add_card(con, "signal", "signal", identities, name=name, nickname=profile, note=c.note)
                iid = db.identity_id(con, *identities[0][:2])
                recipients[r.id] = ("contact", iid)
                if c.HasField("aci"):
                    by_aci[c.aci] = iid
                counts["contatos"] += 1
                counts["contatos com telefone"] += phone is not None
                # The owner blocked them; or they left Signal (the number no longer reaches them there).
                if c.blocked:
                    events.append(("signal", "block", (c.blockedAtTimestamp // 1000) or None, iid, "out"))
                    counts["bloqueados"] += 1
                if c.HasField("notRegistered"):
                    events.append(("signal", "not_registered",
                                   (c.notRegistered.unregisteredTimestamp // 1000) or None, iid, "in"))
                    counts["fora do Signal"] += 1
            elif kind == "group":
                members = [m.userId for m in r.group.snapshot.members]
                groups[r.id] = (r.group.snapshot.title.title, members, signal_group_ref(r.group.masterKey))
                recipients[r.id] = ("group", None)
            else:
                recipients[r.id] = (kind or "other", None)
        elif which == "chat":
            kind, iid = recipients.get(frame.chat.recipientId, ("other", None))
            if kind not in ("contact", "group"):
                continue
            title, ref = groups[frame.chat.recipientId][::2] if kind == "group" else (None, None)
            cur = con.execute(
                "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('signal', ?, ?, ?)",
                (ref or str(frame.chat.id), title, int(kind == "group")),
            )
            threads[frame.chat.id] = cur.lastrowid
            if kind == "contact":
                con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, iid))
                private[iid] = cur.lastrowid
            else:
                by_ref[ref or str(frame.chat.id)] = cur.lastrowid
                threads[-frame.chat.id] = frame.chat.recipientId  # resolved after all contacts are known
        elif which == "chatItem":
            item = frame.chatItem
            thread = threads.get(item.chatId)
            if thread is None:
                continue
            from_me = item.WhichOneof("directionalDetails") == "outgoing"
            what = item.WhichOneof("item")
            text, n_att, n_reactions = None, 0, 0
            vmeta = None
            if what == "standardMessage":
                m = item.standardMessage
                text, n_att, n_reactions = m.text.body or None, len(m.attachments), len(m.reactions)
                voice_att = next(
                    (
                        a for a in m.attachments
                        if a.flag == pb.MessageAttachment.VOICE_MESSAGE
                        and (not a.pointer.contentType or a.pointer.contentType.lower().startswith("audio/"))
                    ),
                    None,
                )
                if not text and voice_att is not None:
                    kind = "voice"
                    secs = voice.clean_seconds(
                        voice_att.pointer.audioDurationSeconds
                        if voice_att.pointer.HasField("audioDurationSeconds")
                        else None
                    )
                    vmeta = (None, None, None, None, secs)
                else:
                    kind = "text" if text else "media"
            elif what == "directStoryReplyMessage":
                text = item.directStoryReplyMessage.textReply.text.body or item.directStoryReplyMessage.emoji or None
                kind = "text"
            elif what == "updateMessage":
                update = item.updateMessage.WhichOneof("update")
                if update == "individualCall":
                    call = item.updateMessage.individualCall
                    from_me = call.direction == pb.IndividualCall.OUTGOING
                    answered = call.state in (pb.IndividualCall.ACCEPTED, pb.IndividualCall.UNKNOWN_STATE)
                elif update == "groupCall":
                    answered = item.updateMessage.groupCall.state not in (
                        pb.GroupCall.DECLINED, pb.GroupCall.MISSED, pb.GroupCall.MISSED_NOTIFICATION_PROFILE,
                        pb.GroupCall.RINGING)
                else:
                    continue  # timers, profile changes, joins: not interaction
                kind = "call" if answered else "other"  # missed, declined, unanswered: as Telegram and Facebook
            else:
                kind = {
                    "stickerMessage": "sticker", "viewOnceMessage": "media", "contactMessage": "contact",
                    "remoteDeletedMessage": "deleted", "adminDeletedMessage": "deleted",
                }.get(what, "other")
            sender = None if from_me else recipients.get(item.authorId, ("other", None))[1]
            rows.append((thread, item.dateSent // 1000, sender, int(from_me), kind, text, n_att, n_reactions, vmeta))
            counts["suas" if from_me else "recebidas"] += 1

    for chat_id, thread in list(threads.items()):
        if chat_id > 0 and -chat_id in threads:
            members = {by_aci[aci] for aci in groups[threads[-chat_id]][1] if aci in by_aci}
            con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(thread, i) for i in members])
    if desktop is not None:
        # A message both have: the backup's row stays, with what the Desktop copy knows better
        # about it (the backup carries no audio; the relay may have sent the voice message's).
        textless: dict[tuple, list] = defaultdict(list)
        for at, row in enumerate(rows):
            if row[5] is None and row[4] in _SIGNAL_KIND_SAYS:
                textless[_signal_mark(row)].append([at, row[4], *_signal_voice_has(row[8])])
        better: list = []
        rows += _signal_desktop(con, desktop, private, by_ref, by_aci, Counter(_signal_mark(r) for r in rows), counts,
                                textless=textless, better=better)
        for at, kind, n_att, vmeta in better:
            row = rows[at]
            rows[at] = (*row[:4], kind, row[5], max(row[6] or 0, n_att), row[7],
                        _signal_voice_joined(row[8], vmeta) if kind == "voice" else None)
    rows.sort(key=lambda r: r[1])
    voice.insert_chat_messages_with_media(con, rows)
    con.executemany("INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES (?, ?, ?, ?, ?)",
                    events)
    _done(con, "signal")
    n_threads = con.execute("SELECT COUNT(*), SUM(is_group) FROM chat_threads WHERE source = 'signal'").fetchone()
    n_groups = n_threads[1] or 0
    base_msg = t(
        "Signal: {contacts} contatos ({with_phone} com telefone, "
        "{blocked} bloqueados, {left} que saíram do Signal), "
        "{direct} conversas individuais, {groups} grupos, "
        "{mine} mensagens suas e {received} recebidas.",
        contacts=i18n.fmt_num(counts["contatos"]),
        with_phone=i18n.fmt_num(counts["contatos com telefone"]),
        blocked=i18n.fmt_num(counts["bloqueados"]),
        left=i18n.fmt_num(counts["fora do Signal"]),
        direct=i18n.fmt_num(n_threads[0] - n_groups),
        groups=i18n.fmt_num(n_groups),
        mine=i18n.fmt_num(counts["suas"]),
        received=i18n.fmt_num(counts["recebidas"]),
    )
    if desktop is not None:
        extra_msg = " " + t(
            "Do Signal Desktop: {desktop} mensagens a mais ({repeated} já estavam no backup).",
            desktop=i18n.fmt_num(counts["desktop"]),
            repeated=i18n.fmt_num(counts["repetidas"]),
        )
    else:
        extra_msg = ""
    print(base_msg + extra_msg)
    return True


def signal_desktop_file():
    """What the Mac relay extracted from Signal Desktop (sources/relay/signal/), or None."""
    path = SOURCES / "relay" / "signal" / "signal-desktop.sqlite"
    return path if path.is_file() else None


SIGNAL_DESKTOP_FORMAT = "1"


def _signal_mark(row) -> tuple:
    """A message as Signal Desktop and the backup can both name it: thread, second, direction, sender."""
    return (row[0], row[1], row[3], row[2])


# How much a kind says about a message without text: a later copy may only say more.
_SIGNAL_KIND_SAYS = {"other": 0, "media": 1, "voice": 2}


def _signal_voice_has(vmeta) -> tuple[bool, bool]:
    """What is known of a voice message: (its length, its audio)."""
    return (vmeta is not None and vmeta[4] is not None, vmeta is not None and vmeta[0] is not None)


def _signal_voice_joined(here, brought):
    """A voice message's data from two copies: the audio of the first that has it, and a length."""
    if here is None or brought is None:
        return here if brought is None else brought
    audio = here[:4] if here[0] else brought[:4]
    return (*audio, here[4] if here[4] is not None else brought[4])


def _signal_named_better(candidates: list | None, kind: str, vmeta) -> int | None:
    """Among the messages already here with one mark (`[id, kind, has length, has audio]`), the
    one a Desktop row of this `kind` names better: its id, taken out of the list. None when there
    is none (the row here already says as much)."""
    says = _SIGNAL_KIND_SAYS.get(kind)
    if not candidates or not says:
        return None
    brings_length, brings_audio = _signal_voice_has(vmeta) if kind == "voice" else (False, False)
    for i, (mid, here, has_length, has_audio) in enumerate(candidates):
        if _SIGNAL_KIND_SAYS.get(here, 9) < says or (
                here == "voice" and ((brings_length and not has_length) or (brings_audio and not has_audio))):
            del candidates[i]
            return mid
    return None


def _signal_apply_better(con, better: list) -> None:
    """Write what the Desktop copy knows better about messages already here: the kind, the
    number of attachments, and a voice message's length (its audio, when it came)."""
    for mid, kind, n_att, vmeta in better:
        con.execute("UPDATE chat_messages SET kind = ?, n_att = MAX(COALESCE(n_att, 0), ?) WHERE id = ?",
                    (kind, n_att, mid))
        if kind != "voice":
            continue
        sha, ext, mime, n_bytes, secs = vmeta if vmeta is not None else (None, None, None, None, None)
        if con.execute("SELECT 1 FROM chat_media WHERE message_id = ? AND kind = 'voice'", (mid,)).fetchone():
            con.execute("UPDATE chat_media SET seconds = COALESCE(seconds, ?), sha256 = COALESCE(sha256, ?),"
                        " ext = COALESCE(ext, ?), mime = COALESCE(mime, ?), bytes = COALESCE(bytes, ?)"
                        " WHERE message_id = ? AND kind = 'voice'", (secs, sha, ext, mime, n_bytes, mid))
        else:
            con.execute("INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)"
                        " VALUES (?, 'voice', ?, ?, ?, ?, ?)", (mid, sha, ext, mime, n_bytes, secs))


def _signal_desktop_on_top(con, path) -> bool:
    """The backup no longer opens (its key was put away) but Signal Desktop sent news: keep every
    row the backup gave and add only what is new, as a full import would."""
    db.ensure_seen_seeded(con)
    private = {iid: thread for thread, iid in con.execute(
        "SELECT t.id, m.identity_id FROM chat_threads t JOIN chat_members m ON m.thread_id = t.id"
        " WHERE t.source = 'signal' AND t.is_group = 0")}
    by_ref = {ext: thread for thread, ext in con.execute(
        "SELECT id, ext_id FROM chat_threads WHERE source = 'signal' AND is_group = 1 AND ext_id IS NOT NULL")}
    by_aci = {value: iid for iid, value in con.execute("SELECT id, value FROM identities WHERE kind = 'signal'")}
    have = Counter(_signal_mark(r) for r in con.execute(
        "SELECT m.thread_id, m.ts, m.sender_id, m.from_me FROM chat_messages m"
        " JOIN chat_threads t ON t.id = m.thread_id WHERE t.source = 'signal'"))
    # A backup imported before groups were named by reference left the chat's number on them.
    legacy: dict[int, Counter] = defaultdict(Counter)
    for thread, ts, from_me, text in con.execute(
            "SELECT m.thread_id, m.ts, m.from_me, m.text FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
            " WHERE t.source = 'signal' AND t.is_group = 1 AND (t.ext_id IS NULL OR t.ext_id NOT LIKE 'group:%')"):
        legacy[thread][(ts, int(bool(from_me)), text or "")] += 1
    # Messages without text already here, which the Desktop copy may name better this time: an
    # older relay did not see attachments at all, and an older import did not know voice messages.
    voice.ensure_schema(con)
    textless: dict[tuple, list] = defaultdict(list)
    for thread, ts, sender, from_me, mid, kind, secs, sha in con.execute(
            "SELECT m.thread_id, m.ts, m.sender_id, m.from_me, m.id, m.kind, cm.seconds, cm.sha256 FROM chat_messages m"
            " JOIN chat_threads t ON t.id = m.thread_id"
            " LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " WHERE t.source = 'signal' AND m.text IS NULL AND m.kind IN ('other', 'media', 'voice')"
            " ORDER BY m.id"):
        textless[_signal_mark((thread, ts, sender, from_me))].append([mid, kind, secs is not None, sha is not None])
    better: list = []
    counts: Counter[str] = Counter()
    rows = _signal_desktop(con, path, private, by_ref, by_aci, have, counts, legacy, textless, better)
    rows.sort(key=lambda r: r[1])
    voice.insert_chat_messages_with_media(con, rows)
    _signal_apply_better(con, better)
    _done(con, "signal")
    if counts["grupos reconhecidos"]:
        print(t(
            "Signal: do Signal Desktop, {desktop} mensagens novas e {contacts} contatos novos "
            "({repeated} mensagens já estavam aqui; {known} grupos de antes reconhecidos).",
            desktop=i18n.fmt_num(counts["desktop"]),
            contacts=i18n.fmt_num(counts["contatos"]),
            repeated=i18n.fmt_num(counts["repetidas"]),
            known=i18n.fmt_num(counts["grupos reconhecidos"]),
        ))
    else:
        print(t(
            "Signal: do Signal Desktop, {desktop} mensagens novas e {contacts} contatos novos "
            "({repeated} mensagens já estavam aqui).",
            desktop=i18n.fmt_num(counts["desktop"]),
            contacts=i18n.fmt_num(counts["contatos"]),
            repeated=i18n.fmt_num(counts["repetidas"]),
        ))
    if counts["melhoradas"]:
        print(i18n.tn(
            counts["melhoradas"],
            "Signal: {n} mensagem que já estava aqui ganhou o tipo certo (foto, arquivo ou mensagem de voz).",
            "Signal: {n} mensagens que já estavam aqui ganharam o tipo certo (foto, arquivo ou mensagem de voz).",
        ))
    return True


def _legacy_group(src, conv_id: str, legacy: dict) -> int | None:
    """The group thread of an older import that is this Signal Desktop group, or None. It is the
    same group when most of what Desktop holds for the period that thread covers is already in it,
    to the second, the direction and the text (at least 3 such messages, and half of that period)."""
    mine = Counter((int(sent) // 1000, int(bool(from_me)), text or "") for sent, from_me, text in src.execute(
        "SELECT sent_at, from_me, text FROM messages WHERE conv_id = ? AND sent_at", (conv_id,)))
    best, shared = None, 0
    for thread, theirs in legacy.items():
        n = sum(min(c, theirs[k]) for k, c in mine.items() if k in theirs)
        if n > shared:
            best, shared = thread, n
    if best is None:
        return None
    last = max(k[0] for k in legacy[best])
    covered = sum(c for k, c in mine.items() if k[0] <= last)
    return best if shared >= 3 and shared >= covered / 2 else None


def _is_signal_voice_attachment(att: dict) -> bool:
    """True when a Signal Desktop attachment dict carries `audio/*` and the voice-message mark."""
    ctype = str(att.get("contentType") or att.get("content_type") or "").strip().lower()
    if not ctype.startswith("audio/"):
        return False
    if att.get("voiceNote") or att.get("isVoiceNote") or att.get("voice_note"):
        return True
    flags = att.get("flags")
    if isinstance(flags, int) and not isinstance(flags, bool) and (flags & 1) != 0:
        return True
    flag = att.get("flag")
    return flag in (1, "VOICE_MESSAGE", "voice_message")


def _signal_attachment_seconds(att: dict) -> int | None:
    for key in ("audioDurationSeconds", "durationSeconds", "duration_seconds", "seconds"):
        if att.get(key) is not None:
            return voice.clean_seconds(att.get(key))
    if att.get("durationMs") is not None:
        try:
            return voice.clean_seconds(float(att["durationMs"]) / 1000.0)
        except (TypeError, ValueError):
            return None
    if att.get("duration") is not None:
        return voice.clean_seconds(att.get("duration"))
    return None


def _store_signal_desktop_audio(base_dir, att: dict) -> tuple[str, str, str, int] | None:
    """Store a Signal Desktop voice file if it sits unencrypted inside `base_dir`."""
    # Newer Signal Desktop versions encrypt attachments on disk (`localKey` / random ciphertext):
    # never attempt decryption here and never store unreadable ciphertext bytes as audio.
    if att.get("localKey") or att.get("encryptionKey"):
        return None
    raw_rel = att.get("path") or att.get("file")
    if not isinstance(raw_rel, str) or not raw_rel.strip() or "\x00" in raw_rel:
        return None
    rel = raw_rel.strip().replace("\\", "/").lstrip("/")
    if not rel:
        return None
    root = Path(base_dir).resolve()
    search_bases = [
        Path(base_dir) / "attachments.noindex",
        Path(base_dir) / "attachments",
        Path(base_dir),
    ]
    ext = voice.ext_for(
        name=str(att.get("fileName") or att.get("filename") or rel),
        mime=str(att.get("contentType") or att.get("content_type") or ""),
    )
    if ext is None:
        return None
    for sbase in search_bases:
        try:
            sbase_root = sbase.resolve()
            if sbase != Path(base_dir) and root not in sbase_root.parents:
                continue
            cand = (sbase / rel).resolve()
            if sbase_root not in cand.parents or not cand.is_file():
                continue
            st = cand.stat()
            if not (0 < st.st_size <= voice.MAX_FILE_BYTES):
                continue
            with open(cand, "rb") as fp:
                head = fp.read(16)
            if not voice.is_readable_audio_header(head):
                continue
            return voice.try_store(cand, ext, sources_dir=SOURCES)
        except OSError:
            continue
    return None


def _signal_desktop(con, path, private: dict, by_ref: dict, by_aci: dict, have: Counter, counts: Counter,
                    legacy: dict | None = None, textless: dict | None = None, better: list | None = None) -> list:
    """What Signal Desktop holds beyond what is already here: its contacts, chats and groups (the
    same thread when there is one) and the messages not yet here, returned as rows to insert. A
    message counts as one already here when `have` holds its mark (thread, second, direction,
    sender) as many times as it came. `legacy` holds group threads an older import left without a
    reference (thread -> its messages); a group found among them takes over that thread and its
    reference. `textless` holds, by mark, the messages without text already here (`[id, kind, has
    length, has audio]`): one of them the Desktop copy now names better (an "other item" that is a
    photo or a voice message, a voice message whose length or audio it brings) goes into `better`
    as `(id, kind, attachments, voice data)`. The file is the relay's own small format (relay/mac_relay.py),
    never the app's database: no keys, no sessions."""

    # The backup keys its ACIs as bytes; here they are text, as Signal Desktop writes them.
    by_aci = {(str(uuid.UUID(bytes=k)) if isinstance(k, bytes) else k): v for k, v in by_aci.items()}
    src = db.read_only(path)
    try:
        meta = dict(src.execute("SELECT key, value FROM meta"))
        if meta.get("format") != SIGNAL_DESKTOP_FORMAT:
            raise ValueError("formato desconhecido")
        conv_thread: dict[str, int] = {}
        partner_of: dict[str, int] = {}
        for conv_id, aci, e164, name, profile in src.execute(
                "SELECT conv_id, aci, e164, name, profile_name FROM contacts"):
            aci = (aci or "").lower() or None
            identities = [("signal", aci, "", "")] if aci else []
            phone = normalize_phone(e164) if e164 else None
            if phone:
                identities.append(("phone", phone, "signal", e164))
            if not identities:
                continue
            known = by_aci.get(aci) if aci else None
            if known is None:
                db.add_card(con, "signal", "signal", identities, name=name or profile or "", nickname=profile or "")
                known = db.identity_id(con, *identities[0][:2])
                counts["contatos"] += 1
                counts["contatos com telefone"] += phone is not None
                if aci:
                    by_aci[aci] = known
            partner_of[conv_id] = known
        for conv_id, iid in partner_of.items():
            thread = private.get(iid)
            if thread is None:
                thread = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('signal', ?, NULL, 0)",
                                     (conv_id,)).lastrowid
                con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))
                private[iid] = thread
            conv_thread[conv_id] = thread
        membership = set(con.execute("SELECT thread_id, identity_id FROM chat_members WHERE thread_id IN"
                               " (SELECT id FROM chat_threads WHERE source = 'signal')"))
        for conv_id, ref, title, members in src.execute("SELECT conv_id, ref, title, members FROM groups"):
            thread = by_ref.get(ref) if ref else None
            if thread is None and ref and legacy and (thread := _legacy_group(src, conv_id, legacy)) is not None:
                del legacy[thread]
                con.execute("UPDATE chat_threads SET ext_id = ? WHERE id = ?", (ref, thread))
                by_ref[ref] = thread
                counts["grupos reconhecidos"] += 1
            if thread is None:
                thread = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('signal', ?, ?, 1)",
                                     (ref or conv_id, title)).lastrowid
                if ref:
                    by_ref[ref] = thread
            elif title:
                con.execute("UPDATE chat_threads SET title = ? WHERE id = ?", (title, thread))  # the current name
            conv_thread[conv_id] = thread
            for aci in json.loads(members or "[]"):
                iid = by_aci.get((aci or "").lower())
                if iid is not None and (thread, iid) not in membership:
                    membership.add((thread, iid))
                    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))
        msg_cols = {r[1] for r in src.execute("PRAGMA table_info(messages)")}
        sel_att = "attachments" if "attachments" in msg_cols else ("json" if "json" in msg_cols else "NULL")
        sel_sec = "seconds" if "seconds" in msg_cols else ("duration_seconds" if "duration_seconds" in msg_cols else "NULL")
        sel_vpath = "voice_path" if "voice_path" in msg_cols else ("file" if "file" in msg_cols else "NULL")
        base_dir = path.parent
        rows = []
        for conv_id, sent_at, from_me, author, kind, text, n_att, n_reactions, raw_att, raw_sec, raw_vpath in src.execute(
                f"SELECT conv_id, sent_at, from_me, author_aci, kind, text, n_att, n_reactions,"
                f" {sel_att}, {sel_sec}, {sel_vpath} FROM messages"):
            thread = conv_thread.get(conv_id)
            if thread is None or not sent_at:
                continue
            from_me = int(bool(from_me))
            sender = None if from_me else (by_aci.get((author or "").lower()) or partner_of.get(conv_id))
            eff_kind = kind or "other"
            eff_text = text or None
            eff_n_att = int(n_att or 0)
            vmeta = None

            att_list: list[dict] = []
            if isinstance(raw_att, str) and raw_att.strip():
                try:
                    loaded_att = json.loads(raw_att)
                    if isinstance(loaded_att, dict) and isinstance(loaded_att.get("attachments"), list):
                        att_list = [a for a in loaded_att["attachments"] if isinstance(a, dict)]
                    elif isinstance(loaded_att, list):
                        att_list = [a for a in loaded_att if isinstance(a, dict)]
                except ValueError:
                    att_list = []

            voice_att = next((a for a in att_list if _is_signal_voice_attachment(a)), None)
            if not eff_text and (eff_kind == "voice" or voice_att is not None):
                eff_kind = "voice"
                eff_n_att = max(eff_n_att, 1)
                secs = voice.clean_seconds(raw_sec)
                if secs is None and voice_att is not None:
                    secs = _signal_attachment_seconds(voice_att)
                stored_v = None
                if voice_att is not None:
                    stored_v = _store_signal_desktop_audio(base_dir, voice_att)
                elif isinstance(raw_vpath, str) and raw_vpath.strip():
                    stored_v = _store_signal_desktop_audio(
                        base_dir, {"contentType": "audio/ogg", "voiceNote": True, "path": raw_vpath}
                    )
                vmeta = (*stored_v, secs) if stored_v is not None else (None, None, None, None, secs)

            row = (thread, int(sent_at) // 1000, sender, from_me, eff_kind, eff_text,
                   eff_n_att, int(n_reactions or 0), vmeta)
            if have[_signal_mark(row)] > 0:
                have[_signal_mark(row)] -= 1
                counts["repetidas"] += 1
                if textless is not None and better is not None and eff_text is None:
                    found = _signal_named_better(textless.get(_signal_mark(row)), eff_kind, vmeta)
                    if found is not None:
                        better.append((found, eff_kind, eff_n_att, vmeta))
                        counts["melhoradas"] += 1
                continue
            rows.append(row)
            counts["desktop"] += 1
            counts["suas" if from_me else "recebidas"] += 1
        return rows
    finally:
        src.close()


# --- WhatsApp (iPhone ChatStorage.sqlite) ----------------------------------------

APPLE_EPOCH = 978307200  # Core Data timestamps count from 2001-01-01
# ZMESSAGETYPE values; anything not listed is kept as "other".
_WA_KINDS = {0: "text", 7: "text", 1: "media", 2: "media", 3: "voice", 8: "media", 11: "media",
             4: "contact", 14: "deleted", 15: "sticker"}
_WA_SYSTEM = (6, 10)  # group events and system notices: not interaction
_WA_CALL = 59  # a voice or video call; how it ended is in its media item's metadata


def _proto(buf: bytes) -> dict[int, list]:
    """A protobuf message without its schema -> field number -> values (ints for varints
    and fixed-size fields, bytes for length-delimited ones). ValueError if malformed."""
    fields: dict[int, list] = {}
    pos = 0

    def varint() -> int:
        nonlocal pos
        value = shift = 0
        while True:
            if pos >= len(buf) or shift > 63:
                raise ValueError("truncated varint")
            byte = buf[pos]
            pos += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value

    while pos < len(buf):
        key = varint()
        number, wire = key >> 3, key & 7
        if wire == 0:
            value = varint()
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            value, pos = int.from_bytes(buf[pos:pos + size], "little"), pos + size
        elif wire == 2:
            size = varint()
            value, pos = bytes(buf[pos:pos + size]), pos + size
        else:
            raise ValueError(f"wire type {wire}")
        if pos > len(buf) or not number:
            raise ValueError("truncated field")
        fields.setdefault(number, []).append(value)
    return fields


def _wa_call_kind(metadata: bytes | None) -> str:
    """A WhatsApp call -> 'call' when it connected, 'other' when it did not (missed, declined,
    silenced...), as for Telegram and Facebook. The media item's metadata holds the call in
    field 87.1, whose field 2 is the outcome (0, the default, = connected). A call whose
    metadata is missing or does not parse stays a call."""
    try:
        call = _proto(_proto(_proto(metadata)[87][0])[1][0])
        outcome = call.get(2, [0])[0]
    except (KeyError, IndexError, TypeError, ValueError):
        return "call"
    return "call" if outcome == 0 else "other"


def whatsapp_folders() -> list:
    """The WhatsApp databases to read, oldest first: the phone's copy (sources/whatsapp/) and
    the one the Mac relay keeps up to date (sources/relay/whatsapp/). Where both name someone,
    the newer copy's name wins; a message in both counts once."""
    return [f for f in (SOURCES / "whatsapp", SOURCES / "relay" / "whatsapp") if (f / "ChatStorage.sqlite").is_file()]


def _wa_take(index: dict, key: tuple, fits, near: int | None = None):
    """Remove and return the entry under `key` that `fits` (the closest in time to `near`, if
    given), or None."""
    entries = [e for e in index.get(key, ()) if fits(e)]
    if not entries:
        return None
    entry = min(entries, key=lambda e: abs(e[0] - near)) if near is not None else entries[0]
    index[key].remove(entry)
    return entry


def import_whatsapp(con) -> bool | None:
    from . import whatsapp_export

    region = _region()
    folders = whatsapp_folders()
    exports_dir = SOURCES / "whatsapp" / "exports"
    parsed_exports, any_corrupt_exports = whatsapp_export.read_exports_dir(exports_dir, default_region=region)
    if not folders and not parsed_exports:
        if any_corrupt_exports:
            print(t("WhatsApp: um arquivo exportado não pôde ser lido; mantendo o que já foi importado."))
            return None
        print(t("WhatsApp: nenhum ChatStorage.sqlite em sources/whatsapp/ (nem do sincronizador)"))
        return None

    export_owner_keys: set[str] | None = None
    if parsed_exports:
        export_owner_keys, _ = whatsapp_export.resolve_owner(
            [chat for _, chat in parsed_exports], default_region=region
        )
        if export_owner_keys is None:
            print(t(
                "WhatsApp: não foi possível identificar qual remetente é você nas conversas exportadas; "
                "confirme na tela ou em whatsapp_my_names."
            ))
            if not folders:
                return None

    srcs = [(f, db.read_only(f / "ChatStorage.sqlite")) for f in folders]
    try:
        db.clear_chats(con, "whatsapp")
        db.clear_cards(con, "whatsapp")

        # Address book as WhatsApp saw it: names, and which hidden id ("lid") is which phone.
        book: dict[str, str] = {}  # phone JID -> full name
        lid_phone: dict[str, str] = {}  # lid JID -> phone JID
        push: dict[str, str] = {}
        contact_folders = list(dict.fromkeys([*folders, SOURCES / "whatsapp", SOURCES / "relay" / "whatsapp"]))
        for folder in contact_folders:
            if (folder / "ContactsV2.sqlite").is_file():
                contacts = db.read_only(folder / "ContactsV2.sqlite")
                try:
                    for jid, lid, name, business in contacts.execute(
                        "SELECT ZWHATSAPPID, ZLID, ZFULLNAME, ZBUSINESSNAME FROM ZWAADDRESSBOOKCONTACT"
                    ):
                        if jid and jid.endswith("@s.whatsapp.net"):
                            book[jid] = (name or business or "").strip() or book.get(jid, "")
                            if lid:
                                lid_phone[lid] = jid
                finally:
                    contacts.close()
        for _folder, src in srcs:
            for jid, name in src.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME"):
                push[jid] = (name or "").strip() or push.get(jid, "")

        identity_of: dict[str, int | None] = {}
        n_cards = 0

        phone_lid = {phone: lid for lid, phone in lid_phone.items()}

        def identity(jid: str | None) -> int | None:
            """JID -> identity id, creating the person's card on first sight."""
            nonlocal n_cards
            if not jid:
                return None
            jid = lid_phone.get(jid, jid)  # prefer the phone number when the hidden id is known
            if jid in identity_of:
                return identity_of[jid]
            user, _, server = jid.partition("@")
            user = user.split(":")[0]
            identities = []
            if server == "s.whatsapp.net":
                phone = normalize_phone("+" + user)
                identities.append(("phone", phone, "whatsapp", "+" + user) if phone else ("whatsapp", user, "", ""))
                if jid in phone_lid:
                    identities.append(("whatsapp", "lid:" + phone_lid[jid].split("@")[0], "", ""))
            elif server == "lid":
                identities.append(("whatsapp", "lid:" + user, "", ""))
            if not identities:
                identity_of[jid] = None
                return None
            nickname = push.get(jid) or push.get(phone_lid.get(jid, ""), "")
            db.add_card(con, "whatsapp", "ChatStorage.sqlite", identities, name=book.get(jid, ""), nickname=nickname)
            n_cards += 1
            identity_of[jid] = db.identity_id(con, *identities[0][:2])
            return identity_of[jid]

        for jid in book:  # everyone in the address book, even without a conversation
            identity(jid)

        # Unique normalized full name in ContactsV2.sqlite -> phone JID (Rule 2 for text exports).
        book_by_key: defaultdict[str, list[str]] = defaultdict(list)
        for jid, full_name in book.items():
            if bkey := whatsapp_export.wa_key(full_name):
                book_by_key[bkey].append(jid)

        # One thread per conversation across the copies: a group by its JID, a chat by the person.
        thread_of: dict[tuple, tuple[int, int | None]] = {}
        group_title_of: dict[int, str] = {}
        members: set[tuple[int, int]] = set()
        rows = []
        # Messages the copies read so far hold, with how many times: by WhatsApp's own id (or, without
        # one, by what the message is), and by its text, because one message can carry one id in the
        # phone's copy and another in the Mac's, a second or two apart.
        earlier: Counter[tuple] = Counter()
        earlier_row_idx: dict[tuple, list[int]] = defaultdict(list)
        earlier_text: dict[tuple, list[tuple]] = defaultdict(list)  # (chat, side, kind, sender, text) -> [(ts, mark)]
        # Messages available to deduplicate exported chats (90 s window: Android exports drop seconds).
        earlier_export: dict[tuple, list[tuple[int, int | None]]] = defaultdict(list)
        # Rows that came from the placeholder that does not say what the media was: one of them may be
        # the same message another copy knows as a voice message.
        untyped_media_rows: set[int] = set()
        counts: Counter[str] = Counter()

        def _merge_voice_meta(old_meta, new_meta):
            if old_meta is None:
                return new_meta
            if new_meta is None:
                return old_meta
            o_sha, o_ext, o_mime, o_bytes, o_sec = old_meta
            n_sha, n_ext, n_mime, n_bytes, n_sec = new_meta
            sha, ext, mime, n_b = (o_sha, o_ext, o_mime, o_bytes) if o_sha else (n_sha, n_ext, n_mime, n_bytes)
            sec = o_sec if o_sec is not None else n_sec
            return (sha, ext, mime, n_b, sec)

        for _folder, src in srcs:
            this_copy: Counter[tuple] = Counter()
            this_copy_idx: dict[tuple, list[int]] = defaultdict(list)
            this_copy_text: dict[tuple, list[tuple]] = defaultdict(list)
            threads: dict[int, tuple[int, int | None]] = {}  # session pk -> (thread id, partner identity)
            for pk, jid, title in src.execute("SELECT Z_PK, ZCONTACTJID, ZPARTNERNAME FROM ZWACHATSESSION"):
                if not jid:
                    continue
                is_group = jid.endswith("@g.us")
                partner = None if is_group else identity(jid)
                if not is_group and partner is None:
                    continue  # status updates, broadcasts
                key = ("group", jid) if is_group else ("chat", partner)
                if key in thread_of:
                    if is_group and title:  # the newer copy has the group's current name
                        con.execute("UPDATE chat_threads SET title = ? WHERE id = ?", (title, thread_of[key][0]))
                        group_title_of[thread_of[key][0]] = title
                else:
                    cur = con.execute(
                        "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, ?, ?)",
                        (jid if is_group else None, title if is_group else None, int(is_group)),
                    )
                    thread_of[key] = (cur.lastrowid, partner)
                    if is_group and title:
                        group_title_of[cur.lastrowid] = title
                    if partner is not None:
                        members.add((cur.lastrowid, partner))
                threads[pk] = thread_of[key]
            for session, jid in src.execute("SELECT ZCHATSESSION, ZMEMBERJID FROM ZWAGROUPMEMBER"):
                if session in threads and (iid := identity(jid)) is not None:
                    members.add((threads[session][0], iid))

            src_tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            columns = {r[1] for r in src.execute("PRAGMA table_info(ZWAMESSAGE)")}
            has_media = "ZWAMEDIAITEM" in src_tables and "ZMEDIAITEM" in columns
            media_cols = {r[1] for r in src.execute("PRAGMA table_info(ZWAMEDIAITEM)")} if has_media else set()
            sel_meta = f"CASE WHEN m.ZMESSAGETYPE = {_WA_CALL} THEN mi.ZMETADATA END" if (has_media and "ZMETADATA" in media_cols) else "NULL"
            sel_dur = "CASE WHEN m.ZMESSAGETYPE = 3 THEN mi.ZMOVIEDURATION END" if (has_media and "ZMOVIEDURATION" in media_cols) else "NULL"
            sel_lpath = "CASE WHEN m.ZMESSAGETYPE = 3 THEN mi.ZMEDIALOCALPATH END" if (has_media and "ZMEDIALOCALPATH" in media_cols) else "NULL"
            voice_file_cache: dict[str, tuple[str, str, str, int] | None] = {}

            def _store_wa_local_voice(raw_lpath: str | None) -> tuple[str, str, str, int] | None:
                if not raw_lpath or not isinstance(raw_lpath, str):
                    return None
                if raw_lpath in voice_file_cache:
                    return voice_file_cache[raw_lpath]
                resolved = voice.resolve_wa_voice_file(_folder, raw_lpath)
                if resolved is None:
                    voice_file_cache[raw_lpath] = None
                    return None
                cand_path, _ = resolved
                stored = voice.try_store(cand_path, voice.ext_for(name=cand_path.name), sources_dir=SOURCES)
                voice_file_cache[raw_lpath] = stored
                return stored

            for session, date, from_me, mtype, text, author, metadata, stanza, duration, local_path in src.execute(
                f"""
                SELECT m.ZCHATSESSION, m.ZMESSAGEDATE, m.ZISFROMME, m.ZMESSAGETYPE, m.ZTEXT, gm.ZMEMBERJID,
                       {sel_meta},
                       {"m.ZSTANZAID" if "ZSTANZAID" in columns else "NULL"},
                       {sel_dur},
                       {sel_lpath}
                FROM ZWAMESSAGE m LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
                {"LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM" if has_media else ""}
                ORDER BY m.ZMESSAGEDATE
                """
            ):
                if session not in threads or mtype in _WA_SYSTEM:
                    continue
                thread, partner = threads[session]
                ts = int(date) + APPLE_EPOCH if date else None
                kind = _wa_call_kind(metadata) if mtype == _WA_CALL else _WA_KINDS.get(mtype, "other")
                vmeta = None
                if kind == "voice":
                    secs = voice.clean_seconds(duration)
                    stored_v = _store_wa_local_voice(local_path)
                    if stored_v is not None:
                        vmeta = (*stored_v, secs)
                    else:
                        vmeta = (None, None, None, None, secs)

                # The same message in an earlier copy: by WhatsApp's own id, or by what it is. Only
                # across copies, and as many times as it was there: two alike in one copy are two.
                mark = (thread, "id", stanza) if stanza else (thread, ts, bool(from_me), mtype, text)
                said = (thread, bool(from_me), mtype, author, text) if text and ts is not None else None
                if earlier[mark] > 0:
                    earlier[mark] -= 1
                    if earlier_row_idx.get(mark):
                        r_idx = earlier_row_idx[mark].pop(0)
                        if vmeta is not None:
                            prev = rows[r_idx]
                            rows[r_idx] = (*prev[:8], _merge_voice_meta(prev[8], vmeta))
                    if said:
                        _wa_take(earlier_text, said, lambda e: e[1] == mark)
                    counts["repetidas"] += 1
                    continue
                if said and (twin := _wa_take(earlier_text, said, lambda e: abs(e[0] - ts) <= 2, near=ts)) is not None:
                    earlier[twin[1]] -= 1   # the same message under another id: same chat, side, sender and text
                    counts["repetidas"] += 1
                    continue
                this_copy[mark] += 1
                if said:
                    this_copy_text[said].append((ts, mark))
                counts["ligações"] += kind == "call"
                sender = None if from_me else (partner if partner is not None else identity(author))
                row_idx = len(rows)
                this_copy_idx[mark].append(row_idx)
                rows.append((thread, ts, sender, int(bool(from_me)), kind, text or None,
                             int(kind in ("media", "voice")), 0, vmeta))
                if ts is not None:
                    earlier_export[(thread, bool(from_me), kind, text or "")].append((ts, row_idx))
                counts["suas" if from_me else "recebidas"] += 1
            earlier += this_copy
            for mk, idxs in this_copy_idx.items():
                earlier_row_idx[mk].extend(idxs)
            for said, entries in this_copy_text.items():
                earlier_text[said].extend(entries)

        # --- Per-conversation phone exports (sources/whatsapp/exports/) ----------------------
        n_exports_read = 0
        if parsed_exports and export_owner_keys is not None:
            groups_by_title: defaultdict[str, list[int]] = defaultdict(list)
            for tid, gtitle in group_title_of.items():
                if gtkey := whatsapp_export.wa_key(gtitle):
                    groups_by_title[gtkey].append(tid)

            export_phone_iid: dict[str, int] = {}
            export_name_iid: dict[str, int] = {}

            def export_sender_identity(raw_sender: str, source_file: str) -> int | None:
                """Sender in a WhatsApp chat export -> identity id, in strict order:
                1. Phone number written as the sender name (`+55 11 90000-0001`) -> `phone` identity.
                2. Normalized name matching a single contact in `ContactsV2.sqlite` (`book`) -> their phone identity.
                3. Otherwise -> `("whatsapp", "name:" + key)` with `name=` on the card (`~ Nickname` puts the
                   nickname in `nickname=` and leaves `name=` empty so self-chosen pushnames do not auto-merge).
                """
                nonlocal n_cards
                # 1. Phone number
                if (phone := whatsapp_export.is_phone_sender(raw_sender, region)) is not None:
                    jid_guess = phone.lstrip("+") + "@s.whatsapp.net"
                    if jid_guess in identity_of and identity_of[jid_guess] is not None:
                        return identity_of[jid_guess]
                    if phone in export_phone_iid:
                        return export_phone_iid[phone]
                    db.add_card(con, "whatsapp", source_file, [("phone", phone, "whatsapp", raw_sender)], name="")
                    n_cards += 1
                    iid = db.identity_id(con, "phone", phone)
                    export_phone_iid[phone] = iid
                    return iid

                cleaned, is_tilde = whatsapp_export.split_tilde(raw_sender)
                skey = whatsapp_export.wa_key(cleaned)
                if not skey:
                    return None

                # 2. Unique full-name match in ContactsV2.sqlite
                if not is_tilde and len(book_by_key.get(skey, ())) == 1:
                    return identity(book_by_key[skey][0])

                # 3. Name-only WhatsApp identity
                ident_val = "name:" + skey
                if ident_val in export_name_iid:
                    return export_name_iid[ident_val]
                db.add_card(
                    con,
                    "whatsapp",
                    source_file,
                    [("whatsapp", ident_val, "", "")],
                    name="" if is_tilde else cleaned,
                    nickname=cleaned if is_tilde else "",
                )
                n_cards += 1
                iid = db.identity_id(con, "whatsapp", ident_val)
                export_name_iid[ident_val] = iid
                return iid

            def _title_matches_sender(title_text: str, sender_text: str) -> bool:
                if whatsapp_export.wa_key(title_text) == whatsapp_export.wa_key(sender_text):
                    return True
                tp = whatsapp_export.is_phone_sender(title_text, region)
                sp = whatsapp_export.is_phone_sender(sender_text, region)
                return bool(tp and sp and tp == sp)

            for exp_path, chat in parsed_exports:
                n_exports_read += 1
                chat_title = chat.get("title")
                non_owners = [
                    s for s in chat["senders"]
                    if whatsapp_export.wa_key(s) not in export_owner_keys
                ]
                is_direct = (
                    len(non_owners) == 1
                    and (not chat_title or _title_matches_sender(chat_title, non_owners[0]))
                )
                if is_direct:
                    partner = export_sender_identity(non_owners[0], exp_path.name)
                    if partner is None:
                        continue
                    key = ("chat", partner)
                    if key in thread_of:
                        thread = thread_of[key][0]
                    else:
                        cur = con.execute(
                            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', NULL, NULL, 0)"
                        )
                        thread = cur.lastrowid
                        thread_of[key] = (thread, partner)
                        members.add((thread, partner))
                else:
                    partner = None
                    gtkey = whatsapp_export.wa_key(chat_title) if chat_title else ""
                    if gtkey and len(groups_by_title.get(gtkey, ())) == 1:
                        thread = groups_by_title[gtkey][0]
                    else:
                        cur = con.execute(
                            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, ?, 1)",
                            (None, chat_title or None),
                        )
                        thread = cur.lastrowid
                        if gtkey:
                            groups_by_title[gtkey].append(thread)
                    for s in non_owners:
                        if (iid := export_sender_identity(s, exp_path.name)) is not None:
                            members.add((thread, iid))

                voice_att_map = chat.get("voice_attachments") or {}
                untyped_here = chat.get("untyped_media") or ()
                exp_zip: zipfile.ZipFile | None = None
                zip_members_by_leaf: dict[str, zipfile.ZipInfo] = {}
                if voice_att_map and exp_path.is_file() and exp_path.suffix.lower() == ".zip":
                    try:
                        exp_zip = zipfile.ZipFile(exp_path)
                        for zinfo in exp_zip.infolist():
                            norm_z = zinfo.filename.replace("\\", "/")
                            if zinfo.filename.endswith("/") or norm_z.startswith("__MACOSX/"):
                                continue
                            zleaf = whatsapp_export.strip_bidi(norm_z.rsplit("/", 1)[-1]).strip()
                            if zleaf and not zleaf.startswith("._"):
                                zip_members_by_leaf.setdefault(zleaf, zinfo)
                    except (OSError, zipfile.BadZipFile):
                        exp_zip = None

                try:
                    this_export_seen: list[tuple[tuple, int, int]] = []
                    for msg_idx, (ts, raw_sender, kind, text) in enumerate(chat["messages"]):
                        from_me = whatsapp_export.wa_key(raw_sender) in export_owner_keys
                        vmeta = None
                        if kind == "voice":
                            vleaf = voice_att_map.get(msg_idx)
                            stored_v = None
                            if vleaf and exp_zip is not None and (zinfo := zip_members_by_leaf.get(vleaf)) is not None:
                                stored_v = voice.try_store_member(
                                    exp_zip, zinfo, voice.ext_for(name=vleaf), sources_dir=SOURCES
                                )
                            vmeta = (*stored_v, None) if stored_v is not None else (None, None, None, None, None)

                        ekey = (thread, bool(from_me), kind, text or "")
                        matched = _wa_take(earlier_export, ekey, lambda e: abs(e[0] - ts) <= 90, near=ts)
                        if matched is None and kind == "media" and msg_idx in untyped_here:
                            # "<Media omitted>" for a message another copy knows as a voice message.
                            matched = _wa_take(earlier_export, (thread, bool(from_me), "voice", ""),
                                               lambda e: abs(e[0] - ts) <= 90, near=ts)
                        elif matched is None and kind == "voice":
                            # A voice message an earlier export only knew as "<Media omitted>": that row
                            # becomes the voice message. A photo is never taken for it.
                            matched = _wa_take(earlier_export, (thread, bool(from_me), "media", ""),
                                               lambda e: abs(e[0] - ts) <= 90 and e[1] in untyped_media_rows,
                                               near=ts)
                            if matched is not None:
                                untyped_media_rows.discard(matched[1])
                                prev = rows[matched[1]]
                                rows[matched[1]] = (*prev[:4], "voice", None, 1, prev[7], prev[8])
                        if matched is not None:
                            if matched[1] is not None and vmeta is not None:
                                prev = rows[matched[1]]
                                rows[matched[1]] = (*prev[:8], _merge_voice_meta(prev[8], vmeta))
                            counts["repetidas_exports"] += 1
                            # It goes back once this export is read (not before: two equal lines of
                            # one export are two messages), so a third copy of the chat finds it too.
                            kept_kind = rows[matched[1]][4] if matched[1] is not None else kind
                            this_export_seen.append(
                                ((thread, bool(from_me), kept_kind, text or ""), matched[0], matched[1])
                            )
                            continue
                        sender_iid = (
                            None
                            if from_me
                            else (partner if partner is not None else export_sender_identity(raw_sender, exp_path.name))
                        )
                        row_idx = len(rows)
                        rows.append((thread, ts, sender_iid, int(from_me), kind, text,
                                     int(kind in ("media", "voice")), 0, vmeta))
                        if msg_idx in untyped_here:
                            untyped_media_rows.add(row_idx)
                        this_export_seen.append((ekey, ts, row_idx))
                        counts["suas" if from_me else "recebidas"] += 1
                    for ekey, ts, r_idx in this_export_seen:
                        earlier_export[ekey].append((ts, r_idx))
                finally:
                    if exp_zip is not None:
                        exp_zip.close()

        con.executemany("INSERT INTO chat_members VALUES (?, ?)", sorted(members))
        rows.sort(key=lambda r: (r[1] is None, r[1] or 0))
        voice.insert_chat_messages_with_media(con, rows)

        # Numbers the owner blocked, as the newest copy that keeps the list says. Only someone already
        # known (an identity from any source) is linked; a blocked stranger's hidden id would make
        # nobody, so no identity is created for it.
        blocks = None
        with_list = [(f, s) for f, s in srcs if "ZWABLACKLISTITEM" in
                     {r[0] for r in s.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}]
        if with_list:
            src = max(with_list, key=lambda fs: (fs[0] / "ChatStorage.sqlite").stat().st_mtime)[1]
            db.clear_social(con, "whatsapp")
            blocks = Counter()
            found = set()
            for (jid,) in src.execute("SELECT ZJID FROM ZWABLACKLISTITEM"):
                jid = lid_phone.get(jid or "", jid or "")
                user, _, server = jid.partition("@")
                user = user.split(":")[0]
                keys = []
                if server == "s.whatsapp.net":
                    phone = normalize_phone("+" + user)
                    keys += [("phone", phone)] if phone else [("whatsapp", user)]
                    if jid in phone_lid:
                        keys.append(("whatsapp", "lid:" + phone_lid[jid].split("@")[0]))
                elif server == "lid":
                    keys.append(("whatsapp", "lid:" + user))
                iid = next((row[0] for key in keys if (row := con.execute(
                    "SELECT id FROM identities WHERE kind = ? AND value = ?", key).fetchone())), None)
                blocks["ligados" if iid is not None else "sem ligação"] += 1
                if iid is not None:
                    found.add(iid)
            con.executemany("INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES (?, ?, ?, ?, ?)",
                            [("whatsapp", "block", None, iid, "out") for iid in sorted(found)])
        _done(con, "whatsapp")
    finally:
        for _folder, src in srcs:
            src.close()

    n_total_threads, n_groups = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(is_group), 0) FROM chat_threads WHERE source = 'whatsapp'"
    ).fetchone()
    wa_msg = t(
        "WhatsApp: {cards} contatos ({in_book} com nome na agenda), "
        "{direct} conversas individuais, {groups} grupos, "
        "{mine} mensagens suas e {received} recebidas, {calls} ligações.",
        cards=i18n.fmt_num(n_cards),
        in_book=i18n.fmt_num(len(book)),
        direct=i18n.fmt_num(n_total_threads - n_groups),
        groups=i18n.fmt_num(n_groups),
        mine=i18n.fmt_num(counts["suas"]),
        received=i18n.fmt_num(counts["recebidas"]),
        calls=i18n.fmt_num(counts["ligações"]),
    )
    if len(folders) > 1:
        wa_msg += " " + t(
            "{copies} cópias lidas; {repeated} mensagens estavam nas duas.",
            copies=len(folders),
            repeated=i18n.fmt_num(counts["repetidas"]),
        )
    if n_exports_read:
        wa_msg += " " + t(
            "{exports} conversas exportadas lidas ({repeated} mensagens repetidas descartadas).",
            exports=i18n.fmt_num(n_exports_read),
            repeated=i18n.fmt_num(counts["repetidas_exports"]),
        )
    print(wa_msg)
    if blocks is not None:
        print(t(
            "WhatsApp: {total} números bloqueados; {linked} ligados a alguém "
            "conhecido, {unlinked} sem ficha em nenhuma fonte ficaram de fora.",
            total=i18n.fmt_num(sum(blocks.values())),
            linked=i18n.fmt_num(blocks["ligados"]),
            unlinked=i18n.fmt_num(blocks["sem ligação"]),
        ))
    return True


# --- LinkedIn (data export zip) ---------------------------------------------------------


def _linkedin_slug(url: str | None) -> str | None:
    import re

    m = re.search(r"/in/([^/?#]+)", url or "")
    return m.group(1).strip().lower() if m else None


def _linkedin_rows(z, name: str) -> list[dict]:
    """LinkedIn CSVs may start with explanatory notes before the header row."""
    import csv
    import io

    try:
        text = z.read(name).decode("utf-8-sig", "replace")
    except KeyError:
        return []
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines)
                  if line.startswith(("First Name", '"CONVERSATION', "CONVERSATION"))), 0)
    return list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))


def import_linkedin(con) -> bool | None:
    import zipfile
    from collections import Counter, defaultdict
    from datetime import datetime, timezone

    # The newest download by date on disk: the names (Basic_/Complete_ prefixes, month-first
    # dates) do not sort by age.
    files = sorted((SOURCES / "linkedin").glob("*.zip"), key=lambda p: (p.stat().st_mtime, p.name))
    recent = SOURCES / "linkedin" / "recentes"
    has_recent = any((recent / name).is_file() for name in ("connections.jsonl", "messages.jsonl"))
    if not files and not has_recent:
        print(t("LinkedIn: nenhum zip em sources/linkedin/"))
        return None
    connections, messages, label = [], [], "recentes"
    if files:
        newest = files[-1]
        if len(files) > 1:  # export names hold no personal data
            print(t("LinkedIn: {n} zips em sources/linkedin/; lido só o mais recente, {name}.",
                    n=len(files), name=newest.name))
        try:  # all of it read before the first change, so the database is not held while reading
            with zipfile.ZipFile(newest) as z:
                connections = _linkedin_rows(z, "Connections.csv")
                messages = [r for r in _linkedin_rows(z, "messages.csv") if r.get("FOLDER") != "SPAM"]
        except (zipfile.BadZipFile, OSError):
            print(t("LinkedIn: o zip não abre (download incompleto?); mantendo o que já foi importado"))
            return None
        label = newest.name
    db.clear_chats(con, "linkedin")
    db.clear_cards(con, "linkedin")

    cards: dict[str, int] = {}  # slug -> identity id

    def person(slug: str, name: str = "", **fields) -> int:
        if slug not in cards:
            db.add_card(con, "linkedin", label, [("linkedin", slug, "", "")], name=name, **fields)
            cards[slug] = db.identity_id(con, "linkedin", slug)
        return cards[slug]

    n_email = 0
    for r in connections:
        slug = _linkedin_slug(r.get("URL"))
        if not slug:
            continue
        name = " ".join(x for x in (r.get("First Name", "").strip(), r.get("Last Name", "").strip()) if x)
        identities = [("linkedin", slug, "", "")]
        if email := _email(r.get("Email Address") or ""):
            identities.append(("email", email, "linkedin", r["Email Address"]))
            n_email += 1
        db.add_card(con, "linkedin", label, identities, name=name,
                    given=r.get("First Name", "").strip(), family=r.get("Last Name", "").strip(),
                    org=r.get("Company", "").strip(), title=r.get("Position", "").strip(),
                    note=f"Conexão no LinkedIn desde {r.get('Connected On', '').strip()}")
        cards[slug] = db.identity_id(con, "linkedin", slug)
    n_connections = len(cards)

    senders = Counter(_linkedin_slug(r.get("SENDER PROFILE URL")) for r in messages)
    senders.pop(None, None)
    owner = senders.most_common(1)[0][0] if senders else None
    by_thread: defaultdict[str, list[dict]] = defaultdict(list)
    for r in messages:
        by_thread[r["CONVERSATION ID"]].append(r)

    rows, n_threads, n_groups = [], 0, 0
    for conv, items in by_thread.items():
        members: dict[str, str] = {}
        for r in items:
            slug = _linkedin_slug(r.get("SENDER PROFILE URL"))
            if slug and slug != owner:
                members.setdefault(slug, (r.get("FROM") or "").strip())
            for url in (r.get("RECIPIENT PROFILE URLS") or "").split(","):
                if (slug := _linkedin_slug(url)) and slug != owner:
                    members.setdefault(slug, "")
        if not members:
            continue
        is_group = len(members) > 1
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('linkedin', ?, ?, ?)",
            (conv, (items[0].get("CONVERSATION TITLE") or None) if is_group else None, int(is_group)),
        )
        n_threads += 1
        n_groups += is_group
        ids = {slug: person(slug, name) for slug, name in members.items()}
        con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(cur.lastrowid, i) for i in ids.values()])
        for r in items:
            slug = _linkedin_slug(r.get("SENDER PROFILE URL"))
            try:
                ts = int(datetime.strptime(r["DATE"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
            except (KeyError, ValueError):
                ts = None
            text = (r.get("CONTENT") or "").strip() or None
            subject = (r.get("SUBJECT") or "").strip()
            if text and subject:
                text = f"{markers.subject(subject)} {text}"   # a protocol marker, never translated
            from_me = int(slug == owner)
            rows.append((cur.lastrowid, ts, None if from_me else ids.get(slug), from_me,
                         "text" if text else "other", text, int(bool(r.get("ATTACHMENTS"))), 0))
    recent_counts = _linkedin_recent(con, recent, cards, person, rows) if has_recent else None
    contact_counts = _linkedin_contact_info(con, recent, cards)
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    _done(con, "linkedin")
    mine = sum(r[3] for r in rows)
    n_threads, n_groups = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(is_group), 0) FROM chat_threads WHERE source = 'linkedin'").fetchone()
    li_msg = t(
        "LinkedIn: {connections} conexões ({with_email} com e-mail), {direct} conversas "
        "individuais, {groups} em grupo, {mine} mensagens suas e {received} recebidas.",
        connections=i18n.fmt_num(n_connections),
        with_email=i18n.fmt_num(n_email),
        direct=i18n.fmt_num(n_threads - n_groups),
        groups=i18n.fmt_num(n_groups),
        mine=i18n.fmt_num(mine),
        received=i18n.fmt_num(len(rows) - mine),
    )
    if recent_counts:
        li_msg += " " + t(
            "Das visitas de todo dia: {connections} conexões e {messages} "
            "mensagens a mais ({repeated} já estavam no export).",
            connections=i18n.fmt_num(recent_counts["conexões"]),
            messages=i18n.fmt_num(recent_counts["mensagens"]),
            repeated=i18n.fmt_num(recent_counts["repetidas"]),
        )
    if contact_counts["emails"]:
        li_msg += " " + t(
            "Da janela de contato dos perfis: {emails} e-mails de {profiles} conexões.",
            emails=i18n.fmt_num(contact_counts["emails"]),
            profiles=i18n.fmt_num(contact_counts["profiles"]),
        )
    print(li_msg)
    return True


def _linkedin_recent(con, folder, cards: dict, person, rows: list) -> Counter:
    """What a daily visit to LinkedIn saw since the export (sources/linkedin/recentes/): new
    connections (connections.jsonl: slug, name, headline, connected_on) and the last message of
    each recent conversation (messages.jsonl: conversation, group, title, members [{slug, name,
    headline}], from (a slug; null for the owner), from_me, at (ms), text). A connection the export
    has stays as the export says; a message the export has (the same conversation, direction and
    second, give or take one) counts once. The visits themselves are the owner's own tool."""
    counts: Counter[str] = Counter()
    for r in json_lines(folder / "connections.jsonl"):
        slug = r.get("slug")
        if not slug or slug in cards:
            continue
        person(slug, (r.get("name") or "").strip(), title=(r.get("headline") or "").strip(),
               note=f"Conexão no LinkedIn desde {r['connected_on']}" if r.get("connected_on") else "")
        counts["conexões"] += 1
    threads = {ext: tid for tid, ext in con.execute(
        "SELECT id, ext_id FROM chat_threads WHERE source = 'linkedin' AND ext_id IS NOT NULL")}
    members_of = set(con.execute(
        "SELECT thread_id, identity_id FROM chat_members WHERE thread_id IN (SELECT id FROM chat_threads WHERE source = 'linkedin')"))
    have = Counter((r[0], r[1], r[3]) for r in rows if r[1] is not None)
    for r in sorted(json_lines(folder / "messages.jsonl"), key=lambda r: r.get("at") or 0):
        conv, at = r.get("conversation"), r.get("at")
        members = [m for m in r.get("members") or [] if isinstance(m, dict) and m.get("slug")]
        if not conv or not isinstance(at, (int, float)) or not members:
            continue
        tid = threads.get(conv)
        if tid is None:
            is_group = bool(r.get("group")) or len(members) > 1
            tid = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('linkedin', ?, ?, ?)",
                              (conv, (r.get("title") or None) if is_group else None, int(is_group))).lastrowid
            threads[conv] = tid
        for m in members:
            iid = person(m["slug"], (m.get("name") or "").strip(), title=(m.get("headline") or "").strip())
            if (tid, iid) not in members_of:
                members_of.add((tid, iid))
                con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
        ts, from_me = int(at) // 1000, int(bool(r.get("from_me")))
        twin = next((k for k in ((tid, ts + d, from_me) for d in (0, -1, 1)) if have[k] > 0), None)
        if twin is not None:
            have[twin] -= 1
            counts["repetidas"] += 1
            continue
        sender = None if from_me else (cards.get(r.get("from")) if r.get("from") else None)
        if not from_me and sender is None and len(members) == 1:
            sender = cards.get(members[0]["slug"])
        text = (r.get("text") or "").strip() or None
        rows.append((tid, ts, sender, from_me, "text" if text else "other", text, 0, 0))
        counts["mensagens"] += 1
    return counts


# The `cards.source` of an entry that holds what a profile lists in its own contact window.
CONTACT_INFO_SOURCE = "contact_info"


def _linkedin_contact_info(con, folder, cards: dict) -> Counter:
    """The addresses and location a profile shows in its own contact window
    (sources/linkedin/recentes/contact_info.jsonl: slug, emails [...], optional location):
    what a connection chose to show, like the "Email Address" column of the export, which most
    people leave empty. A line may hold only `slug` and `location`, without `emails`. Only for a
    profile already known here. A desk or machine address (contato@, noreply@) says who nobody
    is and stays out. The visits themselves are the owner's own tool."""
    from . import identity, orgs

    counts: Counter[str] = Counter()
    by_slug: dict[str, dict[str, str]] = {}
    loc_by_slug: dict[str, str] = {}
    for r in json_lines(folder / "contact_info.jsonl"):
        slug = r.get("slug")
        slug = slug.strip().lower() if isinstance(slug, str) else ""
        if slug not in cards:
            continue
        for raw in r.get("emails") or []:
            email = _email(raw) if isinstance(raw, str) else None
            if email and not orgs.desk_address(email.split("@")[0]) and not identity.is_machine(email):
                by_slug.setdefault(slug, {}).setdefault(email, raw)
        loc = r.get("location")
        if isinstance(loc, str) and (loc_clean := " ".join(loc.split())):
            loc_by_slug[slug] = loc_clean
    for slug in dict.fromkeys([*by_slug, *loc_by_slug]):
        emails = by_slug.get(slug) or {}
        loc = loc_by_slug.get(slug)
        if not emails and not loc:
            continue
        db.add_card(
            con,
            "linkedin",
            CONTACT_INFO_SOURCE,
            [("linkedin", slug, "", ""), *(("email", email, "linkedin", raw) for email, raw in emails.items())],
            city=loc,
        )
        if emails:
            counts["profiles"] += 1
            counts["emails"] += len(emails)
        if loc:
            counts["locations"] += 1
    return counts


# --- Telegram (JSON export, zipped or unpacked) -----------------------------------------


def _telegram_result(folder) -> dict | None:
    files = sorted(folder.rglob("result.json")) if folder.is_dir() else []
    if files:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    for path in (sorted(folder.glob("*.zip"), reverse=True) if folder.is_dir() else ()):
        with zipfile.ZipFile(path) as z:
            inner = [n for n in z.namelist() if n.endswith("result.json") and not n.startswith("__MACOSX")]
            if inner:
                return json.loads(z.read(sorted(inner)[-1]))
    return None


def _telegram_open_export(folder):
    """Open the newest Telegram export (unpacked `result.json` or `.zip`) -> `(data, store_rel_fn, close_fn)`."""
    import posixpath

    files = sorted(folder.rglob("result.json")) if folder.is_dir() else []
    if files:
        result_path = files[-1]
        data = json.loads(result_path.read_text(encoding="utf-8"))
        base_dir = result_path.parent
        base_root = base_dir.resolve()

        def _store_from_dir(rel_path: str, ext: str) -> tuple[str, str, str, int] | None:
            clean = rel_path.strip().replace("\\", "/").lstrip("/")
            if not clean or "\x00" in clean:
                return None
            try:
                cand = (base_dir / clean).resolve()
                if base_root not in cand.parents or not cand.is_file():
                    return None
            except (OSError, ValueError):
                return None
            return voice.try_store(cand, ext, sources_dir=SOURCES)

        return data, _store_from_dir, lambda: None

    for path in (sorted(folder.glob("*.zip"), reverse=True) if folder.is_dir() else ()):
        z = zipfile.ZipFile(path)
        try:
            inner = [n for n in z.namelist() if n.endswith("result.json") and not n.startswith("__MACOSX")]
            if not inner:
                z.close()
                continue
            chosen = sorted(inner)[-1]
            data = json.loads(z.read(chosen))
            prefix = chosen[: -len("result.json")]
            by_norm = {
                info.filename.replace("\\", "/").lstrip("/"): info
                for info in z.infolist()
                if not info.filename.endswith("/") and not info.filename.startswith("__MACOSX/")
            }

            def _store_from_zip(rel_path: str, ext: str, _z=z, _prefix=prefix, _map=by_norm):
                clean = posixpath.normpath(rel_path.strip().replace("\\", "/")).lstrip("/")
                if not clean or clean == "." or clean.startswith("../") or "\x00" in clean:
                    return None
                cands = [f"{_prefix}{clean}", clean] if _prefix else [clean]
                for c in cands:
                    info = _map.get(c)
                    if info is not None:
                        return voice.try_store_member(_z, info, ext, sources_dir=SOURCES)
                return None

            return data, _store_from_zip, z.close
        except BaseException:
            z.close()
            raise
    return None, None, lambda: None


def _is_telegram_missing_file_marker(raw_file: object) -> bool:
    if not isinstance(raw_file, str):
        return True
    s = raw_file.strip()
    if not s:
        return True
    low = s.lower()
    return low.startswith("(file not included") or (s.startswith("(") and "not included" in low)


def _telegram_call(action: str) -> tuple[str, int | None] | None:
    """Service line -> (kind, from_me) for calls; None for anything else."""
    if "Call" not in action:
        return None
    if action.startswith(("Missed", "Canceled", "Declined")):
        return "other", None
    return "call", int(action.startswith("Outgoing"))


def _telegram_peer(value) -> str | None:
    """A sender or caller id as the apps write it -> the bare number. The native apps
    write an int (or its digits); Telegram Desktop writes "user<id>", while its
    personal_information.user_id stays a plain number."""
    if value is None or isinstance(value, bool):
        return None
    value = str(value).strip()
    return value.removeprefix("user") or None


def import_telegram(con) -> bool | None:
    region = _region()
    try:
        data, store_tg_file, close_tg = _telegram_open_export(SOURCES / "telegram")
    except (OSError, ValueError, zipfile.BadZipFile):
        print(t("Telegram: o export não abre (download incompleto?); mantendo o que já foi importado"))
        return None
    if data is None:
        print(t("Telegram: nenhum result.json (nem zip com ele) em sources/telegram/"))
        return None
    try:
        db.clear_chats(con, "telegram")
        db.clear_cards(con, "telegram")
        me = _telegram_peer(data.get("personal_information", {}).get("user_id"))

        def is_me(peer) -> bool:
            return me is not None and _telegram_peer(peer) == me

        # The contact list has phones but no Telegram ids; a chat has the id and the name the
        # owner saved, so the name is the bridge. In one's own address book a name saved twice
        # is almost always one person with two numbers, so the chat takes all of them. But a
        # name that two chats carry (two people, or a stranger's self-chosen name) bridges
        # neither: the card would join them unchecked; the name matching of `contacts people`,
        # with its vetoes and the review queue, decides instead.
        chat_names = Counter((chat.get("name") or "").strip() for chat in data.get("chats", {}).get("list", [])
                             if chat.get("type") == "personal_chat")
        phones_by_name: dict[str, set[str]] = {}
        n_contacts = 0
        for c in data.get("contacts", {}).get("list", []):
            name = " ".join(x for x in (c.get("first_name", "").strip(), c.get("last_name", "").strip()) if x)
            phone = normalize_phone(c.get("phone_number") or "", region)
            if not phone:
                continue
            n_contacts += 1
            db.add_card(con, "telegram", "contacts", [("phone", phone, "telegram", c["phone_number"])],
                        name=name, given=c.get("first_name", "").strip(), family=c.get("last_name", "").strip())
            if name:
                phones_by_name.setdefault(name, set()).add(phone)

        rows, counts = [], Counter()
        for chat in data.get("chats", {}).get("list", []):
            if chat.get("type") != "personal_chat" or not chat.get("messages"):
                continue
            name = (chat.get("name") or "").strip()
            if name == "Deleted Account":
                continue
            identities = [("telegram", str(chat["id"]), "", "")]
            phones = sorted(phones_by_name.get(name, ())) if chat_names[name] == 1 else []
            if 0 < len(phones) <= 3:
                identities += [("phone", phone, "telegram", "") for phone in phones]
                counts["com telefone"] += 1
            db.add_card(con, "telegram", "chats", identities, name=name)
            partner = db.identity_id(con, "telegram", str(chat["id"]))
            cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('telegram', ?, NULL, 0)",
                              (str(chat["id"]),))
            con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, partner))
            counts["conversas"] += 1
            for m in chat["messages"]:
                ts = int(m["date_unixtime"]) if m.get("date_unixtime") else None
                if m.get("type") == "service":
                    action = m.get("action") or ""
                    if action == "phone_call":  # Telegram Desktop: the caller in actor_id, how it ended
                        kind = "other" if m.get("discard_reason") in ("missed", "busy") else "call"
                        from_me = int(is_me(m.get("actor_id")))
                    else:
                        call = _telegram_call(action)
                        if call is None:
                            continue  # "joined Telegram", auto-delete settings
                        kind, from_me = call
                        from_me = 0 if from_me is None else from_me
                    rows.append((cur.lastrowid, ts, None if from_me else partner, from_me, kind, None, 0, 0, None))
                    counts["ligações"] += kind == "call"
                    continue
                from_me = int(is_me(m.get("from_id")))
                text = m.get("text")
                if isinstance(text, list):  # official Desktop export: list of strings and entities
                    text = "".join(x if isinstance(x, str) else x.get("text", "") for x in text)
                text = (text or "").strip() or None
                vmeta = None
                if m.get("media_type") == "voice_message" and not text:
                    kind = "voice"
                    secs = voice.clean_seconds(m.get("duration_seconds"))
                    raw_file = m.get("file")
                    stored_v = None
                    if not _is_telegram_missing_file_marker(raw_file) and store_tg_file is not None:
                        ext = voice.ext_for(name=str(raw_file), mime=str(m.get("mime_type") or ""))
                        if ext is not None:
                            stored_v = store_tg_file(str(raw_file), ext)
                    vmeta = (*stored_v, secs) if stored_v is not None else (None, None, None, None, secs)
                else:
                    kind = "text" if text else "media"
                rows.append((cur.lastrowid, ts, None if from_me else partner, from_me, kind, text,
                             int(kind in ("media", "voice")), len(m.get("reactions") or []), vmeta))
                counts["suas" if from_me else "recebidas"] += 1
        voice.insert_chat_messages_with_media(con, rows)
        _done(con, "telegram")
    finally:
        close_tg()
    print(t(
        "Telegram: {contacts} contatos com telefone, {direct} conversas individuais "
        "({with_phone} ligadas a um telefone pelo nome), {mine} mensagens suas, "
        "{received} recebidas e {calls} ligações.",
        contacts=i18n.fmt_num(n_contacts),
        direct=i18n.fmt_num(counts["conversas"]),
        with_phone=i18n.fmt_num(counts["com telefone"]),
        mine=i18n.fmt_num(counts["suas"]),
        received=i18n.fmt_num(counts["recebidas"]),
        calls=i18n.fmt_num(counts["ligações"]),
    ))
    if counts["recebidas"] and not counts["suas"]:
        print(t("Telegram: aviso: nenhuma mensagem foi reconhecida como sua; o formato do export mudou?"))
    return True


SOURCE_NAMES = {"agenda": N_("Agenda"), "signal": "Signal", "whatsapp": "WhatsApp", "linkedin": "LinkedIn",
                "telegram": "Telegram", "facebook": "Facebook", "instagram": "Instagram", "twitter": "Twitter",
                "icq": "ICQ"}


def import_all(force: bool = False) -> None:
    """Every source in turn. One that fails (a corrupt export, a zip still copying) keeps
    what it had and does not stop the others; `contacts import` then exits with an error.
    One made from exactly the same files and settings as last time keeps its rows, unless `force`."""
    global _IN_IMPORT_ALL
    from .sources_facebook import import_facebook
    from .sources_icq import import_icq
    from .sources_instagram import import_instagram
    from .sources_twitter import import_twitter

    con = db.connect()
    failed = []
    _IN_IMPORT_ALL = True
    try:
        for origin, importer in (("agenda", import_agenda), ("signal", import_signal), ("whatsapp", import_whatsapp),
                                 ("linkedin", import_linkedin), ("telegram", import_telegram),
                                 ("facebook", import_facebook), ("instagram", import_instagram),
                                 ("twitter", import_twitter), ("icq", import_icq)):
            source_label = t(SOURCE_NAMES[origin]) if origin == "agenda" else SOURCE_NAMES[origin]
            try:
                mark = _inputs_mark(con, origin)
                if (not force and mark is not None and db.get_meta(con, _MARK + origin) == mark
                        and _audio_is_there(con, origin)):
                    _stamp(con, origin)
                    print(t("{source}: nada mudou desde a última importação; mantido como está.", source=source_label))
                    continue
                unsaved = voice.unsaved_files()
                done = importer(con)  # rebuilds, stamps imported_at and commits, or leaves its rows alone
                if done is not None and mark is not None and voice.unsaved_files() == unsaved:
                    db.set_meta(con, _MARK + origin, mark)
                    con.commit()
            except Exception as exc:
                con.rollback()  # whatever it had started: its previous rows stay
                # the error type only: a parse error's message can quote names or text from the export
                print(t("{source}: falhou ({error}); mantendo o que já foi importado",
                        source=source_label, error=type(exc).__name__))
                failed.append(origin)
    finally:
        _IN_IMPORT_ALL = False
    from . import text_index
    from .photos import import_photos

    import_photos(con, SOURCES)  # people's photos, from the sources just read
    text_index.sync(con)
    con.close()
    if failed:
        raise SystemExit(t("Importação: {n} fonte(s) falharam: {sources}",
                           n=len(failed), sources=", ".join(failed)))
