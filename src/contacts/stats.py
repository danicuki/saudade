"""Aggregate-only report: counts and histograms, never names, addresses,
subjects or message text. Safe to paste anywhere."""

from __future__ import annotations

from . import closeness, db, kinds
from .identity import MINE


def _one(con, sql: str, *args) -> int:
    return con.execute(sql, args).fetchone()[0] or 0


def _table(rows, headers) -> None:
    rows = [[f"{v:,}" if isinstance(v, int) else str(v) for v in row] for row in rows]
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    print("  " + "  ".join(h.rjust(w) for h, w in zip(headers, widths)))
    for row in rows:
        print("  " + "  ".join(v.rjust(w) for v, w in zip(row, widths)))


PEOPLE = "s.is_machine = 0 AND s.n_out_small >= 1 AND s.n_in_personal >= 1"
ERA = """CASE WHEN {col} < 946684800 THEN '1998-1999' WHEN {col} < 1104537600 THEN '2000-2004'
              WHEN {col} < 1262304000 THEN '2005-2009' WHEN {col} < 1420070400 THEN '2010-2014'
              WHEN {col} < 1577836800 THEN '2015-2019' ELSE '2020-2026' END"""


def summary(con) -> None:
    """One screen with everything: sources, ways of reaching people, people."""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    print("RESUMO GERAL")
    print("  mensagens por fonte:")
    print(f"    e-mail (Gmail): {_one(con, 'SELECT COUNT(*) FROM messages'):,}")
    for source, n, first, last in con.execute(
        "SELECT t.source, COUNT(*), strftime('%Y', MIN(m.ts), 'unixepoch'), strftime('%Y', MAX(m.ts), 'unixepoch')"
        " FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id GROUP BY t.source ORDER BY 2 DESC"
    ):
        print(f"    {source}: {n:,} ({first}-{last})")
    print("  formas de contato distintas:")
    all_emails = _one(con, "SELECT COUNT(*) FROM (SELECT email FROM addresses UNION"
                           " SELECT value FROM identities WHERE kind = 'email')")
    print(f"    endereços de e-mail (todas as fontes): {all_emails:,}")
    for kind, n in con.execute("SELECT kind, COUNT(*) FROM identities WHERE kind != 'email' GROUP BY kind ORDER BY 2 DESC"):
        print(f"    {kind}: {n:,}")
    print("  pessoas (empresas e listas à parte):")
    layers = kinds.layers(con)
    print(f"    pessoas: {layers['pessoas']:,}")
    for key, label, _hint in kinds.LAYERS:
        print(f"      {label}: {layers[key]:,}")
    print(f"    empresas e serviços (fora das pessoas): {layers['empresas']:,}")
    print(f"    listas de e-mail (fora das pessoas): {layers['listas']:,}")
    if "closeness" in tables:
        close_band, present_band, _ = closeness.thresholds()
        circles = closeness.circles_sql()
        print(f"    no ranking de proximidade (sem empresas e avisos): {_one(con, 'SELECT COUNT(*) FROM closeness'):,}")
        for label, circle in ((f"próximos hoje ({close_band}+)", "proximos"), (f"presentes ({present_band}-{close_band - 1})", "presentes"),
                              ("já foram próximos, hoje não", "passado"), ("distantes (contato leve)", "distantes")):
            print(f"      {label}: {_one(con, f'SELECT COUNT(*) FROM closeness c WHERE {circles[circle]}'):,}")
        print(f"      com e-mail conhecido: "
              f"{_one(con, 'SELECT COUNT(*) FROM closeness c JOIN people p ON p.id = c.person_id WHERE p.n_emails >= 1'):,}")
        print(f"      com telefone conhecido: "
              f"{_one(con, 'SELECT COUNT(*) FROM closeness c JOIN people p ON p.id = c.person_id WHERE p.n_phones >= 1'):,}")
    if "profile_overrides" in tables:
        print(f"    marcadas por você: {_one(con, 'SELECT COUNT(*) FROM profile_overrides'):,}")
    print()


