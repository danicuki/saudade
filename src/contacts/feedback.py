"""The owner's feedback on what the system shows, so its quality can be measured.

Two tables, both the owner's own word and kept apart from everything recomputable:

- `owner_feedback(uid, area, ref, verdict, ts)`: his verdict ('ok' or 'errado') on one
  item of one person's dossier (a fact, a topic, the story) or of a campaign suggestion.
  `ref` is a short hash of the item (field|source|value for a fact, the label for a topic,
  the text for a story), so the table holds no personal values. A story rewritten or a
  fact that changed gets a new ref and is judged afresh; a topic keeps its verdict across
  refits as long as its label stays (cluster ids are renumbered by every refit). A fact
  marked 'errado' leaves the dossier (dossier.facts). Keyed by the person's stable uid;
  verdicts kept under a uid a merge absorbed still count (uid_alias).
- `system_feedback(id, ts, screen, uid, kind, text, status)`: what he wrote with the
  "Comentar" button on any screen. These are his own words, meant to be read by him and
  by the assistant when he asks (`contacts feedback`).

`contacts feedback --stats` and GET /api/feedback/stats give counts only.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from datetime import datetime

from . import db

AREAS = ("fact", "topic", "story", "suggestion")
VERDICTS = ("ok", "errado")
KINDS = ("erro", "ideia", "dado errado", "outro")
STATUSES = ("novo", "visto", "resolvido")
MAX_TEXT = 4000

SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_feedback (
    uid TEXT NOT NULL,            -- the person (people.uid, stable across rebuilds)
    area TEXT NOT NULL,           -- fact | topic | story | suggestion
    ref TEXT NOT NULL,            -- short hash of the item: never the value itself
    verdict TEXT NOT NULL,        -- ok | errado
    ts INTEGER NOT NULL,
    PRIMARY KEY (uid, area, ref)
);
CREATE TABLE IF NOT EXISTS system_feedback (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    screen TEXT,                  -- the screen he was on (home, people, review...)
    uid TEXT,                     -- the person on screen, when there was one
    kind TEXT NOT NULL,           -- erro | ideia | dado errado | outro
    text TEXT NOT NULL,           -- his own words
    status TEXT NOT NULL DEFAULT 'novo'   -- novo | visto | resolvido
);
"""

AREA_PT = {"fact": "fatos", "topic": "temas", "story": "histórias", "suggestion": "sugestões de campanha"}
SCREEN_PT = {"home": "início", "people": "pessoas", "person": "dossiê", "messages": "mensagens", "map": "mapa",
             "review": "revisar", "share": "divulgar", "sources": "fontes"}


def ensure_schema(con) -> None:
    db.ddl(con, SCHEMA)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


# --- what an item is, without its value ------------------------------------------------


def ref(*parts) -> str:
    return hashlib.sha256("|".join(str(p or "") for p in parts).encode()).hexdigest()[:16]


def fact_ref(fact: dict) -> str:
    return ref(fact.get("field"), fact.get("source"), fact.get("value"))


def topic_ref(label: str) -> str:
    return ref("topic", label)


def story_ref(text: str) -> str:
    return ref("story", text)


def is_ref(value) -> bool:
    return isinstance(value, str) and len(value) == 16 and all(c in "0123456789abcdef" for c in value)


# --- verdicts on items ------------------------------------------------------------------


def _uids(con, uid: str) -> list[str]:
    """The uid and every older uid a merge folded into it (their verdicts are this person's)."""
    out = [uid]
    if _has(con, "uid_alias"):
        out += [r[0] for r in con.execute("SELECT old_uid FROM uid_alias WHERE uid = ? AND old_uid != ?", (uid, uid))]
    return out


def verdicts(con, uid: str, area: str | None = None) -> dict[str, str]:
    """{ref: verdict} the owner gave on this person's items (of one area, or all)."""
    if not uid or not _has(con, "owner_feedback"):
        return {}
    uids = _uids(con, uid)
    rows = con.execute(
        f"SELECT ref, verdict FROM owner_feedback WHERE uid IN ({','.join('?' * len(uids))})"
        + (" AND area = ?" if area else "") + " ORDER BY ts",
        (*uids, *([area] if area else [])),
    ).fetchall()
    return dict(rows)   # the newest wins


