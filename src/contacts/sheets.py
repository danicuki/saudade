"""Dated person correspondence sheets and year sheets for Ask (`contacts sheets` / `fichas`).

Shares `story_notes` (the exact same reader model, language, prompts, and content-addressed
block hashes) with `story.py` so every block read for a relationship story serves Ask and
every block read for Ask serves a future relationship story without calling the model twice.

Eligibility: all people (`kinds.PERSON_ONLY`, never the owner or companies) who exchanged at
least `sheets_min_messages` (default 20) one-to-one messages in any single UTC year, ordered
closest first (`MAX(today, peak * 0.6)`). Reading is interruptible and resumable block by
block, bounded by `--limit N` (blocks) or `--minutes M` (time budget per update in
`pipeline.py`, default `sheets_budget_minutes` = 20 min, never unlimited).
"""

from __future__ import annotations

import json
import time
from datetime import date

from . import db, i18n, interactions, kinds, ollama, settings, story, story_notes
from .i18n import N_, t, tn

SECONDS_PER_BLOCK = 18.0   # initial estimate per ~24k-char block before measurement on this computer


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _person_only_sql(con) -> str:
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    return f"p.is_me = 0 AND {kinds.PERSON_ONLY}" if "kind" in cols else "p.is_me = 0"


def min_messages_setting(override: int | None = None) -> int:
    val = int(override) if override is not None else int(settings.get("sheets_min_messages"))
    return max(1, val)


def budget_minutes_setting(override: int | None = None) -> int | None:
    if override is None:
        return None
    return max(1, int(override))


def seconds_per_block(con) -> tuple[float, bool]:
    """`(seconds_per_block, is_measured)` from `meta['sheet_block_seconds']`, else fallback."""
    if _has(con, "meta"):
        raw = db.get_meta(con, "sheet_block_seconds")
        if raw is not None:
            try:
                return max(0.01, float(raw)), True
            except (TypeError, ValueError):
                pass
    return float(SECONDS_PER_BLOCK), False


def _ensure_interactions_if_possible(con) -> None:
    if all(_has(con, tbl) for tbl in ("people", "person_identities", "chat_threads", "chat_messages", "meta")):
        interactions.ensure(con)


def eligible_people(con, *, min_messages: int | None = None) -> list[tuple[int, str]]:
    """`[(person_id, uid), ...]` for all `PERSON_ONLY` contacts with `>= min_messages` in a
    single UTC year, ordered closest first."""
    if not _has(con, "people"):
        return []
    min_msgs = min_messages_setting(min_messages)
    _ensure_interactions_if_possible(con)
    person_where = _person_only_sql(con)
    has_close = _has(con, "closeness")
    close_join = " LEFT JOIN closeness c ON c.person_id = p.id" if has_close else ""
    close_rank = "MAX(COALESCE(c.today, 0.0), COALESCE(c.peak, 0.0) * 0.6)" if has_close else "0.0"

    if _has(con, "interaction_years"):
        rows = con.execute(
            f"""SELECT p.id, p.uid
                FROM people p
                JOIN (
                    SELECT person_id, MAX(n_in + n_out) AS best_year, SUM(n_in + n_out) AS total_msgs
                    FROM interaction_years
                    GROUP BY person_id
                    HAVING MAX(n_in + n_out) >= ?
                ) iy ON iy.person_id = p.id
                {close_join}
                WHERE {person_where}
                ORDER BY {close_rank} DESC, iy.total_msgs DESC, p.id ASC""",
            (min_msgs,),
        ).fetchall()
        return [(int(pid), str(uid)) for pid, uid in rows if uid]

    if _has(con, "interactions"):
        rows = con.execute(
            f"""SELECT p.id, p.uid
                FROM people p
                JOIN (
                    SELECT person_id, MAX(cnt) AS best_year, SUM(cnt) AS total_msgs
                    FROM (
                        SELECT person_id, substr(day, 1, 4) AS yr, COUNT(*) AS cnt
                        FROM interactions
                        WHERE kind != 'call' AND day IS NOT NULL
                        GROUP BY person_id, yr
                    )
                    GROUP BY person_id
                    HAVING MAX(cnt) >= ?
                ) iy ON iy.person_id = p.id
                {close_join}
                WHERE {person_where}
                ORDER BY {close_rank} DESC, iy.total_msgs DESC, p.id ASC""",
            (min_msgs,),
        ).fetchall()
        return [(int(pid), str(uid)) for pid, uid in rows if uid]

    return []