def report() -> None:
    con = db.connect()
    summary(con)

    print("MENSAGENS")
    total = _one(con, "SELECT COUNT(*) FROM messages")
    print(f"  total: {total:,}   com erro de leitura: {_one(con, 'SELECT COUNT(*) FROM messages WHERE parse_error IS NOT NULL'):,}")
    print(f"  sem corpo de texto: {_one(con, "SELECT COUNT(*) FROM messages WHERE body_kind = 'none'"):,}")
    for label, cond in (
        ("escritas por você", "from_me = 1 AND is_draft = 0 AND is_spam = 0"),
        ("recebidas de pessoas (sem cara de lista/automática)", "from_me = 0 AND is_bulk = 0 AND is_spam = 0"),
        ("recebidas de listas, newsletters e robôs", "from_me = 0 AND is_bulk = 1 AND is_spam = 0"),
        ("spam", "is_spam = 1"),
        ("chats (Google Talk/Hangouts)", "is_chat = 1"),
        ("rascunhos", "is_draft = 1"),
    ):
        print(f"  {label}: {_one(con, f'SELECT COUNT(*) FROM message_flags WHERE {cond}'):,}")

    print("\nMARCADORES")
    for kind, n_labels, n in con.execute(
        "SELECT COALESCE(kind, '(outros)'), COUNT(*), SUM(n) FROM label_kinds GROUP BY kind ORDER BY 3 DESC"
    ):
        print(f"  {kind}: {n_labels:,} marcador(es), {n:,} mensagens")

    print("\nPOR ANO")
    _table(
        con.execute(
            """
            SELECT strftime('%Y', m.ts, 'unixepoch') AS y,
                   COUNT(*),
                   SUM(f.from_me = 1 AND f.is_draft = 0 AND f.is_spam = 0),
                   SUM(f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0),
                   SUM(f.is_chat)
            FROM messages m JOIN message_flags f ON f.message_id = m.id
            GROUP BY y ORDER BY y
            """
        ).fetchall(),
        ("ano", "total", "suas", "de pessoas", "chats"),
    )

    print("\nENDEREÇOS (um endereço ainda não é uma pessoa: a mesma pessoa pode ter vários)")
    print(f"  distintos no arquivo: {_one(con, 'SELECT COUNT(*) FROM addresses'):,}")
    print(f"  seus: {_one(con, f'SELECT COUNT(*) FROM me WHERE {MINE}'):,}")
    print(f"  com cara de robô/lista: {_one(con, 'SELECT COUNT(*) FROM address_stats WHERE is_machine = 1'):,}")
    for label, cond in (
        ("que te escreveram (fora listas/robôs)", "s.is_machine = 0 AND s.n_in_personal >= 1"),
        ("para quem você escreveu", "s.is_machine = 0 AND s.n_out >= 1"),
        ("para quem você escreveu em grupo pequeno (até 5 destinatários)", "s.is_machine = 0 AND s.n_out_small >= 1"),
        ("para quem você escreveu a sós", "s.is_machine = 0 AND s.n_out_direct >= 1"),
        ("CONVERSA NOS DOIS SENTIDOS", PEOPLE),
    ):
        print(f"  {label}: {_one(con, f'SELECT COUNT(*) FROM address_stats s WHERE {cond}'):,}")

    print("\nCONVERSAS NOS DOIS SENTIDOS, POR VOLUME (suas em grupo pequeno + as deles)")
    _table(
        con.execute(
            f"""
            SELECT CASE WHEN t < 5 THEN '2-4' WHEN t < 20 THEN '5-19' WHEN t < 100 THEN '20-99'
                        WHEN t < 500 THEN '100-499' ELSE '500+' END AS faixa, COUNT(*), SUM(t)
            FROM (SELECT s.n_out_small + s.n_in_personal AS t FROM address_stats s WHERE {PEOPLE})
            GROUP BY faixa ORDER BY MIN(t)
            """
        ).fetchall(),
        ("mensagens", "endereços", "total de mensagens"),
    )

    for title, col in (("PRIMEIRO CONTATO", "s.first_ts"), ("ÚLTIMO CONTATO", "s.last_ts")):
        print(f"\nCONVERSAS NOS DOIS SENTIDOS, POR {title}")
        _table(
            con.execute(
                f"SELECT {ERA.format(col=col)} AS era, COUNT(*), SUM(s.n_out_small + s.n_in_personal >= 20) "
                f"FROM address_stats s WHERE {PEOPLE} GROUP BY era ORDER BY era"
            ).fetchall(),
            ("período", "endereços", "com 20+ mensagens"),
        )
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'people'").fetchone():
        _people(con)
    con.close()


PERSONS = f"p.is_me = 0 AND {kinds.PERSON_ONLY}"   # organisations are counted apart
TWO_WAY = f"{PERSONS} AND p.n_out_small >= 1 AND p.n_in_personal >= 1"


