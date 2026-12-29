"""JSON endpoints for the `#/places` world-map screen and People place filters.

Applies the exact same scope (`scope=known|all` + `people_list_everyone`), temperature circle,
and role rules as `web.data.people_list_page` so every country, city, "só provável", and
"sem lugar conhecido" count matches the `#/people` list to the single person.
"""

from __future__ import annotations

import contextlib
import sqlite3

from .. import closeness, kinds, places, settings
from . import data


def _ensure_tables(con) -> set[str]:
    have = data.tables(con)
    if "people" not in have:
        return have
    with contextlib.suppress(sqlite3.OperationalError):
        kinds.ensure(con)
    if "person_place" not in have:
        with contextlib.suppress(sqlite3.OperationalError):
            places.ensure(con)
            have = data.tables(con)
    return have


def summary(
    con,
    *,
    scope: str = "known",
    circle_key: str = "",
    role: str = "",
) -> dict:
    """Aggregate geographical distribution of people for `#/places`."""
    pref_everyone = bool(settings.get("people_list_everyone"))
    known_only = (scope != "all") and (not pref_everyone)
    effective_scope = "known" if known_only else "all"

    have = _ensure_tables(con)
    if "people" not in have:
        return {
            "total_people": 0,
            "with_place": 0,
            "sure_count": 0,
            "likely_count": 0,
            "unknown_count": 0,
            "scope": effective_scope,
            "stored_out": 0,
            "stored_in": 0,
            "everyone_pref": pref_everyone,
            "countries": [],
            "cities": [],
        }

    has_closeness = "closeness" in have
    c_join = (
        "LEFT JOIN closeness c ON c.person_id = p.id"
        if has_closeness
        else "LEFT JOIN (SELECT NULL AS person_id, NULL AS today, NULL AS peak) c ON 0"
    )
    other_where: list[str] = ["p.is_me = 0", data.PERSON_ONLY]
    other_args: list = []

    circles_map = closeness.circles_sql()
    if circle_key in circles_map:
        other_where.append(circles_map[circle_key])
    elif circle_key == "ranking":
        other_where.append("c.person_id IS NOT NULL")
    elif circle_key == "fora":
        other_where.append("c.person_id IS NULL")

    if role:
        roles_all = data.roles_by_person(con)
        if role == "sem_papel":
            other_where.append("p.id NOT IN (SELECT value FROM json_each(?))")
            other_args.append(data._ids(set(roles_all) | data.said_none(con, roles=roles_all)))
        else:
            holders = [pid for pid, rlist in roles_all.items() if any(data.role_name(r["tag"]) == role for r in rlist)]
            other_where.append("p.id IN (SELECT value FROM json_each(?))")
            other_args.append(data._ids(holders))

    known_sql, known_args = kinds.known_where(con, "p")
    where = [*other_where, known_sql] if known_only else list(other_where)
    args = [*other_args, *known_args] if known_only else list(other_args)

    other_sql = " AND ".join(other_where)
    stored_count = int(
        con.execute(
            f"SELECT COUNT(*) FROM people p {c_join} WHERE {other_sql} AND NOT ({known_sql})",
            [*other_args, *known_args],
        ).fetchone()[0]
    )

    where_sql = " AND ".join(where)
    total_people = int(con.execute(f"SELECT COUNT(*) FROM people p {c_join} WHERE {where_sql}", args).fetchone()[0])

    if "person_place" not in have or total_people == 0:
        return {
            "total_people": total_people,
            "with_place": 0,
            "sure_count": 0,
            "likely_count": 0,
            "unknown_count": total_people,
            "scope": effective_scope,
            "stored_out": stored_count if known_only else 0,
            "stored_in": 0 if known_only else stored_count,
            "everyone_pref": pref_everyone,
            "countries": [],
            "cities": [],
        }

    # Aggregate country and city distributions in two indexed SQL queries
    country_rows = con.execute(
        f"""
        SELECT pp.country,
               COUNT(*) AS cnt,
               SUM(CASE WHEN pp.confidence >= ? THEN 1 ELSE 0 END) AS sure_cnt,
               COUNT(DISTINCT CASE WHEN pp.city IS NOT NULL AND pp.city != '' THEN pp.city END) AS cities_cnt
        FROM people p {c_join}
        JOIN person_place pp ON pp.person_id = p.id
        WHERE {where_sql}
        GROUP BY pp.country
        """,
        [places.SURE_CONFIDENCE, *args],
    ).fetchall()

    city_rows = con.execute(
        f"""
        SELECT pp.country,
               MAX(COALESCE(pp.region, '')) AS reg,
               pp.city,
               COUNT(*) AS cnt,
               SUM(CASE WHEN pp.confidence >= ? THEN 1 ELSE 0 END) AS sure_cnt,
               AVG(pp.lat) AS lat,
               AVG(pp.lon) AS lon
        FROM people p {c_join}
        JOIN person_place pp ON pp.person_id = p.id
        WHERE {where_sql} AND pp.city IS NOT NULL AND pp.city != ''
        GROUP BY pp.country, pp.city
        """,
        [places.SURE_CONFIDENCE, *args],
    ).fetchall()

    countries: list[dict] = []
    with_place = 0
    sure_total = 0
    for cc, cnt, s_cnt, c_cnt in country_rows:
        cnt_i = int(cnt)
        s_i = int(s_cnt or 0)
        l_i = cnt_i - s_i
        with_place += cnt_i
        sure_total += s_i
        clat, clon = places.country_centroid(cc)
        cname = places.country_name(cc)
        countries.append({
            "country": cc,
            "name": cname,
            "count": cnt_i,
            "sure": s_i,
            "likely": l_i,
            "cities_count": int(c_cnt or 0),
            "lat": clat,
            "lon": clon,
        })
    countries.sort(key=lambda x: (-x["count"], x["name"]))

    cities: list[dict] = []
    for cc, reg, city, cnt, s_cnt, lat, lon in city_rows:
        cnt_i = int(cnt)
        s_i = int(s_cnt or 0)
        l_i = cnt_i - s_i
        cname = places.country_name(cc)
        disp_city = places.city_name(cc, city)
        cities.append({
            "country": cc,
            "country_name": cname,
            "region": reg or None,
            "city": city,
            "name": disp_city,
            "label": places.format_place(cc, reg or None, city),
            "count": cnt_i,
            "sure": s_i,
            "likely": l_i,
            "lat": round(float(lat or 0.0), 4),
            "lon": round(float(lon or 0.0), 4),
        })
    cities.sort(key=lambda x: (-x["count"], x["name"], x["country_name"]))

    return {
        "total_people": total_people,
        "with_place": with_place,
        "sure_count": sure_total,
        "likely_count": with_place - sure_total,
        "unknown_count": max(0, total_people - with_place),
        "scope": effective_scope,
        "stored_out": stored_count if known_only else 0,
        "stored_in": 0 if known_only else stored_count,
        "everyone_pref": pref_everyone,
        "countries": countries,
        "cities": cities,
    }


def filters(con, *, scope: str = "known") -> dict:
    """Lightweight country and city lists for the People screen's Country and City filters."""
    base = summary(con, scope=scope)
    return {
        "scope": base["scope"],
        "unknown_count": base["unknown_count"],
        "likely_count": base["likely_count"],
        "countries": [
            {"country": c["country"], "name": c["name"], "count": c["count"]}
            for c in base["countries"]
        ],
        "cities": [
            {
                "country": c["country"],
                "country_name": c["country_name"],
                "city": c["city"],
                "name": c["name"],
                "label": c["label"],
                "count": c["count"],
            }
            for c in base["cities"]
        ],
    }


def world() -> dict:
    """Embedded Natural Earth 1:110m country outlines."""
    return places.world_shapes()


def suggest(query_text: str) -> dict:
    """Offline autocomplete suggestions for the Profile place correction field."""
    return {"items": places.suggest((query_text or "")[:80], limit=8)}