def _person_lang(uid: str, out_lang: str, known_stories: dict, *, lang_forced: bool) -> str:
    p_lang = out_lang
    if not lang_forced and uid in known_stories and story.has_safety_filters(known_stories[uid][3]):
        p_lang = known_stories[uid][3]
    return p_lang if p_lang in story_notes.READER_SYSTEM_BY_LANG else "en"


def active_hashes(
    con,
    *,
    model: str,
    out_lang: str = "pt",
    known_stories: dict | None = None,
    lang_forced: bool = False,
    min_messages: int | None = None,
    today: str | None = None,
) -> tuple[set[str], set[str]]:
    """All `story_notes` block hashes (and decade hashes if present) referenced by eligible
    sheet people -> `(hashes, langs_used)`. Computed with zero model calls."""
    people = eligible_people(con, min_messages=min_messages)
    if not people:
        return set(), set()
    known = known_stories if known_stories is not None else story._stored_stories_by_live_uid(con)
    langs_by_pid = {
        pid: _person_lang(uid, out_lang, known, lang_forced=lang_forced)
        for pid, uid in people
    }
    hashes = story_notes.active_hashes_for(
        con, [pid for pid, _ in people], model=model, langs_by_pid=langs_by_pid, today=today,
    )
    return hashes, set(langs_by_pid.values())


def _story_people_for_prune(con, *, story_limit: int | None = None) -> list[tuple[int, str]]:
    """All people whose `story_notes` a story pass wants to keep (top `story_people` + existing stories)."""
    if not _has(con, "people"):
        return []
    lim = story.default_limit(story_limit)
    person_where = _person_only_sql(con)
    known = story._stored_stories_by_live_uid(con)
    top = con.execute(
        f"SELECT c.person_id, p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
        f" WHERE {person_where} ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT ?",
        (lim,),
    ).fetchall() if _has(con, "closeness") else []
    seen = {u for _, u in top}
    more = [
        (pid, u) for pid, u in con.execute(f"SELECT p.id, p.uid FROM people p WHERE {person_where} ORDER BY p.id")
        if u in known and u not in seen
    ]
    return [(int(pid), str(u)) for pid, u in (*top, *more)]


def sheets_status(
    con,
    *,
    min_messages: int | None = None,
    reader: str | None = None,
    lang: str | None = None,
    today: str | None = None,
) -> dict[str, object]:
    """Count eligible people, total/cached/missing blocks, and estimated GPU time without calling any model."""
    r_model = story.reader_model(reader)
    out_lang, _ = story.output_language(lang)
    today_iso = today or date.today().isoformat()
    min_msgs = min_messages_setting(min_messages)
    people = eligible_people(con, min_messages=min_msgs)
    known_stories = story._stored_stories_by_live_uid(con)
    has_notes_table = _has(con, "story_notes")

    prepared_by_pid: dict[int, tuple[list[str], str]] = {}
    all_hashes: list[str] = []
    for pid, uid in people:
        eff_lang = _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))
        prep = story_notes.prepare_person(con, pid, today=today_iso)
        b_hashes = [b.digest(r_model, eff_lang) for b in prep.blocks]
        prepared_by_pid[pid] = (b_hashes, eff_lang)
        all_hashes.extend(b_hashes)

    stored: set[str] = set()
    if has_notes_table and all_hashes:
        unique_h = list(dict.fromkeys(all_hashes))
        for start in range(0, len(unique_h), 900):
            chunk = unique_h[start : start + 900]
            stored.update(
                r[0] for r in con.execute(
                    "SELECT block_hash FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))",
                    (json.dumps(chunk),),
                )
            )

    people_ready = people_pending = total_blocks = cached_blocks = 0
    for pid, _uid in people:
        b_hashes, _ = prepared_by_pid[pid]
        total_blocks += len(b_hashes)
        c = sum(1 for h in b_hashes if h in stored)
        cached_blocks += c
        if c == len(b_hashes):
            people_ready += 1
        else:
            people_pending += 1

    missing_blocks = total_blocks - cached_blocks
    rate, measured = seconds_per_block(con)
    est_seconds = missing_blocks * rate
    return {
        "min_messages": min_msgs,
        "people": len(people),
        "people_ready": people_ready,
        "people_pending": people_pending,
        "blocks": total_blocks,
        "cached_blocks": cached_blocks,
        "missing_blocks": missing_blocks,
        "seconds_per_block": rate,
        "rate_measured": measured,
        "estimated_seconds": est_seconds,
        "reader_model": r_model,
    }


