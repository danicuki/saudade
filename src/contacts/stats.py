"""Aggregate-only report: counts and histograms, never names, addresses,
subjects or message text. Safe to paste anywhere."""

from __future__ import annotations

from . import closeness, db, i18n, kinds
from .i18n import t
from .identity import MINE


def _one(con, sql: str, *args) -> int:
    return con.execute(sql, args).fetchone()[0] or 0


def _table(rows, headers) -> None:
    rows = [[i18n.fmt_num(v) if isinstance(v, int) else str(v) for v in row] for row in rows]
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
    print(t("RESUMO GERAL"))
    print("  " + t("mensagens por fonte:"))
    print("    " + t("e-mail (Gmail): {n}", n=i18n.fmt_num(_one(con, "SELECT COUNT(*) FROM messages"))))
    for source, n, first, last in con.execute(
        "SELECT t.source, COUNT(*), strftime('%Y', MIN(m.ts), 'unixepoch'), strftime('%Y', MAX(m.ts), 'unixepoch')"
        " FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id GROUP BY t.source ORDER BY 2 DESC"
    ):
        print(f"    {source}: {i18n.fmt_num(n)} ({first}-{last})")
    print("  " + t("formas de contato distintas:"))
    all_emails = _one(con, "SELECT COUNT(*) FROM (SELECT email FROM addresses UNION"
                           " SELECT value FROM identities WHERE kind = 'email')")
    print("    " + t("endereços de e-mail (todas as fontes): {n}", n=i18n.fmt_num(all_emails)))
    for kind, n in con.execute("SELECT kind, COUNT(*) FROM identities WHERE kind != 'email' GROUP BY kind ORDER BY 2 DESC"):
        print(f"    {kind}: {i18n.fmt_num(n)}")
    print("  " + t("pessoas (empresas e listas à parte):"))
    layers = kinds.layers(con)
    print("    " + t("pessoas: {n}", n=i18n.fmt_num(layers["pessoas"])))
    for key, label, _hint in kinds.LAYERS:
        print(f"      {t(label)}: {i18n.fmt_num(layers[key])}")
    print("    " + t("empresas e serviços (fora das pessoas): {n}", n=i18n.fmt_num(layers["empresas"])))
    print("    " + t("listas de e-mail (fora das pessoas): {n}", n=i18n.fmt_num(layers["listas"])))
    if "closeness" in tables:
        close_band, present_band, _ = closeness.thresholds()
        circles = closeness.circles_sql()
        print("    " + t("no ranking de proximidade (sem empresas e avisos): {n}",
                         n=i18n.fmt_num(_one(con, "SELECT COUNT(*) FROM closeness"))))
        circle_rows = (
            (t("próximos hoje ({close}+)", close=close_band), "proximos"),
            (t("presentes ({low}-{high})", low=present_band, high=close_band - 1), "presentes"),
            (t("já foram próximos, hoje não"), "passado"),
            (t("distantes (contato leve)"), "distantes"),
        )
        for label, circle in circle_rows:
            cnt = _one(con, f"SELECT COUNT(*) FROM closeness c WHERE {circles[circle]}")
            print(f"      {label}: {i18n.fmt_num(cnt)}")
        with_email = _one(con, "SELECT COUNT(*) FROM closeness c JOIN people p ON p.id = c.person_id WHERE p.n_emails >= 1")
        with_phone = _one(con, "SELECT COUNT(*) FROM closeness c JOIN people p ON p.id = c.person_id WHERE p.n_phones >= 1")
        print("      " + t("com e-mail conhecido: {n}", n=i18n.fmt_num(with_email)))
        print("      " + t("com telefone conhecido: {n}", n=i18n.fmt_num(with_phone)))
    if "profile_overrides" in tables:
        print("    " + t("marcadas por você: {n}", n=i18n.fmt_num(_one(con, "SELECT COUNT(*) FROM profile_overrides"))))
    if "person_story" in tables and "closeness" in tables:
        from . import story

        st = story.story_status(con)
        print("    " + t(
            "histórias: {written} escritas ({outdated} atrasadas, {missing} sem história nas {target} do topo)",
            written=i18n.fmt_num(int(st["written"])),
            outdated=i18n.fmt_num(int(st["outdated"])),
            missing=i18n.fmt_num(int(st["missing"])),
            target=i18n.fmt_num(int(st["target"])),
        ))
    print()


def status_report() -> None:
    """Derived-step freshness and outdated story counts, without calling any model or printing names."""
    from . import story
    from .web import updates_api

    con = db.connect()
    try:
        steps = updates_api.steps_status(con)
        st = story.story_status(con)
    finally:
        con.close()
    print(t("ETAPAS"))
    for step in steps:
        print(f"  {step['label']}: {step['status_label']} — {step['detail']}")
    print()
    print(t(
        "Histórias: {written} escritas ({current} em dia, {outdated} atrasadas) · "
        "{missing} sem história nas {target} do topo · leitor {reader}, escritor {writer}.",
        written=i18n.fmt_num(int(st["written"])),
        current=i18n.fmt_num(int(st["current"])),
        outdated=i18n.fmt_num(int(st["outdated"])),
        missing=i18n.fmt_num(int(st["missing"])),
        target=i18n.fmt_num(int(st["target"])),
        reader=st["reader_model"],
        writer=st["model"],
    ))


