"""Let the owner say, quickly, what each important person is to them.

Relationship type is something the owner simply knows, and models kept getting
it wrong. So for the people who matter most (most present today, or once very
close) the owner types a few letters per person; the answers are permanent and
win over anything automatic. Interactive and prints names: run it yourself.
"""

from __future__ import annotations

import json

from . import classify, db, i18n
from .i18n import N_, t, tn

KEYS = {
    "f": "familia", "c": "conjuge_ou_namoro", "a": "amigo", "s": "socio", "t": "colega",
    "e": "equipe", "u": "academico", "d": "colega_de_estudo", "n": "negocios", "l": "negocios",
    "p": "prestador_de_servico", "o": "conhecido", "x": "nao_pessoa",
}
HELP = N_(
    "Letras: f família · c cônjuge/namoro · a amigo · s sócio · t colega (trabalhou com você) · e equipe (trabalhou p/ você)\n"
    "        u universidade/pesquisa · d colega de estudo · n relação de negócios (cliente, parceiro, investidor)\n"
    "        p prestador de serviço · o conhecido · x não é pessoa\n"
    "Várias letras valem juntas; a primeira é a principal. Um '-' depois da letra quer dizer PASSADO.\n"
    "Exemplos:  a      amigo\n"
    "           as-    amigo, ex-sócio\n"
    "           c-a    ex-namorada, hoje amiga (principal: ex-namoro)\n"
    "Enter pula · q sai · ? mostra esta ajuda"
)


def _said_summary(roles_json, relation: str | None) -> str:
    """Format stored owner roles in the current interface language (Portuguese delegates to people.said)."""
    from .people import said

    if i18n.current() == i18n.DEFAULT:
        return said(roles_json, relation)
    try:
        parsed = json.loads(roles_json) if roles_json else {}
    except ValueError:
        parsed = {}
    if isinstance(parsed, dict) and parsed:
        parts = []
        for role, val in parsed.items():
            lbl = i18n.label("role", role)
            if val == "passado":
                parts.append(t("ex-{role}", role=lbl))
            elif isinstance(val, (int, float)):
                parts.append(f"{lbl} {val:.0f}%")
            else:
                parts.append(lbl)
        return ", ".join(parts)
    return i18n.label("role", relation) if relation else ""


def parse(answer: str) -> dict[str, str] | None:
    """"as-" -> {"amigo": "atual", "socio": "passado"}; None if not understood."""
    roles: dict[str, str] = {}
    last = None
    for ch in answer.replace(" ", "").replace(",", "").lower():
        if ch == "-" and last:
            roles[last] = "passado"
        elif ch in KEYS:
            last = KEYS[ch]
            roles.setdefault(last, "atual")
        else:
            return None
    return roles or None


def review(limit: int = 100, redo: bool = False) -> None:
    con = db.connect()
    classify.ensure_schema(con)
    rows = con.execute(
        f"""
        SELECT p.id, p.name, c.today, c.peak, c.peak_from, c.peak_to, c.last_day,
               p.n_in_personal + p.n_out_small, p.chat_in + p.chat_out,
               (SELECT MIN(identity_id) FROM person_identities WHERE person_id = p.id),
               (SELECT o.relation FROM profile_overrides o WHERE o.anchor IN {classify._anchor_sql('p')} LIMIT 1),
               (SELECT o.roles FROM profile_overrides o WHERE o.anchor IN {classify._anchor_sql('p')} LIMIT 1),
               (SELECT o.note FROM profile_overrides o WHERE o.anchor IN {classify._anchor_sql('p')} LIMIT 1)
        FROM people p JOIN closeness c ON c.person_id = p.id
        ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()

    print(t(HELP) + "\n")
    done = 0
    for n, (pid, name, today, peak, peak_from, peak_to, last_day, mail, chat, anchor, relation, roles, note) in enumerate(rows, 1):
        if (relation or roles) and not redo:
            continue
        print(f"[{n}/{len(rows)}] {name or t('(sem nome)')}")
        print("    " + t(
            "hoje {today} · auge {peak} ({peak_from} a {peak_to}) · último contato {last_day} · {mail} · {chat}",
            today=f"{today:.0f}", peak=f"{peak:.0f}", peak_from=peak_from, peak_to=peak_to,
            last_day=last_day,
            mail=tn(mail, "{n} e-mail", "{n} e-mails"),
            chat=tn(chat, "{n} mensagem de chat", "{n} mensagens de chat"),
        ))
        if relation or roles:
            summary = _said_summary(roles, relation)
            print("    " + (t("você já disse: {what} ({note})", what=summary, note=note) if note
                            else t("você já disse: {what}", what=summary)))
        while True:
            try:
                answer = input("    > ").strip()
            except EOFError:
                answer = "q"
            if answer == "?":
                print(t(HELP))
                continue
            if answer in ("", "q"):
                break
            parsed = parse(answer)
            if parsed is None:
                print("    " + t("não entendi; digite ? para ver as letras"))
                continue
            con.execute(
                "INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, ?, ?)"
                " ON CONFLICT(anchor) DO UPDATE SET relation = excluded.relation, roles = excluded.roles",
                (anchor, next(iter(parsed)), json.dumps(parsed)),
            )
            con.commit()
            done += 1
            print("    " + t("gravado: {what}", what=_said_summary(json.dumps(parsed), None)))
            break
        if answer == "q":
            break
    if done:
        from . import closeness

        closeness.build(con)  # anything marked "not a person" leaves the ranking right away
    con.close()
    print("\n" + tn(
        done,
        "{n} pessoa marcada. Rode de novo quando quiser continuar de onde parou.",
        "{n} pessoas marcadas. Rode de novo quando quiser continuar de onde parou.",
    ))
