"""Shape-driven synthetic archive generator (`demo.generate_from_shape`).

Builds an invented database strictly from a validated `shape.json` dictionary (numbers,
dates coarsened to months/years, and closed codes) plus an optional `avoid: str -> bool`
collision predicate. Every name, company, group title, dialogue, email, and story comes
exclusively from the existing pools in `demo.py` and `demo_showcase.py`, under `.example`
domains, with zero model or network calls.
"""

from __future__ import annotations

import calendar
from collections import Counter, defaultdict
import contextlib
from datetime import datetime, timezone
import functools
import hashlib
import io
import json
from pathlib import Path
import random
import sqlite3
import time
from typing import Callable
import uuid

from . import db, demo as base_demo, demo_showcase, identity, paths, settings, shape as shape_mod


@functools.lru_cache(maxsize=512)
def _month_bounds(year: int, month: int) -> tuple[int, int]:
    """UTC epoch range `(start_ts, end_ts)` for `(year, month)`, clamped before `base_demo.NOW`."""
    max_ts = int(base_demo.NOW.timestamp()) - 3600
    last_day = calendar.monthrange(year, month)[1]
    start = int(datetime(year, month, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    end = int(datetime(year, month, last_day, 23, 50, tzinfo=timezone.utc).timestamp())
    start = min(start, max_ts - 86400)
    end = max(start + 3600, min(end, max_ts))
    return start, end


def _parse_ym(ym: str | None, fallback_year: int, fallback_month: int) -> tuple[int, int]:
    if ym and len(ym) >= 7:
        with contextlib.suppress(ValueError):
            y = int(ym[:4])
            m = int(ym[5:7])
            if 1990 <= y <= base_demo.NOW.year and 1 <= m <= 12:
                return y, m
    return max(1990, min(base_demo.NOW.year, fallback_year)), max(1, min(12, fallback_month))


def _free_second(ts: int, refused: Callable[[str], bool]) -> int:
    """`ts`, or the first later second whose digits the filter does not refuse. A time is
    also written as text here and there (the key of a search passage), ten digits in a row
    like a phone number: a message never gets a second that reads as a number of the source.
    After an hour of refused seconds (never seen) the last one tried is returned, and the
    final check decides."""
    for _ in range(3600):
        if not refused(str(ts)):
            return ts
        ts += 1
    return ts


def _ts_in_person_year(year: int, first_ym: tuple[int, int], last_ym: tuple[int, int], rnd: random.Random) -> int:
    y = max(1990, min(base_demo.NOW.year, year))
    m_lo = first_ym[1] if y == first_ym[0] else 1
    m_hi = last_ym[1] if y == last_ym[0] else 12
    if m_lo > m_hi:
        m_lo, m_hi = 1, 12
    month = m_lo if m_lo == m_hi else rnd.randint(m_lo, m_hi)
    lo, hi = _month_bounds(y, month)
    return rnd.randint(lo, hi)


_CONSONANTS = ("b", "d", "f", "g", "l", "m", "n", "p", "r", "s", "t", "v")
_VOWELS = ("a", "e", "i", "o", "u")


def _seq_word(seq: int, syllables: int = 3) -> str:
    """Deterministic pronounceable CV-syllable token generated from `seq` (no word list)."""
    n_cv = len(_CONSONANTS) * len(_VOWELS)  # 60
    space = n_cv ** syllables
    # gcd(15485863, 60) == 1 -> bijection across all `60 ** syllables` tokens
    val = (int(seq) * 15485863 + 982451) % space
    parts: list[str] = []
    for _ in range(syllables):
        val, idx = divmod(val, n_cv)
        c_i, v_i = divmod(idx, len(_VOWELS))
        parts.append(_CONSONANTS[c_i] + _VOWELS[v_i])
    return "".join(parts)


def _extra_talk_dialogues(lang: str, seed: int, count: int, is_bad: Callable[[str], bool]) -> list[list[str]]:
    """Synthesize fresh 4-line dialogues from `demo_showcase.TALK` when `avoid` filters templates."""
    rnd = random.Random(f"shape-talk-{lang}-{seed}")
    raw_slots = demo_showcase.TALK[lang]["slots"]
    slots = {k: [v for v in vals if not is_bad(v)] or list(vals) for k, vals in raw_slots.items()}
    subjects = demo_showcase.TALK[lang]["subjects"]
    out: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for attempt in range(count * 30 + 200):
        openings, answers, follow_ups, closings = subjects[attempt % len(subjects)]
        words = {k: rnd.choice(vals) for k, vals in slots.items()}
        which = rnd.randrange(len(openings))
        lines = tuple(
            s.format(**words)
            for s in (openings[which], answers[which], rnd.choice(follow_ups), rnd.choice(closings))
        )
        if lines in seen or any(is_bad(line) for line in lines):
            continue
        seen.add(lines)
        out.append(list(lines))
        if len(out) >= count:
            break
    if not out:
        short = [s for s in base_demo.CHAT[lang] if not is_bad(s)]
        if not short:
            for r_i in range(1, 240):
                cand = f"{_seq_word(seed * 97 + r_i, 3).capitalize()} {_seq_word(seed * 131 + r_i * 7, 3)}."
                if not is_bad(cand):
                    short.append(cand)
                    if len(short) >= 8:
                        break
        if not short:
            raise shape_mod.ShapeExhaustedError("dialogue")
        out.append([short[0], short[1 % len(short)], short[2 % len(short)], short[3 % len(short)]])
    return out


def _safe_dialogues(lang: str, seed: int, is_bad: Callable[[str], bool]) -> list[list[str]]:
    clean = [
        dlg for dlg in demo_showcase.DIALOGUES[lang]
        if not any(is_bad(line) for line in dlg)
    ]
    if len(clean) < 60:
        clean.extend(_extra_talk_dialogues(lang, seed, 80 - len(clean), is_bad))
    return clean


def _safe_email_threads(lang: str, dialogues: list[list[str]], is_bad: Callable[[str], bool], seed: int = 7) -> list[tuple[str, list[str]]]:
    clean = [
        (subj, turns)
        for subj, turns in demo_showcase.EMAIL_THREADS[lang]
        if not is_bad(subj) and not any(is_bad(turn) for turn in turns)
    ]
    short_subjs = [s for s in base_demo.SUBJECTS[lang] if not is_bad(s)]
    if not short_subjs:
        for cand_s in (("Notas", "Resumo") if lang == "pt" else ("Notes", "Summary")):
            if not is_bad(cand_s):
                short_subjs.append(cand_s)
    if not short_subjs:
        for r_i in range(1, 200):
            cand_s = _seq_word(seed * 53 + r_i, 3).capitalize()
            if not is_bad(cand_s):
                short_subjs.append(cand_s)
                if len(short_subjs) >= 4:
                    break
    if not short_subjs and not clean:
        raise shape_mod.ShapeExhaustedError("dialogue")
    for idx in range(max(0, 8 - len(clean))):
        dlg = dialogues[idx % len(dialogues)]
        subj = short_subjs[idx % len(short_subjs)]
        clean.append((subj, dlg[:3]))
    return clean


def generate_from_shape(
    out: Path,
    shape: dict,
    seed: int = 7,
    avoid: Callable[[str], bool] | None = None,
    *,
    max_people: int = shape_mod.DEFAULT_MAX_PEOPLE,
    max_messages: int = shape_mod.DEFAULT_MAX_MESSAGES,
    quiet: bool = True,
    on_progress=None,
) -> dict:
    """Generate a synthetic archive at `out` following `shape` (validated first with `shape.check`)."""
    from . import circles, closeness, lists, memoria, people as people_mod, relations, roles_estimate, text_index

    shape_mod.check(shape)
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{out}{suffix}").unlink(missing_ok=True)

    def report(step_idx: int, total_steps: int, code: str) -> None:
        if on_progress is not None:
            on_progress(step_idx, total_steps, code)

    def is_bad(val: str | None) -> bool:
        return bool(val and avoid is not None and avoid(val))

    owner_info = shape["owner"]
    gen_lang = "en" if owner_info["lang"] == "en" else "pt"
    owner_region = owner_info["region"] if owner_info["region"] != "OTHER" else base_demo.REGION[gen_lang]

    paths.DB = db.DB = out
    settings.save({
        "language": gen_lang,
        "interface_language": gen_lang,
        "default_region": owner_region,
        "data_languages": [gen_lang],
    })

    report(0, 6, "people")
    rnd = random.Random(seed ^ 0x5A4FE24)

    first_pool = list(demo_showcase.FIRST_POOL[gen_lang])
    for f_extra in base_demo.FIRST[gen_lang]:
        if f_extra not in first_pool:
            first_pool.append(f_extra)
    last_pool = list(demo_showcase.LAST_POOL[gen_lang])
    for l_extra in base_demo.LAST[gen_lang]:
        if l_extra not in last_pool:
            last_pool.append(l_extra)

    mail_domains = demo_showcase.MAIL_DOMAINS[gen_lang]
    used_names: set[str] = set()
    used_emails: set[str] = set()
    used_phones: set[str] = set()
    used_handles: defaultdict[str, set[str]] = defaultdict(set)
    seq_counter = 100

    def next_seq() -> int:
        nonlocal seq_counter
        seq_counter += 1
        return seq_counter

    def alloc_email(first: str, last: str, domain: str) -> str:
        sf = base_demo.slug(first).replace(".", "") or "c"
        sl = base_demo.slug(last).replace(".", "") or "e"
        dom_ok = not is_bad(domain)
        if dom_ok:
            for local in (f"{sf}.{sl}", f"{sf[0]}.{sl}"):
                cand = f"{local}@{domain}"
                if cand not in used_emails and not is_bad(local) and not is_bad(cand):
                    used_emails.add(cand)
                    return cand
            for _ in range(80):
                n = next_seq()
                local = f"{sf[:3]}{n}.{sl[:3]}"
                cand = f"{local}@{domain}"
                if cand not in used_emails and not is_bad(local) and not is_bad(cand):
                    used_emails.add(cand)
                    return cand
        # Bounded multi-form + syllable reserve (testing local, domain, and full address)
        clean_mail_doms = [d for d in mail_domains if not is_bad(d)]
        for r_i in range(450):
            n = next_seq()
            w_loc1 = _seq_word(n, 3)
            w_loc2 = _seq_word(n * 5 + 3, 2)
            if r_i % 3 == 0:
                local = f"{w_loc1}.{w_loc2}"
            elif r_i % 3 == 1:
                local = w_loc1
            else:
                local = f"{w_loc1}{n}"
            if is_bad(local):
                continue
            if dom_ok and r_i < 90:
                dom = domain
            elif clean_mail_doms and r_i < 180:
                dom = clean_mail_doms[r_i % len(clean_mail_doms)]
            else:
                dom_stem = _seq_word(n * 7 + 13, 3 if r_i < 350 else 4)
                if is_bad(dom_stem):
                    continue
                dom = f"{dom_stem}.example"
                if is_bad(dom):
                    continue
            cand = f"{local}@{dom}"
            if cand not in used_emails and not is_bad(cand):
                used_emails.add(cand)
                return cand
        raise shape_mod.ShapeExhaustedError("email")

    clean_names: dict[bool, list[list[str]]] = {}   # the filter says the same of a name every time: asked once

    def pick_person_name(p_lang: str, is_family: bool = False, owner_surname: str = "") -> tuple[str, str, str]:
        if (p_lang == "it") not in clean_names:
            lists_of_names = (base_demo.FIRST["it"], base_demo.LAST["it"]) if p_lang == "it" else (first_pool, last_pool)
            clean_names[p_lang == "it"] = [[w for w in names if not is_bad(w)] for names in lists_of_names]
        clean_f, clean_l = clean_names[p_lang == "it"]
        if clean_f and clean_l:
            for attempt in range(400):
                f_c = rnd.choice(clean_f)
                if is_family and attempt < 140 and owner_surname and not is_bad(owner_surname) and rnd.random() < 0.65:
                    l_c = owner_surname
                else:
                    l_c = rnd.choice(clean_l)
                    if owner_surname and l_c == owner_surname and not is_family and len(clean_l) > 1:
                        continue
                if attempt >= 160 or (gen_lang == "pt" and not is_family and rnd.random() < 0.24):
                    mid = rnd.choice(clean_l)
                    if mid not in (l_c, owner_surname):
                        l_full = f"{mid} {l_c}"
                    else:
                        l_full = l_c
                else:
                    l_full = l_c
                full = f"{f_c} {l_full}"
                key = identity.norm_name(full)
                if key not in used_names and not is_bad(full):
                    used_names.add(key)
                    return full, f_c, l_full
        # Bounded reserve: unblocked pool word + syllable word, then pure sequence syllables
        for r_i in range(500):
            n = next_seq()
            syl1 = _seq_word(n, 3 if r_i < 360 else 4).capitalize()
            syl2 = _seq_word(n * 11 + 7, 3 if r_i < 360 else 4).capitalize()
            if r_i < 80 and clean_f:
                f_c = clean_f[r_i % len(clean_f)]
                l_c = syl2
            elif r_i < 160 and clean_l:
                f_c = syl1
                l_c = clean_l[r_i % len(clean_l)]
            else:
                f_c = syl1
                l_c = syl2
            if is_bad(f_c) or is_bad(l_c):
                continue
            full = f"{f_c} {l_c}"
            key = identity.norm_name(full)
            if key not in used_names and not is_bad(full):
                used_names.add(key)
                return full, f_c, l_c
        raise shape_mod.ShapeExhaustedError("person")

    # --- 1. Invent owner identity (avoiding collisions even if real owner is named Alex Prado!) ---
    def pick_owner() -> tuple[str, str, str, list[str]]:
        def_name, def_mails = base_demo.OWNERS[gen_lang]
        def_first, def_last = def_name.split(" ", 1)
        if not is_bad(def_name) and not is_bad(def_first) and not is_bad(def_last) and not any(is_bad(m) for m in def_mails):
            o_first, o_last, o_full = def_first, def_last, def_name
            used_names.add(identity.norm_name(o_full))
            mails = list(def_mails[: max(1, min(2, owner_info["n_emails"]))])
            for m in mails:
                used_emails.add(m)
        else:
            o_full, o_first, o_last = pick_person_name(gen_lang, is_family=False)
            mails = []
        target_m = max(1, min(3, owner_info["n_emails"]))
        for idx_m in range(len(mails), target_m):
            dom = mail_domains[idx_m % len(mail_domains)]
            mails.append(alloc_email(o_first, o_last, dom))
        return o_full, o_first, o_last, mails

    owner_name, _owner_first, owner_last, owner_emails = pick_owner()

    def _place_name_bad(val: str | None) -> bool:
        """A place name the invented base would hold. One everyday word of the program's own
        text ("Brasil", "Recife") is let through, as the final check lets it through: a group
        of the source called "Brasil" does not take the country off the map. Any other name
        (two words or more, or a word the program does not write) is asked to the filter."""
        if not val or shape_mod._is_single_common_word(val):
            return False
        return is_bad(val)

    def _phone_place_bad(ph: str) -> bool:
        from . import places

        pl = places.phone_place(ph)
        if pl is None:
            return False
        if pl.city and _place_name_bad(pl.city):
            return True
        if pl.region and len(pl.region) >= 3 and _place_name_bad(pl.region):
            return True
        return False

    def alloc_phone(p_lang: str) -> str:
        cc = "39" if p_lang == "it" else ("55" if gen_lang == "pt" else "44")
        for _ in range(500):
            area = rnd.randint(11, 89)
            num8 = rnd.randint(10000000, 99999999)
            ph = f"+{cc}{area}9{num8:08d}"
            if ph not in used_phones and not is_bad(ph) and not _phone_place_bad(ph):
                used_phones.add(ph)
                return ph
        for _ in range(500):
            n = next_seq()
            area = 11 + (n % 78)
            ph = f"+{cc}{area}9{10000000 + (n * 7919) % 89999999:08d}"
            if ph not in used_phones and not is_bad(ph) and not _phone_place_bad(ph):
                used_phones.add(ph)
                return ph
        raise shape_mod.ShapeExhaustedError("phone")

    def alloc_handle(kind_code: str, first: str, last: str) -> str:
        sf = base_demo.slug(first).replace(".", "") or "u"
        sl = base_demo.slug(last).replace(".", "") or "x"
        for _ in range(300):
            n = next_seq()
            if kind_code == "signal":
                cand = str(uuid.UUID(int=rnd.getrandbits(128)))
            elif kind_code == "telegram":
                cand = str(rnd.randint(100_000_000, 999_999_999))
            elif kind_code == "icq":
                cand = str(70_000_000 + rnd.randint(100_000, 9_999_999))
            elif kind_code == "linkedin":
                cand = f"{sf}-{sl}-{n}"
            elif kind_code in ("facebook", "instagram"):
                cand = f"{sf}.{sl}.{n}"
            elif kind_code == "twitter":
                cand = f"{sf[:5]}{sl[:5]}{n % 1000}"[:15]
            else:
                cand = f"{sf}-{n}"
            if cand not in used_handles[kind_code] and not is_bad(cand) and not is_bad(f"@{cand}"):
                used_handles[kind_code].add(cand)
                return cand
        for _ in range(450):
            n = next_seq()
            if kind_code == "signal":
                cand = str(uuid.UUID(int=(n * 6364136223846793005 + 1442695040888963407) & ((1 << 128) - 1)))
            elif kind_code in ("telegram", "icq"):
                cand = str(800_000_000 + (n * 7919) % 189_999_999)
            else:
                stem = _seq_word(n, 3)
                if is_bad(stem):
                    continue
                cand = f"{stem}.{n}" if kind_code in ("facebook", "instagram") else f"{stem}{n % 1000}"
            if cand not in used_handles[kind_code] and not is_bad(cand) and not is_bad(f"@{cand}"):
                used_handles[kind_code].add(cand)
                return cand
        raise shape_mod.ShapeExhaustedError("handle")

    # --- 2. Invent companies (`shape["orgs"]`) using existing company pools, stems & syllable reserve ---
    base_companies: list[tuple[str, str, str]] = [
        (cname, desk, cdom) for cname, desk, cdom, *_ in demo_showcase.COMPANIES[gen_lang]
    ]
    extra_demo_orgs = (
        ["Banco Exemplo", "Livraria Imaginária", "Operadora Fictícia", "Clínica Modelo",
         "Seguradora Teste", "Loja Inventada", "Escola de Idiomas Demo", "Imobiliária Exemplo", "Consultoria Exemplo"]
        if gen_lang == "pt"
        else list(base_demo.EN["companies"]) + ["Example Consulting"]
    )
    default_desk = "contato" if gen_lang == "pt" else "contact"
    desk_pool = (
        ("contato", "atendimento", "secretaria", "agendamento", "projetos", "fiscal", "escritorio",
         "locacao", "pedidos", "suporte", "reservas", "apolices")
        if gen_lang == "pt"
        else ("contact", "editorial", "registrar", "hello", "appointments", "projects", "tax",
              "office", "lettings", "orders", "info", "service", "policies", "support", "bookings")
    )
    seen_base_c = {c[0] for c in base_companies}
    for cname in extra_demo_orgs:
        if cname not in seen_base_c:
            seen_base_c.add(cname)
            base_companies.append((cname, default_desk, f"{base_demo.slug(cname).replace('.', '-')}.example"))

    org_prefixes_pt = ("Consultoria", "Editora", "Clínica", "Instituto", "Estúdio", "Contabilidade", "Imobiliária", "Livraria", "Banco", "Seguradora")
    org_suffixes_en = ("Consulting", "Press", "Clinic", "Institute", "Studio", "Accounting", "Realty", "Books", "Systems", "Bank")
    org_stems = org_prefixes_pt if gen_lang == "pt" else org_suffixes_en
    clean_org_stems = [st for st in org_stems if not is_bad(st)]
    clean_surnames = [sn for sn in last_pool if not is_bad(sn)]

    used_org_names: set[str] = set()
    used_org_domains: set[str] = set()
    orgs_gen: list[dict] = []

    def alloc_org_mail_for_domain(cdom: str, preferred_desk: str) -> tuple[str, str] | None:
        if is_bad(cdom):
            return None
        ordered_desks = (preferred_desk,) + tuple(d for d in desk_pool if d != preferred_desk)
        for d_loc in ordered_desks:
            if is_bad(d_loc):
                continue
            cand_mail = f"{d_loc}@{cdom}"
            if cand_mail not in used_emails and not is_bad(cand_mail):
                return d_loc, cand_mail
        for _ in range(160):
            d_loc = _seq_word(next_seq(), 3)
            if is_bad(d_loc):
                continue
            cand_mail = f"{d_loc}@{cdom}"
            if cand_mail not in used_emails and not is_bad(cand_mail):
                return d_loc, cand_mail
        return None

    for org_idx, org_shape in enumerate(shape["orgs"]):
        picked_org: tuple[str, str, str, str] | None = None
        for cname, desk, cdom in base_companies:
            if cname not in used_org_names and cdom not in used_org_domains and not is_bad(cname) and not is_bad(cdom):
                mail_pair = alloc_org_mail_for_domain(cdom, desk)
                if mail_pair is not None:
                    picked_org = (cname, mail_pair[0], cdom, mail_pair[1])
                    break
        if picked_org is None and clean_org_stems and clean_surnames:
            for attempt in range(400):
                surname = rnd.choice(clean_surnames)
                stem = clean_org_stems[(org_idx + attempt) % len(clean_org_stems)]
                cname = f"{stem} {surname}" if gen_lang == "pt" else f"{surname} {stem}"
                if cname in used_org_names or is_bad(cname):
                    continue
                cdom = f"{base_demo.slug(cname).replace('.', '-')}.example"
                if cdom in used_org_domains or is_bad(cdom):
                    continue
                mail_pair = alloc_org_mail_for_domain(cdom, default_desk)
                if mail_pair is not None:
                    picked_org = (cname, mail_pair[0], cdom, mail_pair[1])
                    break
        if picked_org is None:
            # Multi-form + syllable reserve: tries remaining stems + syllable, then two syllable words
            for r_i in range(500):
                n = next_seq()
                w1 = _seq_word(n, 3 if r_i < 380 else 4).capitalize()
                w2 = _seq_word(n * 7 + 5, 3 if r_i < 380 else 4).capitalize()
                if is_bad(w1) or is_bad(w2):
                    continue
                if r_i < 120 and clean_org_stems:
                    stem = clean_org_stems[(org_idx + r_i) % len(clean_org_stems)]
                    cname = f"{stem} {w1}" if gen_lang == "pt" else f"{w1} {stem}"
                    cdom = f"{w1.lower()}-{w2.lower()}.example"
                elif r_i < 420:
                    cname = f"{w1} {w2}"
                    cdom = f"{w1.lower()}-{w2.lower()}.example"
                else:
                    cname = f"{w1} {w2} {n}"
                    cdom = f"{w1.lower()}-{n}.example"
                if cname in used_org_names or cdom in used_org_domains or is_bad(cname) or is_bad(cdom):
                    continue
                mail_pair = alloc_org_mail_for_domain(cdom, default_desk)
                if mail_pair is not None:
                    picked_org = (cname, mail_pair[0], cdom, mail_pair[1])
                    break
        if picked_org is None:
            raise shape_mod.ShapeExhaustedError("organization")

        cname, desk, cdom, cmail = picked_org
        used_org_names.add(cname)
        used_org_domains.add(cdom)
        used_emails.add(cmail)
        fy_o = _parse_ym(org_shape.get("first_month"), int(owner_info["first_year"]), 1)
        ly_o = _parse_ym(org_shape.get("last_month"), int(owner_info["last_year"]), 12)
        orgs_gen.append({
            "pos": org_idx,
            "name": cname,
            "domain": cdom,
            "email": cmail,
            "by_year": dict(org_shape.get("by_year") or {}),
            "first_ym": fy_o,
            "last_ym": ly_o,
        })

    # --- 3. Select detailed people + proportional rest within `max_people` ---
    shaped_pessoas = [p for p in shape["people"] if p["kind"] == "pessoa"]
    shaped_lists = [p for p in shape["people"] if p["kind"] == "lista"]
    rest_info = shape["rest"]
    orig_people = int(shape["totals"]["people"])
    orig_messages = int(shape["totals"]["messages"])

    cap_people = max(shape_mod.MIN_PEOPLE, int(max_people))
    total_available_people = len(shaped_pessoas) + int(rest_info["people"])

    if total_available_people <= cap_people:
        kept_detailed = shaped_pessoas
        n_rest_budget = int(rest_info["people"])
    else:
        # Reserve up to 12% of the cap for `rest` layers if `rest` has people, while keeping all top/group members
        n_rest_budget = min(int(rest_info["people"]), max(0, min(180, cap_people // 8))) if rest_info["people"] > 0 else 0
        n_det_keep = max(shape_mod.MIN_PEOPLE, min(len(shaped_pessoas), cap_people - n_rest_budget))
        kept_detailed = shaped_pessoas[:n_det_keep]
        n_rest_budget = max(0, cap_people - len(kept_detailed))
        n_rest_budget = min(n_rest_budget, int(rest_info["people"]))

    # Synthesize lightweight `pessoa` specs for `n_rest_budget` proportionally across `rest["by_layer"]`
    synth_rest_specs: list[dict] = []
    if n_rest_budget > 0:
        layer_weights = [(lk, int(cnt)) for lk, cnt in sorted(rest_info["by_layer"].items()) if int(cnt) > 0]
        tot_rest_layers = sum(cnt for _, cnt in layer_weights) or 1
        allocated: list[tuple[str, int]] = []
        rem = n_rest_budget
        for idx_l, (lk, cnt) in enumerate(layer_weights):
            if idx_l == len(layer_weights) - 1:
                take = rem
            else:
                take = min(rem, max(1 if rem > 0 else 0, round(n_rest_budget * cnt / tot_rest_layers)))
            allocated.append((lk, take))
            rem -= take
        o_y0 = int(owner_info["first_year"])
        o_y1 = int(owner_info["last_year"])
        for lk, count_l in allocated:
            for _ in range(count_l):
                yr = str(rnd.randint(o_y0, max(o_y0, o_y1)))
                if lk == "conversou":
                    c_map = {yr: {"email": {"in": 1, "out": 1}}}
                    id_map, cds = {"email": 1}, ["agenda"]
                elif lk == "so_voce":
                    c_map = {yr: {"email": {"out": 1}}}
                    id_map, cds = {"email": 1}, []
                elif lk == "so_elas":
                    c_map = {yr: {"email": {"in": 1}}}
                    id_map, cds = {"email": 1}, []
                elif lk == "so_grupos":
                    c_map = {}
                    id_map, cds = {"phone": 1}, ["whatsapp"]
                elif lk == "so_listas":
                    c_map = {}
                    id_map, cds = {"email": 1}, []
                else:  # so_contatos
                    c_map = {}
                    id_map, cds = {"email": 1}, ["agenda"]
                synth_rest_specs.append({
                    "kind": "pessoa",
                    "layer": lk,
                    "today": 0,
                    "peak": 0,
                    "lang": gen_lang,
                    "has_story": False,
                    "in_agenda": "agenda" in cds,
                    "identities": id_map,
                    "cards": cds,
                    "roles": [],
                    "circles": [],
                    "groups": [],
                    "orgs": [],
                    "contact": c_map,
                    "first_month": f"{yr}-01-01",
                    "last_month": f"{yr}-12-01",
                })

    all_person_specs = list(kept_detailed) + synth_rest_specs
    n_det_kept = len(kept_detailed)

    # Safe cities & job titles pools
    def _city_pair_safe(city: str, country: str) -> bool:
        from . import places

        if _place_name_bad(city) or _place_name_bad(country):
            return False
        pl = places.resolve(city, country_hint=country)
        if pl is not None:
            if pl.city and _place_name_bad(pl.city):
                return False
            if pl.region and len(pl.region) >= 3 and _place_name_bad(pl.region):
                return False
        return True

    safe_cities = [
        (city, country) for city, country in demo_showcase.CITIES[gen_lang]
        if _city_pair_safe(city, country)
    ]
    titles_table = base_demo.TITLES if gen_lang == "pt" else base_demo.EN["titles"]
    extra_titles = {
        "colega": ["Editora", "Editor", "Redatora", "Coordenador editorial", "Pesquisadora"] if gen_lang == "pt"
        else ["Senior editor", "Managing editor", "Commissioning editor", "Editorial lead", "Writer"],
        "negocios": ["Diretora comercial", "Consultor", "Produtora", "Sócio"] if gen_lang == "pt"
        else ["Account director", "Partner", "Producer", "Principal consultant"],
    }

    # Build invented person records
    people_gen: list[dict] = []
    for pos, spec in enumerate(all_person_specs):
        roles = spec.get("roles") or []
        main_role = roles[0]["role"] if roles else "amigo"
        is_fam = any(r["role"] == "familia" for r in roles)
        p_lang = spec["lang"] if spec["lang"] in ("pt", "en", "it") else gen_lang
        full, first, last = pick_person_name(p_lang, is_family=is_fam, owner_surname=owner_last)

        linked_orgs = [orgs_gen[oi] for oi in spec.get("orgs", ()) if 0 <= oi < len(orgs_gen)]
        primary_org = linked_orgs[0] if linked_orgs else None

        # Which channels appear in 1-on-1 contact or group memberships?
        used_channels: set[str] = set()
        for ch_map in (spec.get("contact") or {}).values():
            used_channels.update(ch_map.keys())
        if pos < n_det_kept:
            for gi in spec.get("groups", ()):
                if 0 <= gi < len(shape["groups"]):
                    used_channels.add(shape["groups"][gi]["source"])

        id_counts = dict(spec.get("identities") or {})
        cards_set = set(spec.get("cards") or ())
        layer = spec["layer"]

        # Ensure required identities exist for every active channel and layer
        emails: list[str] = []
        n_em_want = int(id_counts.get("email", 0))
        if "email" in used_channels or layer in ("so_listas", "so_contatos") or primary_org is not None:
            n_em_want = max(1, n_em_want)
        if primary_org is not None:
            emails.append(alloc_email(first, last, primary_org["domain"]))
        for _ in range(len(emails), min(3, n_em_want)):
            dom = rnd.choice(base_demo.OLD_DOMAINS) if len(emails) >= 2 else mail_domains[(pos + len(emails)) % len(mail_domains)]
            emails.append(alloc_email(first, last, dom))

        need_phone = (
            int(id_counts.get("phone", 0)) > 0
            or int(id_counts.get("whatsapp", 0)) > 0
            or "whatsapp" in used_channels
            or "sms" in used_channels
            or "whatsapp" in cards_set
            or layer == "so_grupos"
        )
        phone = alloc_phone(p_lang) if need_phone else None

        handles: dict[str, str] = {}
        for h_kind in ("signal", "telegram", "linkedin", "facebook", "instagram", "twitter", "icq"):
            if int(id_counts.get(h_kind, 0)) > 0 or h_kind in used_channels or h_kind in cards_set:
                handles[h_kind] = alloc_handle(h_kind, first, last)

        if not emails and not phone and not handles:
            emails.append(alloc_email(first, last, mail_domains[pos % len(mail_domains)]))

        city, country = safe_cities[pos % len(safe_cities)] if safe_cities else (None, None)
        t_pool = [t_s for t_s in (titles_table.get(main_role) or extra_titles.get(main_role) or [""]) if not is_bad(t_s)]
        job_title = rnd.choice(t_pool) if t_pool else ""

        fy_p = _parse_ym(spec.get("first_month"), int(owner_info["first_year"]), 1)
        ly_p = _parse_ym(spec.get("last_month"), int(owner_info["last_year"]), 12)
        if fy_p > ly_p:
            fy_p, ly_p = ly_p, fy_p

        people_gen.append({
            "pos": pos,
            "spec": spec,
            "layer": layer,
            "arch": main_role if main_role in ("familia", "romance", "socio", "equipe", "colega", "academico", "amigo", "negocios", "prestador") else "conhecido",
            "lang": gen_lang,
            "name": full,
            "first": first,
            "last": last,
            "email": emails[0] if emails else None,
            "emails": emails,
            "phone": phone,
            "handles": handles,
            "cards": cards_set,
            "in_agenda": bool(spec["in_agenda"] or "agenda" in cards_set),
            "org": primary_org["name"] if primary_org else "",
            "org_domain": primary_org["domain"] if primary_org else None,
            "title": job_title,
            "city": city,
            "country": country,
            "birthday": f"{rnd.randint(1952, 1998)}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}",
            "first_ym": fy_p,
            "last_ym": ly_p,
            "roles": roles,
            "has_story": bool(spec["has_story"]),
            "sphere_label": "",
        })

    # --- 4. Invent group chats (`shape["groups"]`) & ensure `shape["circles"]` have raw backing ---
    base_group_titles_pt = [
        f"Família {owner_last}", "Colégio São Bento 92", "Turma Engenharia 96", "Laboratório de Redes",
        "Vôlei de domingo", "Clube de leitura", "Condomínio Jardim", "Comunidade Código Aberto",
        "Oficina de Dados Abertos", "Seminário do Farol",
    ]
    base_group_titles_en = [
        f"{owner_last} Family", "Oakridge High 92", "Engineering Class of 96", "Networks Lab",
        "Sunday volleyball", "Book club", "Garden Building", "Open Source Community",
        "Open Data Workshop", "Lighthouse Fellows",
    ]
    base_group_titles = base_group_titles_pt if gen_lang == "pt" else base_group_titles_en
    group_stems = (
        ("Turma", "Laboratório", "Oficina", "Condomínio", "Seminário", "Comunidade", "Clube")
        if gen_lang == "pt"
        else ("Class", "Lab", "Workshop", "Building", "Fellows", "Community", "Club")
    )
    clean_group_stems = [st for st in group_stems if not is_bad(st)]
    used_group_titles: set[str] = set()

    def alloc_group_title(idx_g: int, first_yr: int) -> str:
        for cand in base_group_titles:
            if cand not in used_group_titles and not is_bad(cand):
                used_group_titles.add(cand)
                return cand
        if clean_group_stems:
            for attempt in range(300):
                stem = clean_group_stems[(idx_g + attempt) % len(clean_group_stems)]
                if attempt < 180 and clean_surnames:
                    cand = f"{stem} {rnd.choice(clean_surnames)}"
                else:
                    cand = f"{stem} {first_yr} ({idx_g + 1})"
                if cand not in used_group_titles and not is_bad(cand):
                    used_group_titles.add(cand)
                    return cand
        for r_i in range(450):
            n = next_seq()
            w1 = _seq_word(n, 3 if r_i < 340 else 4).capitalize()
            w2 = _seq_word(n * 13 + 9, 3 if r_i < 340 else 4).capitalize()
            if is_bad(w1) or is_bad(w2):
                continue
            if r_i < 100 and clean_group_stems:
                stem = clean_group_stems[(idx_g + r_i) % len(clean_group_stems)]
                cand = f"{stem} {w1}"
            else:
                cand = f"{w1} {w2}"
            if cand not in used_group_titles and not is_bad(cand):
                used_group_titles.add(cand)
                return cand
        raise shape_mod.ShapeExhaustedError("group")

    groups_gen: list[dict] = []
    for g_idx, g_shape in enumerate(shape["groups"]):
        valid_members = [m for m in g_shape["members"] if 0 <= m < n_det_kept]
        yrs = {k: int(v) for k, v in (g_shape.get("by_year") or {}).items() if int(v) > 0}
        fy_g = min((int(y) for y in yrs), default=int(owner_info["first_year"]))
        g_title = alloc_group_title(g_idx, fy_g)
        src = g_shape["source"] if g_shape["source"] in ("whatsapp", "signal", "telegram", "facebook", "instagram", "linkedin", "icq") else "whatsapp"
        for m_pos in valid_members:
            pg = people_gen[m_pos]
            if not pg["sphere_label"]:
                pg["sphere_label"] = g_title
            # Ensure member holds an identity matching the group's messenger
            if src in ("signal", "telegram", "facebook", "instagram", "linkedin", "icq"):
                if src not in pg["handles"]:
                    pg["handles"][src] = alloc_handle(src, pg["first"], pg["last"])
            elif pg["phone"] is None:
                pg["phone"] = alloc_phone(pg["lang"])
        groups_gen.append({
            "source": src,
            "title": g_title,
            "members": valid_members,
            "by_year": yrs,
            "from_me": int(g_shape.get("from_me", 0)),
        })

    # Attach any `so_grupos` person not yet in a group to an existing group (or a new small group)
    so_grupos_orphans = [
        pg["pos"] for pg in people_gen
        if pg["layer"] == "so_grupos" and not any(pg["pos"] in gg["members"] for gg in groups_gen)
    ]
    if so_grupos_orphans:
        if groups_gen:
            for idx_o, p_pos in enumerate(so_grupos_orphans):
                gg = groups_gen[idx_o % len(groups_gen)]
                gg["members"].append(p_pos)
                src = gg["source"]
                pg = people_gen[p_pos]
                if src in ("signal", "telegram", "facebook", "instagram", "linkedin", "icq"):
                    pg["handles"].setdefault(src, alloc_handle(src, pg["first"], pg["last"]))
                elif pg["phone"] is None:
                    pg["phone"] = alloc_phone(pg["lang"])
        else:
            g_title = alloc_group_title(0, int(owner_info["first_year"]))
            for p_pos in so_grupos_orphans:
                if people_gen[p_pos]["phone"] is None:
                    people_gen[p_pos]["phone"] = alloc_phone(people_gen[p_pos]["lang"])
            groups_gen.append({
                "source": "whatsapp",
                "title": g_title,
                "members": so_grupos_orphans,
                "by_year": {owner_info["last_year"]: max(12, len(so_grupos_orphans) * 2)},
                "from_me": 3,
            })

    # Ensure every circle in `shape["circles"]` whose members don't already share a group chat gets one
    existing_member_sets = [frozenset(gg["members"]) for gg in groups_gen if len(gg["members"]) >= 4]
    for c_idx, c_shape in enumerate(shape["circles"]):
        c_members = [
            pg["pos"] for pg in people_gen[:n_det_kept]
            if c_idx in (pg["spec"].get("circles") or ())
        ]
        if len(c_members) < 5:
            continue
        c_set = frozenset(c_members)
        if any(len(c_set & es) / max(1, len(c_set)) >= 0.65 for es in existing_member_sets):
            continue
        src = c_shape["kind"] if c_shape["kind"] in ("whatsapp", "signal", "telegram") else "whatsapp"
        c_title = alloc_group_title(len(groups_gen) + c_idx, int(c_shape["first_year"]))
        for m_pos in c_members:
            pg = people_gen[m_pos]
            if not pg["sphere_label"]:
                pg["sphere_label"] = c_title
            if src in ("signal", "telegram"):
                pg["handles"].setdefault(src, alloc_handle(src, pg["first"], pg["last"]))
            elif pg["phone"] is None:
                pg["phone"] = alloc_phone(pg["lang"])
        yrs = {k: max(1, min(600, int(v))) for k, v in (c_shape.get("years") or {}).items() if int(v) > 0}
        if not yrs:
            yrs = {c_shape["last_year"]: max(40, len(c_members) * 4)}
        tot_c_msgs = sum(yrs.values())
        groups_gen.append({
            "source": src,
            "title": c_title,
            "members": c_members,
            "by_year": yrs,
            "from_me": max(4, tot_c_msgs // 5),
        })
        existing_member_sets.append(c_set)

    # --- 5. Compute message budget & proportional scaling (`max_messages`) ---
    cap_msgs = max(1000, int(max_messages))
    planned_1on1 = sum(
        int(v)
        for pg in people_gen
        for ch_map in (pg["spec"].get("contact") or {}).values()
        for dir_map in ch_map.values()
        for v in dir_map.values()
    )
    planned_orgs = sum(int(v) for og in orgs_gen for v in og["by_year"].values())
    planned_lists = sum(
        int(v)
        for ls in shaped_lists
        for ch_map in (ls.get("contact") or {}).values()
        for dir_map in ch_map.values()
        for v in dir_map.values()
    )
    planned_groups = sum(int(v) for gg in groups_gen for v in gg["by_year"].values())
    planned_so_listas = sum(1 for pg in people_gen if pg["layer"] == "so_listas")
    total_planned = planned_1on1 + planned_orgs + planned_lists + planned_groups + planned_so_listas

    msg_scale = min(1.0, (cap_msgs * 0.97) / total_planned) if total_planned > cap_msgs else 1.0

    def scale_cnt(n: int) -> int:
        if n <= 0:
            return 0
        if msg_scale >= 1.0:
            return n
        val = n * msg_scale
        whole = int(val)
        return whole + (1 if rnd.random() < (val - whole) else 0)

    # --- 6. Write raw tables in bulk (deferring `RAW_INDEXES` until after bulk insert for speed!) ---
    report(1, 6, "messages")
    dialogues = _safe_dialogues(gen_lang, seed, is_bad)
    email_pool = _safe_email_threads(gen_lang, dialogues, is_bad, seed=seed)

    raw_org_subjects = (
        ["Extrato mensal disponível", "Confirmação de agendamento", "Nota fiscal eletrônica",
         "Atualização do seu cadastro", "Resumo da sua solicitação"]
        if gen_lang == "pt"
        else ["Monthly statement ready", "Appointment confirmation", "Invoice receipt",
              "Account update notice", "Summary of your request"]
    )
    org_subjects = [s for s in raw_org_subjects if not is_bad(s)] or [t[0] for t in email_pool]
    raw_org_bodies = (
        ["Informamos que o comprovante referente a este mês já está disponível para consulta.",
         "Seu atendimento foi registrado conforme combinado.",
         "Encaminhamos o resumo atualizado do serviço contratado."]
        if gen_lang == "pt"
        else ["Your statement for this month is ready for your records.",
              "Your appointment has been confirmed as scheduled.",
              "Here is the updated summary for your account."]
    )
    org_bodies = [b for b in raw_org_bodies if not is_bad(b)] or [dialogues[0][0]]

    con = db.connect()
    con.executescript(db.RAW_SCHEMA)
    con.executescript(db.CARD_SCHEMA)
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.executemany(
        "INSERT INTO label_kinds VALUES (?, ?, 0)",
        [("Sent", "sent"), ("Inbox", "inbox"), ("Spam", "spam"), ("Drafts", "draft")],
    )
    con.executemany(
        "INSERT INTO me(email, source, n_sent, confirmed) VALUES (?, 'seed', 0, 1)",
        [(e,) for e in owner_emails],
    )

    addr_cache: dict[str, int] = {}

    def address_id(em: str) -> int:
        aid = addr_cache.get(em)
        if aid is None:
            aid = len(addr_cache) + 1
            addr_cache[em] = aid
        return aid

    for oe in owner_emails:
        address_id(oe)

    messages_rows: list[tuple] = []
    maddr_rows: list[tuple] = []
    label_rows: list[tuple] = []
    chat_rows: list[tuple] = []
    threads_1on1: dict[tuple[str, int], tuple[int, int]] = {}

    def one_to_one_thread(source: str, pg: dict) -> tuple[int, int] | None:
        key = (source, pg["pos"])
        cached = threads_1on1.get(key)
        if cached is not None:
            return cached
        if source in ("whatsapp", "sms"):
            if not pg["phone"]:
                pg["phone"] = alloc_phone(pg["lang"])
            ikind, ival = "phone", pg["phone"]
        elif source in pg["handles"]:
            ikind, ival = source, pg["handles"][source]
        else:
            pg["handles"][source] = alloc_handle(source, pg["first"], pg["last"])
            ikind, ival = source, pg["handles"][source]
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, NULL, 0)",
            (source, f"{source}-{pg['pos']}"),
        )
        member_iid = db.identity_id(con, ikind, ival)
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, member_iid))
        threads_1on1[key] = (cur.lastrowid, member_iid)
        return threads_1on1[key]

    msg_id = 0

    def append_email(
        sender_em: str, sender_nm: str | None,
        rcpt_em: str, rcpt_nm: str | None,
        ts: int, thrid: str, subj: str, body: str,
        *, mine: bool, list_id: str | None = None, reply_to_em: str | None = None,
    ) -> None:
        nonlocal msg_id
        msg_id += 1
        messages_rows.append((
            msg_id, f"g{msg_id}", thrid, f"<{msg_id}@demo.example>",
            ts, ts, subj, list_id, body, body, "plain", 0, len(body) + 400,
        ))
        maddr_rows.append((msg_id, address_id(sender_em), "from", sender_nm))
        maddr_rows.append((msg_id, address_id(rcpt_em), "to", rcpt_nm))
        if reply_to_em:
            maddr_rows.append((msg_id, address_id(reply_to_em), "reply_to", None))
        label_rows.append((msg_id, "Sent" if mine else "Inbox"))

    # 6a. 1-on-1 messages for `people_gen`
    voice_seconds_by_idx: dict[int, int] = {}
    for pg in people_gen:
        c_map = pg["spec"].get("contact") or {}
        wrote_person = 0
        got_person = 0
        first_channel = "email" if pg["email"] else "whatsapp"

        for yr_s, ch_map in c_map.items():
            yr = int(yr_s)
            for ch, dir_map in ch_map.items():
                first_channel = ch
                n_in = scale_cnt(int(dir_map.get("in", 0)))
                n_out = scale_cnt(int(dir_map.get("out", 0)))
                n_call = scale_cnt(int(dir_map.get("call", 0)))
                n_voice_in = scale_cnt(int(dir_map.get("voice_in", 0)))
                n_voice_out = scale_cnt(int(dir_map.get("voice_out", 0)))
                if n_in + n_out + n_call + n_voice_in + n_voice_out == 0:
                    continue

                if ch == "email":
                    if not pg["emails"]:
                        pg["emails"] = [alloc_email(pg["first"], pg["last"], mail_domains[pg["pos"] % len(mail_domains)])]
                        pg["email"] = pg["emails"][0]
                    em = pg["emails"][-1] if (len(pg["emails"]) > 1 and yr < 2010) else pg["emails"][0]
                    me_em = owner_emails[min(1, len(owner_emails) - 1)] if yr < 2010 else owner_emails[0]
                    # Interleave in/out in realistic 1..3-message threads
                    rem_in, rem_out = n_in, n_out
                    t_seq = 0
                    while rem_in > 0 or rem_out > 0:
                        t_seq += 1
                        base_ts = _ts_in_person_year(yr, pg["first_ym"], pg["last_ym"], rnd)
                        thrid = f"th-{pg['pos']}-{yr}-{t_seq}"
                        subj_base, turns = email_pool[(pg["pos"] * 7 + yr + t_seq) % len(email_pool)]
                        batch: list[bool] = []
                        for _ in range(min(3, rem_in + rem_out)):
                            if rem_in > 0 and (rem_out == 0 or (len(batch) % 2 == 0 and rem_in >= rem_out)):
                                batch.append(False)
                                rem_in -= 1
                            elif rem_out > 0:
                                batch.append(True)
                                rem_out -= 1
                        for k_idx, is_mine in enumerate(batch):
                            subj = ("Re: " if k_idx else "") + subj_base
                            body = turns[k_idx % len(turns)]
                            if is_mine:
                                append_email(me_em, owner_name, em, pg["name"], base_ts + k_idx * 3600, thrid, subj, body, mine=True)
                                wrote_person += 1
                            else:
                                append_email(em, pg["name"], me_em, owner_name, base_ts + k_idx * 3600, thrid, subj, body, mine=False)
                                got_person += 1
                else:
                    thr_source = "whatsapp" if ch == "sms" else ch
                    thr_pair = one_to_one_thread(thr_source, pg)
                    if thr_pair is None:
                        continue
                    tid, member_iid = thr_pair
                    rem_in, rem_out = n_in, n_out
                    s_seq = 0
                    while rem_in > 0 or rem_out > 0:
                        s_seq += 1
                        base_ts = _ts_in_person_year(yr, pg["first_ym"], pg["last_ym"], rnd)
                        dlg = dialogues[(pg["pos"] * 5 + yr + s_seq) % len(dialogues)]
                        n_chunk = min(4, rem_in + rem_out)
                        for k_idx in range(n_chunk):
                            if rem_in > 0 and (rem_out == 0 or (k_idx % 2 == 0 and rem_in >= rem_out)):
                                is_mine = False
                                rem_in -= 1
                                got_person += 1
                            else:
                                is_mine = True
                                rem_out -= 1
                                wrote_person += 1
                            chat_rows.append((
                                tid, base_ts + k_idx * 65, None if is_mine else member_iid,
                                int(is_mine), "text", dlg[k_idx % len(dlg)], 0, 0,
                            ))
                    for c_idx in range(n_call):
                        c_ts = _ts_in_person_year(yr, pg["first_ym"], pg["last_ym"], rnd)
                        is_mine = (c_idx % 2 == 1)
                        if is_mine:
                            wrote_person += 1
                        else:
                            got_person += 1
                        chat_rows.append((tid, c_ts, None if is_mine else member_iid, int(is_mine), "call", None, 0, 0))
                    for v_idx in range(n_voice_in + n_voice_out):
                        v_ts = _ts_in_person_year(yr, pg["first_ym"], pg["last_ym"], rnd)
                        is_mine = v_idx >= n_voice_in
                        if is_mine:
                            wrote_person += 1
                        else:
                            got_person += 1
                        voice_seconds_by_idx[len(chat_rows)] = rnd.randint(5, 95)
                        chat_rows.append((tid, v_ts, None if is_mine else member_iid, int(is_mine), "voice", None, 1, 0))

        # Guarantee exact layer preservation even under aggressive scaling (`msg_scale < 1`)!
        want_in = pg["layer"] in ("conversou", "so_elas")
        want_out = pg["layer"] in ("conversou", "so_voce")
        if (want_in and got_person == 0) or (want_out and wrote_person == 0):
            ts_fix = _ts_in_person_year(pg["last_ym"][0], pg["first_ym"], pg["last_ym"], rnd)
            if first_channel == "email" or (pg["email"] and first_channel not in ("whatsapp", "signal", "telegram")):
                em = pg["email"] or alloc_email(pg["first"], pg["last"], mail_domains[0])
                pg["email"] = em
                if em not in pg["emails"]:
                    pg["emails"].append(em)
                subj_base, turns = email_pool[pg["pos"] % len(email_pool)]
                if want_in and got_person == 0:
                    append_email(em, pg["name"], owner_emails[0], owner_name, ts_fix, f"fix-{pg['pos']}", subj_base, turns[0], mine=False)
                if want_out and wrote_person == 0:
                    append_email(owner_emails[0], owner_name, em, pg["name"], ts_fix + 1800, f"fix-{pg['pos']}", f"Re: {subj_base}", turns[-1], mine=True)
            else:
                tid, member_iid = one_to_one_thread(first_channel if first_channel != "sms" else "whatsapp", pg)
                dlg = dialogues[pg["pos"] % len(dialogues)]
                if want_in and got_person == 0:
                    chat_rows.append((tid, ts_fix, member_iid, 0, "text", dlg[0], 0, 0))
                if want_out and wrote_person == 0:
                    chat_rows.append((tid, ts_fix + 90, None, 1, "text", dlg[1], 0, 0))

    # 6b. Relayed list-only people (`so_listas`: `wrote=0, got=0, groups=0, cards=0, emails>0`)
    has_so_listas = any(pg["layer"] == "so_listas" for pg in people_gen)
    relay_sender = "noreply@docs-relay.example"
    if has_so_listas and (
        is_bad("noreply") or is_bad("docs-relay.example") or is_bad(relay_sender) or relay_sender in used_emails
    ):
        relay_sender = ""
        for _ in range(300):
            n = next_seq()
            rl_loc = _seq_word(n, 3)
            rl_dom = f"{_seq_word(n * 5 + 1, 3)}.example"
            cand_rel = f"{rl_loc}@{rl_dom}"
            if not is_bad(rl_loc) and not is_bad(rl_dom) and not is_bad(cand_rel) and cand_rel not in used_emails:
                relay_sender = cand_rel
                break
        if not relay_sender:
            raise shape_mod.ShapeExhaustedError("email")
    if has_so_listas:
        used_emails.add(relay_sender)
    via_suffix = " (via Docs)" if not is_bad("Docs") else ""
    for pg in people_gen:
        if pg["layer"] != "so_listas":
            continue
        em = pg["email"] or alloc_email(pg["first"], pg["last"], mail_domains[0])
        pg["email"] = em
        pg["emails"] = [em]
        pg["cards"] = set()
        pg["in_agenda"] = False
        ts_rel = _ts_in_person_year(pg["last_ym"][0], pg["first_ym"], pg["last_ym"], rnd)
        subj_base, turns = email_pool[pg["pos"] % len(email_pool)]
        append_email(
            relay_sender, f"{pg['name']}{via_suffix}",
            owner_emails[0], owner_name,
            ts_rel, f"rel-{pg['pos']}", subj_base, turns[0],
            mine=False, reply_to_em=em,
        )

    # 6c. Companies (`orgs_gen`)
    for og in orgs_gen:
        yrs = og["by_year"] or {owner_info["last_year"]: 2}
        for yr_s, raw_n in yrs.items():
            yr = int(yr_s)
            cnt = max(1, scale_cnt(int(raw_n)))
            for k in range(cnt):
                ts = _ts_in_person_year(yr, og["first_ym"], og["last_ym"], rnd)
                subj = org_subjects[(og["pos"] + k) % len(org_subjects)]
                body = org_bodies[(og["pos"] + k) % len(org_bodies)]
                append_email(
                    og["email"], og["name"], owner_emails[0], owner_name,
                    ts, f"org-{og['pos']}-{yr}-{k}", subj, body, mine=False,
                )

    # 6d. Mailing lists (`shaped_lists`)
    active_sender_people = [pg for pg in people_gen if pg["email"] and pg["layer"] == "conversou"] or people_gen[:5]
    def_list_dom = "listas.example" if gen_lang == "pt" else "lists.example"
    for l_idx, ls in enumerate(shaped_lists):
        l_local = f"lista-{l_idx + 1}" if gen_lang == "pt" else f"list-{l_idx + 1}"
        l_dom = def_list_dom
        l_email = f"{l_local}@{l_dom}"
        if l_email in used_emails or is_bad(l_local) or is_bad(l_dom) or is_bad(l_email):
            picked_list_mail = None
            for r_i in range(400):
                n = next_seq()
                cand_loc = _seq_word(n, 3)
                if is_bad(cand_loc):
                    continue
                cand_dom = def_list_dom if (r_i < 80 and not is_bad(def_list_dom)) else f"{_seq_word(n * 3 + 5, 3)}.example"
                if is_bad(cand_dom):
                    continue
                cand_em = f"{cand_loc}@{cand_dom}"
                if cand_em not in used_emails and not is_bad(cand_em):
                    picked_list_mail = (cand_loc, cand_dom, cand_em)
                    break
            if picked_list_mail is None:
                raise shape_mod.ShapeExhaustedError("list")
            l_local, l_dom, l_email = picked_list_mail
        used_emails.add(l_email)
        l_disp = f"Lista {l_idx + 1}" if gen_lang == "pt" else f"List {l_idx + 1}"
        if is_bad(l_disp):
            l_disp = l_local.capitalize()
        list_hdr = f"<{l_local}.{l_dom}>"
        c_map = ls.get("contact") or {owner_info["last_year"]: {"email": {"in": 2}}}
        for yr_s, ch_map in c_map.items():
            yr = int(yr_s)
            n_m = max(1, scale_cnt(sum(int(v) for dm in ch_map.values() for v in dm.values())))
            for k in range(n_m):
                sp = active_sender_people[(l_idx + k) % len(active_sender_people)]
                if not sp["email"]:
                    continue
                lo, hi = _month_bounds(max(1990, min(base_demo.NOW.year, yr)), (k % 12) + 1)
                ts = rnd.randint(lo, hi)
                subj_base, turns = email_pool[(l_idx + k) % len(email_pool)]
                append_email(
                    sp["email"], sp["name"], l_email, l_disp,
                    ts, f"ml-{l_idx}-{yr}", subj_base, turns[k % len(turns)],
                    mine=False, list_id=list_hdr,
                )

    # 6e. Owed-reply threads (3 recent unanswered questions so Ask's owed-replies query works)
    owed_candidates = [pg for pg in people_gen[:40] if pg["layer"] == "conversou" and pg["phone"]]
    now_ts = int(base_demo.NOW.timestamp())
    owed_line = (
        "Consegue me confirmar depois se aquela data funciona pra você?"
        if gen_lang == "pt"
        else "Could you let me know when you have a moment if those dates work for you?"
    )
    if is_bad(owed_line):
        owed_line = dialogues[0][0]
    for ow_idx, pg in enumerate(owed_candidates[:3]):
        tid, member_iid = one_to_one_thread("whatsapp", pg)
        chat_rows.append((tid, now_ts - (35 + ow_idx * 5) * 86400, member_iid, 0, "text", owed_line, 0, 0))

    # 6f. Group chats (`groups_gen`)
    for g_idx, gg in enumerate(groups_gen):
        src = gg["source"]
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, ?, 1)",
            (src, f"grp-{g_idx}", gg["title"]),
        )
        gid = cur.lastrowid
        m_iids: list[int] = []
        for m_pos in gg["members"]:
            pg = people_gen[m_pos]
            if src in ("signal", "telegram", "facebook", "instagram", "linkedin", "icq") and src in pg["handles"]:
                m_iids.append(db.identity_id(con, src, pg["handles"][src]))
            elif pg["phone"]:
                m_iids.append(db.identity_id(con, "phone", pg["phone"]))
        uniq_iids = sorted(set(m_iids))
        if uniq_iids:
            con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(gid, iid) for iid in uniq_iids])
        tot_raw_g = sum(gg["by_year"].values())
        mine_ratio = min(0.45, max(0.08, gg["from_me"] / tot_raw_g)) if (tot_raw_g > 0 and gg["from_me"] > 0) else 0.2
        for yr_s, raw_cnt in gg["by_year"].items():
            yr = max(1990, min(base_demo.NOW.year, int(yr_s)))
            cnt = max(1, scale_cnt(int(raw_cnt)))
            for k in range(cnt):
                lo, hi = _month_bounds(yr, (k % 12) + 1)
                ts = rnd.randint(lo, hi)
                dlg = dialogues[(g_idx + k) % len(dialogues)]
                is_mine = (not uniq_iids) or (rnd.random() < mine_ratio)
                sender = None if is_mine else uniq_iids[(g_idx + k) % len(uniq_iids)]
                chat_rows.append((gid, ts, sender, int(is_mine), "text", dlg[k % len(dlg)], 0, 0))

    # No message is written at a second whose digits read as a number of the source.
    free_seconds: dict[int, int] = {}

    def free_second(ts: int) -> int:
        got = free_seconds.get(ts)
        if got is None:
            got = free_seconds[ts] = _free_second(ts, is_bad)
        return got

    if avoid is not None:
        messages_rows = [(*r[:4], free_second(r[4]), free_second(r[5]), *r[6:]) for r in messages_rows]
        chat_rows = [(r[0], free_second(r[1]), *r[2:]) for r in chat_rows]

    # Flush addresses, messages, chat_messages, then build indexes once!
    con.executemany(
        "INSERT INTO addresses(id, email, domain) VALUES (?, ?, ?)",
        [(aid, em, em.split("@", 1)[1]) for em, aid in sorted(addr_cache.items(), key=lambda kv: kv[1])],
    )
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, list_id,"
        " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        messages_rows,
    )
    con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, ?)", maddr_rows)
    con.executemany("INSERT INTO message_labels VALUES (?, ?)", label_rows)
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(idx + 1, *row) for idx, row in enumerate(chat_rows)],
    )
    if voice_seconds_by_idx:
        con.executemany(
            "INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)"
            " VALUES (?, 'voice', NULL, NULL, NULL, NULL, ?)",
            [(idx + 1, secs) for idx, secs in sorted(voice_seconds_by_idx.items())],
        )
    con.executescript(db.RAW_INDEXES)

    # 6g. Contact cards & social events
    vcf_name = "contatos.vcf" if gen_lang == "pt" else "contacts.vcf"
    social_rows: list[tuple] = []
    for pg in people_gen:
        if pg["layer"] == "so_listas":
            continue
        ph_entry = [("phone", pg["phone"], "cell", pg["phone"])] if pg["phone"] else []
        em_entries = [("email", em, "", em) for em in pg["emails"]]
        all_id_entries = em_entries + ph_entry + [(hk, hv, "", "") for hk, hv in sorted(pg["handles"].items())]

        # Join multi-identity people onto a card whenever `in_agenda` or >1 identity exists so they stay 1 person!
        if pg["in_agenda"] or len(all_id_entries) > 1 or pg["layer"] == "so_contatos":
            db.add_card(
                con, "agenda" if pg["in_agenda"] or not pg["cards"] else next(iter(pg["cards"])),
                vcf_name,
                all_id_entries,
                name=pg["name"], given=pg["first"], family=pg["last"],
                org=pg["org"] or None, title=pg["title"] or None,
                birthday=pg["birthday"] if rnd.random() < 0.5 else None,
                city=pg["city"], country=pg["country"], categories="[]",
            )
        if pg["phone"] and ("whatsapp" in pg["cards"] or not pg["in_agenda"]):
            db.add_card(con, "whatsapp", "ChatStorage.sqlite", ph_entry,
                        name=pg["name"] if pg["in_agenda"] else "",
                        nickname=pg["first"] if pg["in_agenda"] else pg["name"])
        for h_kind, h_val in sorted(pg["handles"].items()):
            if h_kind == "linkedin":
                extra = [("email", pg["email"], "linkedin", pg["email"])] if pg["email"] else []
                db.add_card(con, "linkedin", "Connections.csv", [("linkedin", h_val, "", "")] + extra,
                            name=pg["name"], org=pg["org"] or None, title=pg["title"] or None)
            elif h_kind in ("signal", "telegram"):
                db.add_card(con, h_kind, h_kind, [(h_kind, h_val, "", "")] + ph_entry, name=pg["name"])
            elif h_kind == "icq":
                extra = [("email", pg["email"], "icq", "")] if pg["email"] else []
                db.add_card(con, "icq", "contacts", [("icq", h_val, "", "")] + extra,
                            name=pg["name"], given=pg["first"], family=pg["last"])
            else:
                db.add_card(con, h_kind, h_kind, [(h_kind, h_val, "", "")], name=pg["name"])
            if h_kind in ("facebook", "twitter", "instagram"):
                iid = db.identity_id(con, h_kind, h_val)
                ev_kind = "friend" if h_kind == "facebook" else "follow"
                lo, _ = _month_bounds(pg["first_ym"][0], pg["first_ym"][1])
                social_rows.append((h_kind, ev_kind, lo + 86400, iid, "mutual" if h_kind == "facebook" else "out", 0, None))

    if social_rows:
        con.executemany(
            "INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            social_rows,
        )
    for src_code in shape["totals"]["by_source"]:
        if src_code not in ("email", "gmail"):
            db.set_meta(con, f"imported_at:{src_code}", now_ts - 86400 * 3)
    db.set_meta(con, "ingested_at", now_ts - 86400 * 5)
    con.commit()

    # --- 7. Real identity derivation & people assembly ---
    report(2, 6, "building_people")
    identity._derive(con)
    con.close()
    with contextlib.redirect_stdout(io.StringIO()) if quiet else contextlib.nullcontext():
        people_mod.build_people()

    # --- 8. Map invented entities back to built `people.id`, `uid`, `anchor` ---
    report(3, 6, "roles_and_circles")
    con = db.connect()
    ident_to_person: dict[tuple[str, str], tuple[int, str]] = {}
    for ikind, ival, pid, uid in con.execute(
        "SELECT i.kind, i.value, p.id, p.uid FROM identities i"
        " JOIN person_identities pi ON pi.identity_id = i.id"
        " JOIN people p ON p.id = pi.person_id WHERE p.is_me = 0"
    ):
        ident_to_person[(ikind, ival)] = (int(pid), uid)

    min_anchor_of: dict[int, int] = dict(
        con.execute("SELECT person_id, MIN(identity_id) FROM person_identities GROUP BY person_id").fetchall()
    )

    person_index: dict[int, tuple[int, str, int]] = {}
    for pg in people_gen:
        found = None
        if pg["email"]:
            found = ident_to_person.get(("email", pg["email"]))
        if found is None and pg["phone"]:
            found = ident_to_person.get(("phone", pg["phone"]))
        if found is None:
            for hk, hv in pg["handles"].items():
                if (found := ident_to_person.get((hk, hv))) is not None:
                    break
        if found is not None:
            pid, uid = found
            anchor = min_anchor_of.get(pid)
            if anchor is not None:
                person_index[pg["pos"]] = (pid, uid, int(anchor))

    org_anchors: set[int] = set()
    for og in orgs_gen:
        found = ident_to_person.get(("email", og["email"]))
        if found is not None and (anc := min_anchor_of.get(found[0])) is not None:
            org_anchors.add(int(anc))

    # Populate `person_org` strictly from `shape` (`orgs` -> 0.96, `people` -> <= 0.14)
    con.executescript(
        "CREATE TABLE IF NOT EXISTS person_org (anchor INTEGER PRIMARY KEY, p REAL NOT NULL,"
        " model TEXT NOT NULL, created_at INTEGER)"
    )
    live_ts = int(time.time())
    org_prob_rows = [(anc, 0.96, "gemma4:26b-a4b-it-q8_0", live_ts) for anc in sorted(org_anchors)]
    for _pos, (_pid, _uid, anc) in person_index.items():
        if anc not in org_anchors:
            org_prob_rows.append((anc, round(rnd.uniform(0.01, 0.13), 3), "gemma4:26b-a4b-it-q8_0", live_ts))
    con.executemany("INSERT OR REPLACE INTO person_org VALUES (?, ?, ?, ?)", org_prob_rows)
    con.commit()
    with contextlib.redirect_stdout(io.StringIO()):
        closeness.build(con)

    # Populate `person_tags` & `profile_overrides` respecting `p["roles"]` from `shape`
    from . import classify, tags

    tags._schema(con)
    classify.ensure_schema(con)
    all_model_tags = ("familia", "socio", "romance", "academico", "prestador", "equipe", "colega", "negocios")
    tag_rows: list[tuple] = []
    override_rows: list[tuple] = []
    for pg in people_gen:
        idx_entry = person_index.get(pg["pos"])
        if idx_entry is None or not pg["roles"]:
            continue
        _pid, _uid, anchor = idx_entry
        role_map = {r["role"]: r["when"] for r in pg["roles"]}
        model_hits = {rk: rw for rk, rw in role_map.items() if rk in all_model_tags}
        if model_hits:
            for tg in all_model_tags:
                if tg in model_hits:
                    prob = round(rnd.uniform(0.84, 0.96), 3)
                    p_cur = 0.91 if model_hits[tg] in ("hoje", "sempre") else 0.12
                else:
                    prob = round(rnd.uniform(0.01, 0.08), 3)
                    p_cur = None
                tag_rows.append((anchor, tg, prob, p_cur, "qwen3.8:latest", "demo", live_ts))
        owner_roles = {
            rk: ("passado" if rw == "passado" else "atual")
            for rk, rw in role_map.items()
            if rk in ("amigo", "conhecido", "familia", "romance", "socio")
        }
        if "amigo" in role_map or "conhecido" in role_map or (pg["pos"] < 40 and owner_roles):
            rel_first = next(iter(owner_roles))
            override_rows.append((anchor, rel_first, json.dumps(owner_roles), None))

    if tag_rows:
        con.executemany("INSERT OR REPLACE INTO person_tags VALUES (?, ?, ?, ?, ?, ?, ?)", tag_rows)
    if override_rows:
        con.executemany(
            "INSERT OR REPLACE INTO profile_overrides(anchor, relation, roles, note) VALUES (?, ?, ?, ?)",
            override_rows,
        )
    con.commit()
    with contextlib.redirect_stdout(io.StringIO()):
        closeness.build(con)

    # Mark recent arrivals in `identity_seen` so `#/news` works cleanly
    con.execute("DELETE FROM identity_seen")
    con.execute("INSERT INTO identity_seen(identity_id, first_seen) SELECT id, NULL FROM identities")
    db.set_meta(con, db.SEEN_INIT_KEY, max(now_ts, live_ts) - 14 * 86400)
    con.commit()

    # --- 9. Optional understanding & action layers (stories, topics, deliverability, photos, campaigns) ---
    report(4, 6, "stories_and_topics")
    filled = _write_disguised_layers(con, people_gen, person_index, dialogues, rnd, gen_lang, is_bad, seed, next_seq)

    with contextlib.redirect_stdout(io.StringIO()):
        circles.build(con, thread_weight=circles.OWNER_THREAD_WEIGHT, name_with_model=False)
        roles_estimate.build(con, quiet=True)
        relations.build(con, quiet=True)

    # Add one clean invented owner list so `#/lists` can be demonstrated
    raw_list_candidates = (
        [("Vôlei e viagens", ["vôlei", "viagem"]), ("Leituras e edição", ["livro", "capítulo"]), ("Encontros e café", ["café", "almoço"])]
        if gen_lang == "pt"
        else [("Volleyball and travel", ["volleyball", "cottage"]), ("Books and publishing", ["chapter", "novel"]), ("Coffee catch-ups", ["coffee", "lunch"])]
    )
    made_list = False
    for lname, lwords in raw_list_candidates:
        if not is_bad(lname) and not any(is_bad(w) for w in lwords):
            made = lists.create(con, lname, lwords)
            for item in lists.suggestions(con, made["id"])["items"][:5]:
                lists.set_member(con, made["id"], item["pid"], True)
            made_list = True
            break
    if not made_list:
        for _ in range(120):
            n = next_seq()
            w1 = _seq_word(n, 3)
            w2 = _seq_word(n * 5 + 3, 3)
            lname = f"{w1.capitalize()} {w2}"
            if not is_bad(w1) and not is_bad(w2) and not is_bad(lname):
                lists.create(con, lname, [w1])
                break

    text_index.sync(con)
    con.commit()

    # --- 10. Keyword search index (`memoria.db`), zero vectors, zero Ollama ---
    report(5, 6, "search_index")
    memoria.index(con=con, quiet=True)

    actual_people = int(con.execute("SELECT COUNT(*) FROM people WHERE is_me = 0 AND kind = 'pessoa'").fetchone()[0])
    actual_ranked = int(con.execute("SELECT COUNT(*) FROM closeness").fetchone()[0])
    actual_emails = len(messages_rows)
    actual_chat = len(chat_rows)
    actual_messages = actual_emails + actual_chat

    if orig_people > cap_people or orig_messages > cap_msgs or msg_scale < 1.0 or len(kept_detailed) < len(shaped_pessoas):
        scaled = {
            "people": [orig_people, actual_people],
            "messages": [orig_messages, actual_messages],
        }
    else:
        scaled = None

    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    report(6, 6, "done")
    return {
        "people": actual_people,
        "ranked": actual_ranked,
        "emails": actual_emails,
        "chat": actual_chat,
        "messages": actual_messages,
        "lang": gen_lang,
        "region": owner_region,
        "scaled": scaled,
        "optional": filled,
    }