def print_status(
    con=None,
    *,
    min_messages: int | None = None,
    reader: str | None = None,
    lang: str | None = None,
    today: str | None = None,
) -> dict[str, object]:
    """Print aggregate sheet counts and GPU time estimate (never names or message content)."""
    own = con is None
    con = con or db.connect()
    try:
        st = sheets_status(con, min_messages=min_messages, reader=reader, lang=lang, today=today)
    finally:
        if own:
            con.close()

    mins = float(st["estimated_seconds"]) / 60.0
    rate_str = i18n.fmt_num(float(st["seconds_per_block"]), 1)
    mins_str = i18n.fmt_num(mins, 1)
    if int(st["missing_blocks"]) == 0:
        est_text = t("tudo em dia")
    elif st["rate_measured"]:
        est_text = t("~{mins} min pelo ritmo medido ({rate}s/bloco)", mins=mins_str, rate=rate_str)
    else:
        est_text = t("~{mins} min pela estimativa inicial ({rate}s/bloco)", mins=mins_str, rate=rate_str)

    print(t(
        "Fichas ({min_msgs}+ mensagens num ano): {people} pessoas ({ready} em dia, {pending} pendentes) · "
        "{cached}/{total} blocos lidos, {missing} faltando ({estimate}) · leitor {model}.",
        min_msgs=i18n.fmt_num(int(st["min_messages"])),
        people=i18n.fmt_num(int(st["people"])),
        ready=i18n.fmt_num(int(st["people_ready"])),
        pending=i18n.fmt_num(int(st["people_pending"])),
        cached=i18n.fmt_num(int(st["cached_blocks"])),
        total=i18n.fmt_num(int(st["blocks"])),
        missing=i18n.fmt_num(int(st["missing_blocks"])),
        estimate=est_text,
        model=st["reader_model"],
    ))
    return st