def report() -> None:
    con = db.connect()
    summary(con)

    print(t("MENSAGENS"))
    total = _one(con, "SELECT COUNT(*) FROM messages")
    parse_errs = _one(con, "SELECT COUNT(*) FROM messages WHERE parse_error IS NOT NULL")
    no_body = _one(con, "SELECT COUNT(*) FROM messages WHERE body_kind = 'none'")
    print("  " + t("total: {total}   com erro de leitura: {errors}",
                   total=i18n.fmt_num(total), errors=i18n.fmt_num(parse_errs)))
    print("  " + t("sem corpo de texto: {n}", n=i18n.fmt_num(no_body)))
    for label, cond in (
        (t("escritas por você"), "from_me = 1 AND is_draft = 0 AND is_spam = 0"),
        (t("recebidas de pessoas (sem cara de lista/automática)"), "from_me = 0 AND is_bulk = 0 AND is_spam = 0"),
        (t("recebidas de listas, newsletters e robôs"), "from_me = 0 AND is_bulk = 1 AND is_spam = 0"),
        (t("spam"), "is_spam = 1"),
        (t("chats (Google Talk/Hangouts)"), "is_chat = 1"),
        (t("rascunhos"), "is_draft = 1"),
    ):
        print(f"  {label}: {i18n.fmt_num(_one(con, f'SELECT COUNT(*) FROM message_flags WHERE {cond}'))}")

    print("\n" + t("MARCADORES"))
    for kind, n_labels, n in con.execute(
        "SELECT kind, COUNT(*), SUM(n) FROM label_kinds GROUP BY kind ORDER BY 3 DESC"
    ):
        kind_lbl = kind or t("(outros)")
        print("  " + t("{kind}: {labels} marcador(es), {messages} mensagens",
                       kind=kind_lbl, labels=i18n.fmt_num(n_labels), messages=i18n.fmt_num(n)))

    print("\n" + t("POR ANO"))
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
        (t("ano"), t("total"), t("suas"), t("de pessoas"), t("chats")),
    )

    print("\n" + t("ENDEREÇOS (um endereço ainda não é uma pessoa: a mesma pessoa pode ter vários)"))
    print("  " + t("distintos no arquivo: {n}", n=i18n.fmt_num(_one(con, "SELECT COUNT(*) FROM addresses"))))
    print("  " + t("seus: {n}", n=i18n.fmt_num(_one(con, f"SELECT COUNT(*) FROM me WHERE {MINE}"))))
    print("  " + t("com cara de robô/lista: {n}",
                   n=i18n.fmt_num(_one(con, "SELECT COUNT(*) FROM address_stats WHERE is_machine = 1"))))
    for label, cond in (
        (t("que te escreveram (fora listas/robôs)"), "s.is_machine = 0 AND s.n_in_personal >= 1"),
        (t("para quem você escreveu"), "s.is_machine = 0 AND s.n_out >= 1"),
        (t("para quem você escreveu em grupo pequeno (até 5 destinatários)"), "s.is_machine = 0 AND s.n_out_small >= 1"),
        (t("para quem você escreveu a sós"), "s.is_machine = 0 AND s.n_out_direct >= 1"),
        (t("CONVERSA NOS DOIS SENTIDOS"), PEOPLE),
    ):
        print(f"  {label}: {i18n.fmt_num(_one(con, f'SELECT COUNT(*) FROM address_stats s WHERE {cond}'))}")

    print("\n" + t("CONVERSAS NOS DOIS SENTIDOS, POR VOLUME (suas em grupo pequeno + as deles)"))
    _table(
        con.execute(
            f"""
            SELECT CASE WHEN t < 5 THEN '2-4' WHEN t < 20 THEN '5-19' WHEN t < 100 THEN '20-99'
                        WHEN t < 500 THEN '100-499' ELSE '500+' END AS faixa, COUNT(*), SUM(t)
            FROM (SELECT s.n_out_small + s.n_in_personal AS t FROM address_stats s WHERE {PEOPLE})
            GROUP BY faixa ORDER BY MIN(t)
            """
        ).fetchall(),
        (t("mensagens"), t("endereços"), t("total de mensagens")),
    )

    for heading, col in (
        (t("CONVERSAS NOS DOIS SENTIDOS, POR PRIMEIRO CONTATO"), "s.first_ts"),
        (t("CONVERSAS NOS DOIS SENTIDOS, POR ÚLTIMO CONTATO"), "s.last_ts"),
    ):
        print("\n" + heading)
        _table(
            con.execute(
                f"SELECT {ERA.format(col=col)} AS era, COUNT(*), SUM(s.n_out_small + s.n_in_personal >= 20) "
                f"FROM address_stats s WHERE {PEOPLE} GROUP BY era ORDER BY era"
            ).fetchall(),
            (t("período"), t("endereços"), t("com 20+ mensagens")),
        )
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'people'").fetchone():
        _people(con)
    con.close()