def _safe_story_for(
    lang: str, pg: dict, fy: int, py: int, ly: int, close_band: str,
    is_bad: Callable[[str], bool], next_seq: Callable[[], int],
) -> str:
    txt = demo_showcase._story_text(lang, pg, fy, py, ly, close_band)
    if not is_bad(txt):
        return txt
    # Fallback parameterized by the newly invented person's own name and years so zero sentences collide
    first = pg["first"]
    where = pg.get("org") or pg.get("sphere_label") or ("conversas diretas" if lang == "pt" else "direct threads")
    if lang == "pt":
        p1 = f"Histórico com {first} iniciado em {fy}, reunindo trocas ligadas a {where}."
        p2 = f"O ritmo mais frequente de mensagens entre vocês apareceu em {py}, atravessando projetos e avisos."
        p3 = (
            f"Em {ly}, o contato com {first} permanece próximo e recorrente."
            if close_band in ("proximos", "presentes")
            else f"O último registro direto com {first} data de {ly}."
        )
    else:
        p1 = f"Correspondence with {first} starting in {fy}, centred around {where}."
        p2 = f"Your busiest stretch of exchanges took place in {py} across projects and updates."
        p3 = (
            f"As of {ly}, contact with {first} stays active and regular."
            if close_band in ("proximos", "presentes")
            else f"The latest direct exchange with {first} was recorded in {ly}."
        )
    fallback = f"{p1}\n\n{p2}\n\n{p3}"
    if not is_bad(fallback):
        return fallback
    for _ in range(120):
        n = next_seq()
        cand = f"{first} ({fy}–{py})\n\n{_seq_word(n, 3).capitalize()} ({ly})."
        if not is_bad(cand):
            return cand
    raise shape_mod.ShapeExhaustedError("story")