def set_verdict(con, uid: str, area: str, item_ref: str, verdict: str | None) -> None:
    """Record (or with None take back) the owner's verdict on one item of a person."""
    if area not in AREAS:
        raise ValueError(f"área inválida: {area}")
    if verdict is not None and verdict not in VERDICTS:
        raise ValueError(f"veredito inválido: {verdict}")
    if not is_ref(item_ref):
        raise ValueError("referência inválida")
    ensure_schema(con)
    uids = _uids(con, uid)
    con.execute(f"DELETE FROM owner_feedback WHERE area = ? AND ref = ? AND uid IN ({','.join('?' * len(uids))})",
                (area, item_ref, *uids))
    if verdict is not None:
        con.execute("INSERT INTO owner_feedback(uid, area, ref, verdict, ts) VALUES (?, ?, ?, ?, ?)",
                    (uid, area, item_ref, verdict, int(time.time())))
    con.commit()


# --- comments ---------------------------------------------------------------------------


def add_comment(con, kind: str, text: str, screen: str | None = None, uid: str | None = None) -> int:
    if kind not in KINDS:
        raise ValueError(f"tipo inválido: {kind}")
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT:
        raise ValueError("escreva o comentário (até 4.000 caracteres)")
    ensure_schema(con)
    cur = con.execute("INSERT INTO system_feedback(ts, screen, uid, kind, text) VALUES (?, ?, ?, ?, ?)",
                      (int(time.time()), (screen or None), (uid or None), kind, text))
    con.commit()
    return cur.lastrowid


def comments(con, status: str | None = None, limit: int = 200) -> list[dict]:
    if not _has(con, "system_feedback"):
        return []
    rows = con.execute(
        "SELECT id, ts, screen, uid, kind, text, status FROM system_feedback"
        + (" WHERE status = ?" if status else "") + " ORDER BY id DESC LIMIT ?",
        (*([status] if status else []), limit),
    ).fetchall()
    return [dict(zip(("id", "ts", "screen", "uid", "kind", "text", "status"), r)) for r in rows]


def set_comment_status(con, comment_id: int, status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"estado inválido: {status}. Opções: {', '.join(STATUSES)}")
    ensure_schema(con)
    if con.execute("UPDATE system_feedback SET status = ? WHERE id = ?", (status, comment_id)).rowcount == 0:
        raise KeyError(comment_id)
    con.commit()


# --- counts only ------------------------------------------------------------------------


def decisions(con) -> dict:
    """How many decisions the owner made: pairs he joined or kept apart, and the people whose
    roles he named, split by whether he confirmed the model's guess or changed it."""
    from . import tags

    out = {"merges_confirmed": 0, "merges_rejected": 0, "roles_confirmed": 0, "roles_changed": 0}
    if _has(con, "link_decisions"):
        out["merges_confirmed"], out["merges_rejected"] = con.execute(
            "SELECT COALESCE(SUM(same = 1), 0), COALESCE(SUM(same = 0), 0) FROM link_decisions WHERE a != b").fetchone()
    if not (_has(con, "profile_overrides") and _has(con, "people")):
        return out
    pids = [r[0] for r in con.execute(
        "SELECT DISTINCT pi.person_id FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
        " JOIN people p ON p.id = pi.person_id AND p.is_me = 0 WHERE o.roles IS NOT NULL OR o.relation IS NOT NULL")]
    for pid in pids:
        told = tags.owner_said(con, pid)
        if not told or not told["roles"]:
            continue
        said = {t: ("atual" if t == "familia" or w != "passado" else "passado")
                for t, w in told["roles"].items() if t != "desconhecido"}
        guessed = {t: ("atual" if t == "familia" or (pc or 0) >= 0.5 else "passado")
                   for t, p, pc in tags.model_tags(con, pid) if p >= 0.5}
        out["roles_confirmed" if said == guessed else "roles_changed"] += 1
    return out