def read_sheets(
    con=None,
    *,
    limit: int | None = None,
    minutes: float | None = None,
    min_messages: int | None = None,
    reader: str | None = None,
    model: str | None = None,
    lang: str | None = None,
    today: str | None = None,
    chat=None,
    should_stop=None,
    quiet: bool = False,
) -> dict[str, object]:
    """Read missing correspondence blocks for eligible people (closest first), committing each
    block as it finishes so interrupted runs resume without repeating a single block."""
    own = con is None
    con = con or db.connect()
    try:
        story_notes.ensure_schema(con)
        r_model = story.reader_model(model if (reader is None and model is not None) else reader)
        out_lang, fallback_from = story.output_language(lang)
        if fallback_from and not quiet:
            print(i18n.render(story.fallback_notice(fallback_from, out_lang)), flush=True)
        today_iso = today or date.today().isoformat()
        min_msgs = min_messages_setting(min_messages)
        if limit is not None and limit < 0:
            limit = 0
        budget_s = (max(0.001, float(minutes)) * 60.0) if minutes is not None else None

        people = eligible_people(con, min_messages=min_msgs)
        known_stories = story._stored_stories_by_live_uid(con)

        if not quiet:
            print(tn(
                len(people),
                "Fichas: {n} pessoa elegível ({min_msgs}+ mensagens num ano), leitor {model}.",
                "Fichas: {n} pessoas elegíveis ({min_msgs}+ mensagens num ano), leitor {model}.",
                min_msgs=i18n.fmt_num(min_msgs),
                model=r_model,
            ), flush=True)

        started = time.monotonic()
        deadline = (started + budget_s) if budget_s is not None else None
        blocks_done = blocks_cached = failed = 0
        spent_blocks = 0.0
        stopped_early = False
        active_langs: set[str] = set()

        def _record_block(elapsed: float) -> None:
            nonlocal blocks_done, spent_blocks
            blocks_done += 1
            spent_blocks += elapsed
            if _has(con, "meta"):
                db.set_meta(con, "sheet_block_seconds", round(max(0.01, spent_blocks / blocks_done), 2))
                con.commit()

        with ollama.logged_step("fichas", con, lazy=True):
            for pid, uid in people:
                if (
                    (should_stop is not None and should_stop())
                    or (limit is not None and blocks_done >= limit)
                    or (deadline is not None and time.monotonic() >= deadline)
                ):
                    stopped_early = True
                    break

                eff_lang = _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))
                active_langs.add(eff_lang)
                prep = story_notes.prepare_person(con, pid, today=today_iso)
                if not prep.blocks:
                    continue
                hashes = [b.digest(r_model, eff_lang) for b in prep.blocks]
                known_map = story_notes._stored_map(con, hashes)
                already = sum(1 for h in hashes if h in known_map)
                blocks_cached += already
                missing_here = len(hashes) - already
                if missing_here == 0:
                    continue

                rem_limit = (limit - blocks_done) if limit is not None else None
                before_person = blocks_done
                ollama.mark_step_used()
                try:
                    story_notes.read_person_notes(
                        con,
                        pid,
                        model=r_model,
                        lang=eff_lang,
                        today=today_iso,
                        chat=chat,
                        prepared=prep,
                        condense=False,
                        max_new_blocks=rem_limit,
                        deadline=deadline,
                        should_stop=should_stop,
                        on_block=_record_block,
                    )
                except SystemExit:
                    raise
                except Exception as exc:
                    failed += 1
                    if failed <= 3 and not quiet:
                        print("  " + t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                    continue

                read_here = blocks_done - before_person
                if read_here < missing_here:
                    stopped_early = True
                    break

        # Prune orphaned notes ONLY after a complete unfiltered pass with zero failures,
        # preserving BOTH sheet people's notes and story people's notes.
        if not stopped_early and limit is None and failed == 0:
            keep_hashes, sheet_langs = active_hashes(
                con,
                model=r_model,
                out_lang=out_lang,
                known_stories=known_stories,
                lang_forced=(lang is not None),
                min_messages=min_msgs,
                today=today_iso,
            )
            story_people = _story_people_for_prune(con)
            if story_people:
                story_langs_by_pid = {
                    spid: _person_lang(suid, out_lang, known_stories, lang_forced=(lang is not None))
                    for spid, suid in story_people
                }
                keep_hashes |= story_notes.active_hashes_for(
                    con, [spid for spid, _ in story_people],
                    model=r_model, langs_by_pid=story_langs_by_pid, today=today_iso,
                )
                active_langs |= set(story_langs_by_pid.values())
            active_langs |= sheet_langs
            if active_langs:
                story_notes.prune_orphans(con, keep_hashes, langs=active_langs)

        if _has(con, "meta") and (blocks_done > 0 or not stopped_early):
            db.set_meta(con, "sheets_built_at", int(time.time()))
            con.commit()

        st_after = sheets_status(con, min_messages=min_msgs, reader=r_model, lang=lang, today=today_iso)
        took = time.monotonic() - started
        if not quiet:
            print(t(
                "Fichas prontas: {done} blocos lidos agora, {cached} já guardados, "
                "{missing} restantes, {failed} falhas ({mins} min).",
                done=i18n.fmt_num(blocks_done),
                cached=i18n.fmt_num(int(st_after["cached_blocks"]) - blocks_done),
                missing=i18n.fmt_num(int(st_after["missing_blocks"])),
                failed=i18n.fmt_num(failed),
                mins=i18n.fmt_num(took / 60.0, 1),
            ), flush=True)
        return {
            "blocks_read": blocks_done,
            "cached_blocks": int(st_after["cached_blocks"]),
            "missing_blocks": int(st_after["missing_blocks"]),
            "failed": failed,
            "stopped_early": stopped_early,
            "seconds": round(took, 2),
        }
    finally:
        if own:
            con.close()


def register(sub) -> list[str]:
    p = sub.add_parser(
        "fichas",
        help=N_("lê notas datadas das conversas e fichas de cada ano para o Perguntar (retomável)"),
    )
    p.add_argument(
        "--limite",
        type=int,
        default=None,
        metavar="N",
        help=N_("no máximo N blocos novos nesta rodada"),
    )
    p.add_argument(
        "--minutos",
        type=int,
        default=None,
        metavar="N",
        help=N_("orçamento de tempo em minutos para esta rodada"),
    )
    p.add_argument(
        "--estado",
        action="store_true",
        help=N_("mostra só contagens e estimativa de tempo pelo ritmo medido, sem chamar modelo"),
    )
    p.add_argument(
        "--leitor",
        default=None,
        metavar="NOME",
        help=N_("modelo local leitor dos blocos (padrão: preferência story_reader_model)"),
    )
    p.add_argument(
        "--modelo",
        default=None,
        metavar="NOME",
        help=N_("modelo local para as fichas do ano (padrão: preferência story_writer_model)"),
    )
    p.add_argument(
        "--lang",
        default=None,
        metavar="IDIOMA",
        help=N_("língua das notas e fichas (padrão: a língua da interface)"),
    )
    return ["fichas"]


def run(args) -> None:
    if getattr(args, "estado", False):
        print_status(
            reader=getattr(args, "leitor", None) or getattr(args, "modelo", None),
            lang=getattr(args, "lang", None),
        )
    else:
        minutes = getattr(args, "minutos", None)
        if minutes is not None:
            minutes = budget_minutes_setting(minutes)
        read_sheets(
            limit=getattr(args, "limite", None),
            minutes=minutes,
            reader=getattr(args, "leitor", None),
            model=getattr(args, "modelo", None),
            lang=getattr(args, "lang", None),
        )