PERSONS = f"p.is_me = 0 AND {kinds.PERSON_ONLY}"   # organisations are counted apart
TWO_WAY = f"{PERSONS} AND p.n_out_small >= 1 AND p.n_in_personal >= 1"


def _people(con) -> None:
    print("\n" + t("PESSOAS (endereços, telefones e agenda já reunidos)"))
    for indent, label, cond in (
        ("", t("total"), f"{PERSONS}"),
        ("", t("com conversa por e-mail nos dois sentidos"), TWO_WAY),
        ("  ", t("dessas, com mais de um e-mail reunido"), f"{TWO_WAY} AND p.n_emails > 1"),
        ("  ", t("dessas, na agenda"), f"{TWO_WAY} AND p.in_agenda = 1"),
        ("  ", t("dessas, com telefone (ponte para WhatsApp/Signal)"), f"{TWO_WAY} AND p.n_phones >= 1"),
        ("", t("reunidas por nome igual (a revisar: podem ser homônimos)"), f"{PERSONS} AND p.merged_by = 'name'"),
        ("", t("reunidas por nome aproximado, telefone de um lado e e-mail do outro (a revisar)"), f"{PERSONS} AND p.merged_by = 'approx'"),
        ("", t("reunidas por telefone escrito na assinatura de e-mails"), f"{PERSONS} AND p.merged_by = 'signature'"),
        ("", t("na agenda"), f"{PERSONS} AND p.in_agenda = 1"),
        ("  ", t("com telefone e algum e-mail trocado"), f"{PERSONS} AND p.in_agenda = 1 AND p.n_phones >= 1 AND p.n_in_personal + p.n_out >= 1"),
        ("  ", t("só com telefone, sem rastro no e-mail"), f"{PERSONS} AND p.in_agenda = 1 AND p.n_phones >= 1 AND p.n_in_personal + p.n_out = 0"),
        ("  ", t("sem telefone nem rastro no e-mail"), f"{PERSONS} AND p.in_agenda = 1 AND p.n_phones = 0 AND p.n_in_personal + p.n_out = 0"),
    ):
        print(f"  {indent}{label}: {i18n.fmt_num(_one(con, f'SELECT COUNT(*) FROM people p WHERE {cond}'))}")

    print("\n" + t("PESSOAS COM CONVERSA NOS DOIS SENTIDOS, POR VOLUME"))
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
        (t("mensagens"), t("pessoas"), t("com telefone")),
    )

    if not _one(con, "SELECT COUNT(*) FROM chat_messages"):
        return
    print("\n" + t("CONVERSAS EM MENSAGEIROS"))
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
        (t("fonte"), t("individuais"), t("grupos"), t("suas"), t("recebidas"), t("desde"), t("até")),
    )
    chat = f"{PERSONS} AND p.chat_in + p.chat_out >= 1"
    for indent, label, cond in (
        ("", t("pessoas com conversa individual"), chat),
        ("  ", t("nos dois sentidos"), f"{PERSONS} AND p.chat_in >= 1 AND p.chat_out >= 1"),
        ("  ", t("que também têm conversa por e-mail nos dois sentidos"), f"{chat} AND p.n_out_small >= 1 AND p.n_in_personal >= 1"),
        ("  ", t("sem nenhum rastro no e-mail"), f"{chat} AND p.n_in_personal + p.n_out = 0"),
        ("  ", t("na agenda"), f"{chat} AND p.in_agenda = 1"),
        ("", t("pessoas só de grupos (sem conversa individual)"), f"{PERSONS} AND p.n_groups >= 1 AND p.chat_in + p.chat_out = 0"),
    ):
        print(f"  {indent}{label}: {i18n.fmt_num(_one(con, f'SELECT COUNT(*) FROM people p WHERE {cond}'))}")
    print("\n" + t("CONVERSAS INDIVIDUAIS, POR VOLUME"))
    _table(
        con.execute(
            f"""
            SELECT CASE WHEN t < 5 THEN '1-4' WHEN t < 20 THEN '5-19' WHEN t < 100 THEN '20-99'
                        WHEN t < 500 THEN '100-499' ELSE '500+' END AS faixa, COUNT(*), SUM(t)
            FROM (SELECT p.chat_in + p.chat_out AS t FROM people p WHERE {chat}) GROUP BY faixa ORDER BY MIN(t)
            """
        ).fetchall(),
        (t("mensagens"), t("pessoas"), t("total")),
    )