def stats(con) -> dict:
    """Counts only: verdicts per area, comments per kind and status, the owner's decisions."""
    items = {area: dict.fromkeys(VERDICTS, 0) for area in AREAS}
    by_kind, by_status = dict.fromkeys(KINDS, 0), dict.fromkeys(STATUSES, 0)
    if _has(con, "owner_feedback"):
        for area, verdict, n in con.execute("SELECT area, verdict, COUNT(*) FROM owner_feedback GROUP BY 1, 2"):
            items.setdefault(area, dict.fromkeys(VERDICTS, 0))[verdict] = n
    if _has(con, "system_feedback"):
        for kind, n in con.execute("SELECT kind, COUNT(*) FROM system_feedback GROUP BY 1"):
            by_kind[kind] = n
        for status, n in con.execute("SELECT status, COUNT(*) FROM system_feedback GROUP BY 1"):
            by_status[status] = n
    return {"items": items, "comments": {"total": sum(by_kind.values()), "by_kind": by_kind, "by_status": by_status},
            "decisions": decisions(con)}


# --- command line -----------------------------------------------------------------------


def register(sub) -> list[str]:
    p = sub.add_parser("feedback", help="lista os seus comentários feitos na interface (com --stats: só contagens)")
    p.add_argument("--stats", action="store_true", help="só números: marcas certo/errado, comentários, suas decisões")
    p.add_argument("--status", choices=STATUSES, default=None, help="só os comentários neste estado")
    p.add_argument("--set-status", nargs=2, metavar=("ID", "ESTADO"), default=None,
                   help="muda o estado de um comentário: novo, visto ou resolvido")
    p.add_argument("-n", type=int, default=50, help="quantos comentários, os mais novos primeiro (padrão: 50)")
    return ["feedback"]


def _when(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def print_stats(s: dict) -> None:
    print("Suas marcas por item (certo / errado):")
    for area, counts in s["items"].items():
        print(f"  {AREA_PT.get(area, area)}: {counts.get('ok', 0):,} certos, {counts.get('errado', 0):,} errados")
    c = s["comments"]
    kinds = ", ".join(f"{k} {n:,}" for k, n in c["by_kind"].items() if n) or "nenhum"
    states = ", ".join(f"{k} {n:,}" for k, n in c["by_status"].items() if n) or "nenhum"
    print(f"Comentários: {c['total']:,} (por tipo: {kinds}; por estado: {states})")
    d = s["decisions"]
    print(f"Suas decisões: {d['merges_confirmed']:,} pares de identidades juntados e {d['merges_rejected']:,} separados;"
          f" papéis: de {d['roles_confirmed']:,} pessoas você confirmou o palpite do modelo,"
          f" de {d['roles_changed']:,} você mudou")


def print_comments(items: list[dict]) -> None:
    """His own words, as he wrote them (for him, or for the assistant when he asks)."""
    if not items:
        print("Nenhum comentário. Use o botão Comentar na interface (contacts web).")
        return
    for c in items:
        where = SCREEN_PT.get(c["screen"], c["screen"] or "?")
        who = f" · pessoa {c['uid']}" if c["uid"] else ""
        print(f"#{c['id']}  {_when(c['ts'])}  [{c['kind']} · {c['status']}]  tela: {where}{who}")
        for line in c["text"].splitlines() or [""]:
            print(f"    {line}")


def run(args) -> None:
    con = db.connect()
    try:
        if getattr(args, "set_status", None):
            raw_id, status = args.set_status
            try:
                set_comment_status(con, int(raw_id), status)
            except (ValueError, KeyError) as exc:
                raise SystemExit(f"Não deu: {exc}" if isinstance(exc, ValueError) else f"Comentário #{raw_id} não existe.")
            print(f"Comentário #{raw_id}: {status}.")
        elif args.stats:
            print_stats(stats(con))
        else:
            print_comments(comments(con, args.status, max(1, args.n)))
    finally:
        con.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m contacts.feedback")
    register(parser.add_subparsers(dest="cmd"))
    argv = sys.argv[1:]
    args = parser.parse_args(argv if argv[:1] == ["feedback"] else ["feedback", *argv])
    run(args)