def _pick_safe_text(candidates: tuple[str, ...], is_bad: Callable[[str], bool], next_seq: Callable[[], int], kind: str) -> str:
    for cand in candidates:
        if cand and not is_bad(cand):
            return cand
    for _ in range(200):
        n = next_seq()
        w1 = _seq_word(n, 3).capitalize()
        w2 = _seq_word(n * 5 + 3, 3)
        cand = f"{w1} {w2}"
        if not is_bad(w1) and not is_bad(w2) and not is_bad(cand):
            return cand
    raise shape_mod.ShapeExhaustedError(kind)


def _write_disguised_campaigns(
    con: sqlite3.Connection, campaigns_mod, people_gen: list[dict],
    person_index: dict[int, tuple[int, str, int]], dialogues: list[list[str]],
    lang: str, is_bad: Callable[[str], bool], seed: int, next_seq: Callable[[], int],
) -> None:
    def_title, def_url, def_body, def_second = (
        ("Por que voltei a escrever cartas", "https://blog.demo.example/voltar-as-cartas",
         "Um ensaio sobre cartas, atenção e conversas que pedem tempo.", "Reencontros de fim de ano")
        if lang == "pt"
        else base_demo.EN["campaign"]
    )
    title = _pick_safe_text(
        (def_title, f"Notas de leitura {seed}" if lang == "pt" else f"Reading notes {seed}"),
        is_bad, next_seq, "campaign",
    )
    url = ""
    for cand_u in (def_url, f"https://notas-{seed}.example/ensaio"):
        if not is_bad(cand_u):
            url = cand_u
            break
    if not url:
        for _ in range(200):
            n = next_seq()
            w1, w2 = _seq_word(n, 3), _seq_word(n * 7 + 1, 3)
            cand_u = f"https://{w1}.example/{w2}"
            if not is_bad(w1) and not is_bad(w2) and not is_bad(cand_u):
                url = cand_u
                break
    if not url:
        raise shape_mod.ShapeExhaustedError("campaign")
    body = _pick_safe_text((def_body, dialogues[0][0]), is_bad, next_seq, "campaign")
    second = _pick_safe_text(
        (def_second, f"Conversas {seed}" if lang == "pt" else f"Catching up {seed}"),
        is_bad, next_seq, "campaign",
    )

    art_id = campaigns_mod.create(con, title, "artigo", url=url, body=body, language=lang)
    _rec_id = campaigns_mod.create(con, second, "reconectar", language=lang)

    by_uid = {person_index[pg["pos"]][1]: pg for pg in people_gen if pg["pos"] in person_index}
    ranked = con.execute(
        "SELECT p.uid, c.today, c.peak FROM closeness c JOIN people p ON p.id = c.person_id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' ORDER BY c.today DESC"
    ).fetchall()
    now_ts = int(base_demo.NOW.timestamp())
    close = [r for r in ranked if r[1] >= 20][:10]
    faded = [r for r in ranked if r[1] < 8 and r[2] >= 12][:12]
    rows = []
    subj = _pick_safe_text(
        ("Um texto que escrevi" if lang == "pt" else "Something I wrote", title),
        is_bad, next_seq, "campaign",
    )
    for tier, grp in (("proximos", close), ("reconectar", faded)):
        for n_i, (uid, today, _peak) in enumerate(grp):
            pg = by_uid.get(uid)
            if not pg or not pg["email"]:
                continue
            reason = f"proximidade {today:.0f}" if lang == "pt" else f"closeness {today:.0f}"
            draft_cand = (
                f"Oi, {pg['first']}! Lembrei das nossas conversas e deixei este texto aqui: {url}"
                if lang == "pt"
                else f"Hi {pg['first']}! Thought of our conversations and wanted to share this: {url}"
            )
            if is_bad(draft_cand):
                draft_cand = _pick_safe_text((f"{pg['first']}: {url}", url), is_bad, next_seq, "campaign")
            status = "enviado" if (tier == "proximos" and n_i == 0) else "sugerido"
            rows.append((
                art_id, uid, tier, round(0.9 - n_i * 0.03, 3),
                json.dumps([reason], ensure_ascii=False),
                "email", pg["email"], draft_cand, status, now_ts - n_i * 3600,
                subj, lang, "gemma4:26b-a4b-it-q8_0",
            ))
    if rows:
        con.executemany(
            "INSERT OR REPLACE INTO campaign_people"
            "(campaign_id, uid, tier, score, reasons, channel, address, draft, status,"
            " updated_at, subject, language, draft_model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        sent = [(r[1], r[9], r[5], art_id) for r in rows if r[8] == "enviado"]
        if sent:
            con.executemany("INSERT INTO contact_log(uid, ts, channel, campaign_id) VALUES (?, ?, ?, ?)", sent)
    con.commit()


def _write_disguised_layers(
    con: sqlite3.Connection,
    people_gen: list[dict],
    person_index: dict[int, tuple[int, str, int]],
    dialogues: list[list[str]],
    rnd: random.Random,
    lang: str,
    is_bad: Callable[[str], bool],
    seed: int,
    next_seq: Callable[[], int],
) -> list[str]:
    from . import campaigns, closeness, deliverability, embed, interactions, photos, resolve, story, topics

    filled: list[str] = []
    now_ts = int(time.time())
    interactions.build(con, quiet=True)
    filled.append("interactions")

    # Deliverability (`email_status`)
    con.executescript(deliverability.SCHEMA)
    last_in_map: dict[str, int] = dict(
        con.execute(
            "SELECT a.email, MAX(m.ts) FROM addresses a"
            " JOIN message_addresses x ON x.address_id = a.id AND x.role = 'from'"
            " JOIN messages m ON m.id = x.message_id GROUP BY a.email"
        ).fetchall()
    )
    d_rows = []
    for pg in people_gen:
        for k_idx, em in enumerate(pg["emails"]):
            last_in = last_in_map.get(em)
            if any(d in em for d in base_demo.OLD_DOMAINS):
                st, rl = ("dead", "no_domain") if rnd.random() < 0.6 else ("dead", "bounce")
            elif last_in and last_in > now_ts - 3 * 365 * 86400:
                st, rl = "active", "inbound"
            elif k_idx < len(pg["emails"]) - 1:
                st, rl = "stale", "superseded"
            elif last_in:
                st, rl = "valid", "ok"
            else:
                st, rl = "unknown", "no_history"
            d_rows.append((em, st, rl, deliverability.RULES.get(rl, rl), last_in, None, None, now_ts))
    if d_rows:
        con.executemany("INSERT OR REPLACE INTO email_status VALUES (?, ?, ?, ?, ?, ?, ?, ?)", d_rows)
    filled.append("email_status")

    # Topics (strictly in `lang`, skipping any topic label flagged by `avoid`)
    topics.ensure_schema(con)
    blank = bytes(embed.DIM * 4)
    db.set_meta(con, "topics_fit_space", embed.SPACE)
    raw_topics = demo_showcase.SHOWCASE_TOPICS[lang]
    safe_topics: list[tuple[str, tuple[str, ...]]] = []
    for idx_t, (lbl, archs) in enumerate(raw_topics, start=1):
        use_lbl = _pick_safe_text(
            (lbl, f"tema {idx_t}" if lang == "pt" else f"topic {idx_t}"),
            is_bad, next_seq, "topic",
        )
        safe_topics.append((use_lbl, archs))
        shash = f"disg-{lang}-{idx_t}"
        con.execute(
            "INSERT OR REPLACE INTO topic_clusters(id, label, size, centroid, sample_hash, is_noise, p_subject,"
            " model, label_lang) VALUES (?, ?, ?, ?, ?, 0, 0.92, 'demo', ?)",
            (idx_t, use_lbl, rnd.randint(120, 1800), blank, shash, lang),
        )
        con.execute(
            "INSERT OR REPLACE INTO topic_labels(sample_hash, label, is_noise, p_subject, model, label_lang)"
            " VALUES (?, ?, 0, 0.92, 'demo', ?)",
            (shash, use_lbl, lang),
        )
    pt_rows = []
    for pg in people_gen:
        idx_entry = person_index.get(pg["pos"])
        if idx_entry is None:
            continue
        fits = [k for k, (_lbl, archs) in enumerate(safe_topics, start=1) if pg["arch"] in archs] or [1, 4]
        picked = rnd.sample(fits, min(len(fits), rnd.randint(1, 3)))
        weights = sorted((rnd.random() + 0.2 for _ in picked), reverse=True)
        tot_w = sum(weights) or 1.0
        pt_rows.extend((idx_entry[1], k, round(w / tot_w, 3)) for k, w in zip(picked, weights))
    if pt_rows:
        con.executemany("INSERT OR REPLACE INTO person_topics VALUES (?, ?, ?)", pt_rows)
    db.set_meta(con, "topics_built_at", now_ts)
    db.set_meta(con, "topics_label_lang", lang)
    filled.append("topics")

    # Duplicate candidates (rule pass only, capped to <= 20 pairs)
    resolve.generate(con)
    pending_ids = [
        r[0] for r in con.execute(
            "SELECT id FROM match_candidates WHERE status = 'pending' ORDER BY prior DESC, id ASC"
        )
    ]
    if len(pending_ids) > 16:
        con.executemany("DELETE FROM match_candidates WHERE id = ?", [(cid,) for cid in pending_ids[16:]])
    filled.append("match_candidates")

    # Campaigns
    _write_disguised_campaigns(con, campaigns, people_gen, person_index, dialogues, lang, is_bad, seed, next_seq)
    filled.append("campaigns")

    # Stories: honour `has_story` from `shape`, or top 25 closest if source had no stories yet
    with contextlib.suppress(sqlite3.Error):
        con.executescript(story.SCHEMA)
        cols = [r[1] for r in con.execute("PRAGMA table_info(person_story)")]
        by_pid = {person_index[pg["pos"]][0]: pg for pg in people_gen if pg["pos"] in person_index}
        any_shaped_stories = any(pg["has_story"] for pg in people_gen)
        c_rows = con.execute(
            "SELECT p.id, p.uid, c.today, c.peak, c.first_day, c.last_day, c.peak_from"
            " FROM closeness c JOIN people p ON p.id = c.person_id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
            " ORDER BY MAX(c.today, c.peak * 0.6) DESC, c.today DESC"
        ).fetchall()
        s_rows = []
        for rank_i, (pid, uid, c_today, c_peak, first_day, last_day, peak_from) in enumerate(c_rows):
            pg = by_pid.get(int(pid))
            if pg is None:
                continue
            if any_shaped_stories:
                if not pg["has_story"]:
                    continue
            elif rank_i >= 25:
                break
            fy = int((first_day or "2015")[:4])
            ly = int((last_day or "2026")[:4])
            py = int((peak_from or str((fy + ly) // 2))[:4])
            c_band = closeness.circle(c_today, c_peak)
            txt = _safe_story_for(lang, pg, fy, py, ly, c_band, is_bad, next_seq)
            vals = {
                "uid": uid,
                "text": txt,
                "model": "gemma4:26b-a4b-it-q8_0",
                "input_hash": "demo",
                "updated_at": now_ts,
                "created_at": now_ts,
                "language": lang,
                "lang": lang,
                "flags": "[]",
            }
            s_rows.append(tuple(vals.get(c) for c in cols))
        if s_rows:
            con.executemany(f"INSERT OR REPLACE INTO person_story VALUES ({', '.join('?' * len(cols))})", s_rows)
        filled.append("person_story")

    base_demo._write_demo_photos(con, photos, now_ts)
    filled.append("photos")
    con.commit()
    return filled