def _people(con) -> None:
    print("\nPESSOAS (endereços, telefones e agenda já reunidos)")
    for label, cond in (
        ("total", f"{PERSONS}"),
        ("com conversa por e-mail nos dois sentidos", TWO_WAY),
        ("  dessas, com mais de um e-mail reunido", f"{TWO_WAY} AND p.n_emails > 1"),
        ("  dessas, na agenda", f"{TWO_WAY} AND p.in_agenda = 1"),
        ("  dessas, com telefone (ponte para WhatsApp/Signal)", f"{TWO_WAY} AND p.n_phones >= 1"),
        ("reunidas por nome igual (a revisar: podem ser homônimos)", f"{PERSONS} AND p.merged_by = 'name'"),
        ("reunidas por nome aproximado, telefone de um lado e e-mail do outro (a revisar)", f"{PERSONS} AND p.merged_by = 'approx'"),
        ("reunidas por telefone escrito na assinatura de e-mails", f"{PERSONS} AND p.merged_by = 'signature'"),
        ("na agenda", f"{PERSONS} AND p.in_agenda = 1"),
        ("  com telefone e algum e-mail trocado", f"{PERSONS} AND p.in_agenda = 1 AND p.n_phones >= 1 AND p.n_in_personal + p.n_out >= 1"),
        ("  só com telefone, sem rastro no e-mail", f"{PERSONS} AND p.in_agenda = 1 AND p.n_phones >= 1 AND p.n_in_personal + p.n_out = 0"),
        ("  sem telefone nem rastro no e-mail", f"{PERSONS} AND p.in_agenda = 1 AND p.n_phones = 0 AND p.n_in_personal + p.n_out = 0"),
    ):
        print(f"  {label}: {_one(con, f'SELECT COUNT(*) FROM people p WHERE {cond}'):,}")

    print("\nPESSOAS COM CONVERSA NOS DOIS SENTIDOS, POR VOLUME")
    _table(
        con.execute(
            f"""
            SELECT CASE WHEN t < 5 THEN '2-4' WHEN t < 20 THEN '5-19' WHEN t < 100 THEN '20-99'
                        WHEN t < 500 THEN '100-499' ELSE '500+' END AS faixa,
                   COUNT(*), SUM(n_phones >= 1)
            FROM (SELECT p.n_out_small + p.n_in_personal AS t, p.n_phones FROM people p WHERE {TWO_WAY})
            GROUP BY faixa ORDER BY MIN(t)
            """
        ).fetchall(),
        ("mensagens", "pessoas", "com telefone"),
    )

    if not _one(con, "SELECT COUNT(*) FROM chat_messages"):
        return
    print("\nCONVERSAS EM MENSAGEIROS")
    _table(
        con.execute(
            """
            SELECT t.source, COUNT(DISTINCT CASE WHEN t.is_group = 0 THEN t.id END),
                   COUNT(DISTINCT CASE WHEN t.is_group = 1 THEN t.id END),
                   SUM(m.from_me = 1), SUM(m.from_me = 0),
                   strftime('%Y-%m', MIN(m.ts), 'unixepoch'), strftime('%Y-%m', MAX(m.ts), 'unixepoch')
            FROM chat_threads t JOIN chat_messages m ON m.thread_id = t.id GROUP BY t.source
            """
        ).fetchall(),
        ("fonte", "individuais", "grupos", "suas", "recebidas", "desde", "até"),
    )
    chat = f"{PERSONS} AND p.chat_in + p.chat_out >= 1"
    for label, cond in (
        ("pessoas com conversa individual", chat),
        ("  nos dois sentidos", f"{PERSONS} AND p.chat_in >= 1 AND p.chat_out >= 1"),
        ("  que também têm conversa por e-mail nos dois sentidos", f"{chat} AND p.n_out_small >= 1 AND p.n_in_personal >= 1"),
        ("  sem nenhum rastro no e-mail", f"{chat} AND p.n_in_personal + p.n_out = 0"),
        ("  na agenda", f"{chat} AND p.in_agenda = 1"),
        ("pessoas só de grupos (sem conversa individual)", f"{PERSONS} AND p.n_groups >= 1 AND p.chat_in + p.chat_out = 0"),
    ):
        print(f"  {label}: {_one(con, f'SELECT COUNT(*) FROM people p WHERE {cond}'):,}")
    print("\nCONVERSAS INDIVIDUAIS, POR VOLUME")
    _table(
        con.execute(
            f"""
            SELECT CASE WHEN t < 5 THEN '1-4' WHEN t < 20 THEN '5-19' WHEN t < 100 THEN '20-99'
                        WHEN t < 500 THEN '100-499' ELSE '500+' END AS faixa, COUNT(*), SUM(t)
            FROM (SELECT p.chat_in + p.chat_out AS t FROM people p WHERE {chat}) GROUP BY faixa ORDER BY MIN(t)
            """
        ).fetchall(),
        ("mensagens", "pessoas", "total"),
    )
