"""Calibration of duplicate-match probabilities from the owner's own decisions.

The hand-tuned prior in resolve.py is a starting point: on a real archive, some slices
(two e-mails with the same common name) are almost always different people, while others
(a social profile and a phone number with the same full name) are almost always one person.

This module learns a small L2-regularised logistic regression on the structured features
already stored in `match_candidates.features`, plus the sorted pair of identity kinds
(`email+email`, `linkedin+phone`, ...), trained exclusively on the owner's `link_decisions`.

Safety and honesty rules:
- With few decisions, nothing changes: training requires at least MIN_TOTAL decided pairs
  (with at least MIN_CLASS positives and MIN_CLASS negatives), and each pair only receives a
  calibrated probability when both its evidence kind and its identity-kind pair have at least
  MIN_SLICE owner decisions.
- Thresholds are measured on out-of-fold cross-validation predictions, never guessed:
  * `low_cutoff`: highest p <= 0.40 whose OOF negative predictive value reaches the configured
    precision (default 95%) with at least MIN_CUTOFF_SUPPORT OOF examples. Pairs below it leave
    the queue as "provavelmente diferentes".
  * `high_cutoff`: lowest p >= 0.70 whose OOF positive predictive value reaches the configured
    precision (default 98%) with at least MIN_CUTOFF_SUPPORT OOF examples. Pairs above it
    qualify for automatic merging ONLY when the owner turns on `review_calib_auto_merge`
    (off by default), and always appear in "O sistema juntou" with a reason and undo.
- Incremental by input hash: if the owner's decisions, settings, and candidate set did not
  change, training is skipped.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter

import numpy as np

from . import db, i18n, settings
from .i18n import N_

VERSION = "1"
MIN_TOTAL = 30
MIN_CLASS = 10
MIN_SLICE = 5
MIN_CUTOFF_SUPPORT = 10
FOLDS = 5
C = 0.5
MAX_LOW_CUTOFF = 0.40
MIN_HIGH_CUTOFF = 0.70

SCHEMA = """
CREATE TABLE IF NOT EXISTS match_calibration (
    candidate_id INTEGER PRIMARY KEY,
    p_cal REAL NOT NULL,
    band TEXT NOT NULL,           -- low | mid | high
    reason TEXT,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS match_calibration_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    input_hash TEXT NOT NULL,
    active INTEGER NOT NULL,
    n_pos INTEGER NOT NULL,
    n_neg INTEGER NOT NULL,
    auc REAL,
    brier REAL,
    low_cutoff REAL,
    high_cutoff REAL,
    metrics_json TEXT,
    updated_at INTEGER
);
"""

_BASE_NAMES = (
    "prior_logit", "has_judge", "judge_logit",
    "log_mutual", "mutual_ratio", "log_shared_groups",
    "log_carriers", "log_expected", "log_first_count", "log_written_n",
    "ev_written", "ev_name", "ev_first_only", "ev_local_part",
    "rel_same", "rel_contained", "rel_other_middle", "rel_first_only", "rel_local_part",
    "names_agree", "names_clash", "names_profile_clash", "names_unknown", "names_other_middle",
    "written_strong", "written_chat", "written_email",
    "rarity_rare", "rarity_uncommon", "rarity_usual", "rarity_common",
    "complementary", "parallel_chats", "sequence", "same_org_domain", "same_org_name",
    "country_match", "country_clash", "suffix_clash", "conflict", "ambiguous",
    "local_full", "local_initial",
)

_FEATURE_PT = {
    "prior_logit": N_("pontuação das regras"),
    "judge_logit": N_("opinião do modelo local"),
    "log_mutual": N_("contatos em comum"),
    "mutual_ratio": N_("contatos em comum acima do acaso"),
    "log_shared_groups": N_("grupos em comum"),
    "ev_written": N_("contato escrito na conversa"),
    "ev_name": N_("nome igual ou parecido"),
    "ev_first_only": N_("só primeiro nome"),
    "ev_local_part": N_("nome no e-mail"),
    "rel_same": N_("mesmo nome completo"),
    "rel_contained": N_("um nome dentro do outro"),
    "rel_other_middle": N_("outro nome do meio"),
    "names_agree": N_("nomes compatíveis"),
    "written_strong": N_("contato citado só por um lado"),
    "rarity_rare": N_("nome raro"),
    "rarity_uncommon": N_("nome pouco comum"),
    "complementary": N_("canais complementares"),
    "sequence": N_("conversas em sequência"),
    "same_org_domain": N_("mesmo domínio de empresa"),
    "same_org_name": N_("mesma empresa"),
    "country_match": N_("mesmo país"),
    "local_full": N_("nome inteiro no e-mail"),
    "local_initial": N_("iniciais no e-mail"),
}
_FEATURE_MSGIDS = frozenset(_FEATURE_PT.values())
_KIND_MSGIDS = frozenset({N_("e-mail"), N_("telefone")})


def localize_reason(reason: str | None) -> str | None:
    """Translate the technical calibration breakdown for `title` tooltips while keeping stored rows in PT."""
    if not reason or i18n.current() == i18n.DEFAULT:
        return reason
    pos_prefix = "calibrado nas suas decisões: "
    neg_prefix = "calibrado como diferentes: "
    if reason.startswith(pos_prefix):
        positive, raw_tail = True, reason[len(pos_prefix):]
    elif reason.startswith(neg_prefix):
        positive, raw_tail = False, reason[len(neg_prefix):]
    else:
        return reason
    parts = []
    for item in raw_tail.split(" · "):
        if item in _FEATURE_MSGIDS:
            parts.append(i18n.t(item))
        elif " × " in item:
            parts.append(" × ".join(i18n.t(p) if p in _KIND_MSGIDS else p for p in item.split(" × ")))
        else:
            parts.append(item)
    signals = " · ".join(parts)
    if positive:
        return i18n.t("calibrado nas suas decisões: {signals}", signals=signals)
    return i18n.t("calibrado como diferentes: {signals}", signals=signals)


def ensure_schema(con) -> None:
    db.ddl(con, SCHEMA)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _logit(p: float) -> float:
    p = min(0.995, max(0.005, float(p)))
    return math.log(p / (1.0 - p))


def _logit_arr(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-4, 1.0 - 1e-4)
    return np.log(p / (1.0 - p)).reshape(-1, 1)


def _extract_base(f: dict, prior: float, p_judge: float | None) -> list[float]:
    written = f.get("written") or {}
    channels = written.get("channels") or ()
    rarity = f.get("rarity") or {}
    same_app = f.get("same_app") or {}
    mutual = float(f.get("mutual") or 0)
    expected = max(0.2, float(f.get("mutual_expected") or 0.2))
    ev = f.get("evidence") or ""
    rel = f.get("relation") or ""
    names = f.get("names") or "unknown"
    rcls = rarity.get("class") or ""
    same_org = f.get("same_org") or ""
    country = f.get("country") or ""
    lform = f.get("local_form") or ""
    return [
        _logit(prior if prior is not None else 0.5),
        1.0 if p_judge is not None else 0.0,
        _logit(p_judge) if p_judge is not None else 0.0,
        math.log1p(max(0.0, mutual)),
        min(20.0, max(0.0, mutual) / expected),
        math.log1p(max(0.0, float(f.get("shared_groups") or 0))),
        math.log1p(max(0.0, float(rarity.get("carriers") or 0))),
        math.log1p(max(0.0, float(rarity.get("expected") or 0))),
        math.log1p(max(0.0, float(f.get("first_count") or 0))),
        math.log1p(max(0.0, float(written.get("n") or 0))),
        1.0 if ev == "written" else 0.0,
        1.0 if ev == "name" else 0.0,
        1.0 if ev == "first_only" else 0.0,
        1.0 if ev == "local_part" else 0.0,
        1.0 if rel == "same" else 0.0,
        1.0 if rel == "contained" else 0.0,
        1.0 if rel == "other_middle" else 0.0,
        1.0 if rel == "first_only" else 0.0,
        1.0 if rel == "local_part" else 0.0,
        1.0 if names == "agree" else 0.0,
        1.0 if names == "clash" else 0.0,
        1.0 if names == "profile_clash" else 0.0,
        1.0 if names == "unknown" else 0.0,
        1.0 if names == "other_middle" else 0.0,
        1.0 if written.get("strong") else 0.0,
        1.0 if "chat" in channels else 0.0,
        1.0 if "email" in channels else 0.0,
        1.0 if rcls == "rare" else 0.0,
        1.0 if rcls == "uncommon" else 0.0,
        1.0 if rcls == "usual" else 0.0,
        1.0 if rcls == "common" else 0.0,
        1.0 if f.get("complementary") else 0.0,
        1.0 if "parallel" in same_app.values() else 0.0,
        1.0 if "sequence" in same_app.values() else 0.0,
        1.0 if same_org == "domain" else 0.0,
        1.0 if same_org == "org" else 0.0,
        1.0 if country == "match" else 0.0,
        1.0 if country == "clash" else 0.0,
        1.0 if f.get("suffix_clash") else 0.0,
        1.0 if f.get("conflict") else 0.0,
        1.0 if f.get("ambiguous") else 0.0,
        1.0 if lform == "full" else 0.0,
        1.0 if lform == "initial" else 0.0,
    ]


def _vectorize(records: list[dict], kind_pairs: list[str]) -> tuple[np.ndarray, list[str]]:
    kp_index = {kp: i for i, kp in enumerate(kind_pairs)}
    names = list(_BASE_NAMES) + [f"kp:{kp}" for kp in kind_pairs] + ["kp:other"]
    X = np.zeros((len(records), len(names)), dtype=float)
    base_len = len(_BASE_NAMES)
    for row_i, rec in enumerate(records):
        X[row_i, :base_len] = _extract_base(rec["features"], rec["prior"], rec["p_judge"])
        idx = kp_index.get(rec["kind_pair"])
        X[row_i, base_len + (idx if idx is not None else len(kind_pairs))] = 1.0
    return X, names


def _measure_cutoffs(oof: np.ndarray, y: np.ndarray, low_target: float, high_target: float,
                     min_support: int = MIN_CUTOFF_SUPPORT) -> tuple[float | None, float | None, dict]:
    """Choose low and high probability cutoffs directly from out-of-fold CV precision."""
    low_cutoff: float | None = None
    low_stats: dict = {}
    grid_low = sorted({round(float(v), 4) for v in oof if v <= MAX_LOW_CUTOFF})
    for t in reversed(grid_low):
        mask = oof <= t
        n = int(mask.sum())
        if n < min_support:
            continue
        npv = float((y[mask] == 0).mean())
        if npv >= low_target:
            low_cutoff = t
            low_stats = {"n": n, "npv": round(npv, 4)}
            break

    high_cutoff: float | None = None
    high_stats: dict = {}
    grid_high = sorted({round(float(v), 4) for v in oof if v >= MIN_HIGH_CUTOFF})
    for t in grid_high:
        mask = oof >= t
        n = int(mask.sum())
        if n < min_support:
            continue
        ppv = float((y[mask] == 1).mean())
        if ppv >= high_target:
            high_cutoff = t
            high_stats = {"n": n, "ppv": round(ppv, 4)}
            break

    if low_cutoff is not None and high_cutoff is not None and low_cutoff >= high_cutoff:
        high_cutoff, high_stats = None, {}
    return low_cutoff, high_cutoff, {"low": low_stats, "high": high_stats}


def _explain(pipe, x: np.ndarray, names: list[str], kind_pair_label: str, positive: bool) -> str:
    """Short Portuguese summary of the top signals behind a calibrated score."""
    scaler, lr = pipe.named_steps["standardscaler"], pipe.named_steps["logisticregression"]
    contrib = scaler.transform(x[None])[0] * lr.coef_[0]
    scored = []
    for name, val in zip(names, contrib):
        if (val > 0.15 if positive else val < -0.15):
            if name.startswith("kp:"):
                label = kind_pair_label
            else:
                label = _FEATURE_PT.get(name)
            if label:
                scored.append((abs(float(val)), label))
    scored.sort(reverse=True)
    top = list(dict.fromkeys(label for _, label in scored))[:3]
    if positive:
        return "calibrado nas suas decisões: " + (" · ".join(top) if top else kind_pair_label)
    return "calibrado como diferentes: " + (" · ".join(top) if top else kind_pair_label)


def _load_records(con) -> tuple[list[dict], list[dict], dict[tuple[int, int], bool]]:
    from . import resolve

    ident_kind = dict(con.execute("SELECT id, kind FROM identities")) if _has(con, "identities") else {}
    decisions: dict[tuple[int, int], bool] = {}
    if _has(con, "link_decisions"):
        for a, b, same in con.execute("SELECT a, b, same FROM link_decisions"):
            decisions[(min(a, b), max(a, b))] = bool(same)
    decided: list[dict] = []
    to_score: list[dict] = []
    rows = con.execute(
        "SELECT id, ident_a, ident_b, features, prior, p_judge, status FROM match_candidates ORDER BY id"
    ).fetchall()
    for cid, ia, ib, features_json, prior, p_judge, status in rows:
        try:
            f = json.loads(features_json) if features_json else {}
        except ValueError:
            f = {}
        kpair = resolve.ident_kind_pair(ident_kind.get(ia), ident_kind.get(ib))
        rec = {
            "id": cid, "ident_a": ia, "ident_b": ib, "features": f,
            "features_json": features_json or "{}",
            "prior": float(prior or 0.5), "p_judge": p_judge,
            "status": status, "evidence": f.get("evidence") or "other",
            "kind_pair": kpair,
        }
        key = (min(ia, ib), max(ia, ib))
        verdict = decisions.get(key)
        if verdict is None and status in ("confirmed", "rejected"):
            verdict = status == "confirmed"
        if verdict is not None:
            rec["y"] = 1 if verdict else 0
            decided.append(rec)
        if status in ("pending", "auto"):
            to_score.append(rec)
    return decided, to_score, decisions


def _input_hash(decided: list[dict], to_score: list[dict], low_prec: int, high_prec: int) -> str:
    h = hashlib.sha256()
    h.update(f"{VERSION}|{low_prec}|{high_prec}|".encode())
    for rec in decided:
        h.update(
            f"D:{rec['ident_a']}:{rec['ident_b']}:{rec['y']}:{rec['prior']:.4f}:"
            f"{'' if rec['p_judge'] is None else round(float(rec['p_judge']), 4)}:"
            f"{rec['kind_pair']}:{rec['features_json']}\n".encode()
        )
    for rec in to_score:
        h.update(
            f"S:{rec['id']}:{rec['prior']:.4f}:"
            f"{'' if rec['p_judge'] is None else round(float(rec['p_judge']), 4)}:"
            f"{rec['kind_pair']}:{rec['features_json']}\n".encode()
        )
    return h.hexdigest()[:24]


def train_and_score(con, force: bool = False, min_total: int = MIN_TOTAL,
                    min_class: int = MIN_CLASS, min_slice: int = MIN_SLICE,
                    min_support: int = MIN_CUTOFF_SUPPORT) -> dict:
    """Train the logistic calibration model on `link_decisions` with stratified CV and score
    pending/auto candidates. Incremental by input hash; does nothing when decisions are scarce."""
    from . import resolve

    if not _has(con, "match_candidates"):
        return {"active": False, "reused": False, "scored": 0}
    ensure_schema(con)
    low_prec = int(settings.get("review_calib_low_precision"))
    high_prec = int(settings.get("review_calib_high_precision"))
    decided, to_score, _ = _load_records(con)
    digest = _input_hash(decided, to_score, low_prec, high_prec)

    prev = con.execute(
        "SELECT input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json"
        " FROM match_calibration_state WHERE id = 1"
    ).fetchone()
    if not force and prev and prev[0] == digest:
        return {
            "active": bool(prev[1]), "reused": True, "n_pos": prev[2], "n_neg": prev[3],
            "auc": prev[4], "brier": prev[5], "low_cutoff": prev[6], "high_cutoff": prev[7],
            "scored": con.execute("SELECT COUNT(*) FROM match_calibration").fetchone()[0],
        }

    now = int(time.time())
    y = np.asarray([r["y"] for r in decided], dtype=int)
    n_pos = int(y.sum()) if len(y) else 0
    n_neg = int(len(y) - n_pos)

    if len(decided) < min_total or n_pos < min_class or n_neg < min_class:
        con.execute("DELETE FROM match_calibration")
        con.execute(
            "INSERT OR REPLACE INTO match_calibration_state"
            " (id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
            " VALUES (1, ?, 0, ?, ?, NULL, NULL, NULL, NULL, ?, ?)",
            (digest, n_pos, n_neg, json.dumps({"reason": "poucas decisões"}), now),
        )
        con.commit()
        return {"active": False, "reused": False, "n_pos": n_pos, "n_neg": n_neg, "scored": 0}

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss, roc_auc_score
    from sklearn.model_selection import StratifiedKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    ev_counts = Counter(r["evidence"] for r in decided)
    kp_counts = Counter(r["kind_pair"] for r in decided)
    known_kp = sorted(kp for kp, n in kp_counts.items() if n >= min_slice)

    X_train, feat_names = _vectorize(decided, known_kp)

    def make_model():
        return make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=1000))

    k = min(FOLDS, n_pos, n_neg)
    oof = np.zeros(len(decided), dtype=float)
    for tr, va in StratifiedKFold(n_splits=k, shuffle=True, random_state=0).split(X_train, y):
        m = make_model().fit(X_train[tr], y[tr])
        oof[va] = m.predict_proba(X_train[va])[:, 1]

    # Optional Platt calibration on OOF predictions, kept only when it improves Brier score.
    raw_brier = float(brier_score_loss(y, oof))
    platt = LogisticRegression(C=1.0, max_iter=500).fit(_logit_arr(oof), y)
    oof_platt = platt.predict_proba(_logit_arr(oof))[:, 1]
    platt_brier = float(brier_score_loss(y, oof_platt))
    use_platt = platt_brier < raw_brier
    oof_cal = oof_platt if use_platt else oof
    brier = platt_brier if use_platt else raw_brier
    auc = float(roc_auc_score(y, oof_cal))

    low_cutoff, high_cutoff, cut_stats = _measure_cutoffs(
        oof_cal, y, low_prec / 100.0, high_prec / 100.0, min_support=min_support
    )
    full_model = make_model().fit(X_train, y)

    eligible = [r for r in to_score if ev_counts[r["evidence"]] >= min_slice and kp_counts[r["kind_pair"]] >= min_slice]
    scored_rows = []
    if eligible:
        X_pred, _ = _vectorize(eligible, known_kp)
        raw_p = full_model.predict_proba(X_pred)[:, 1]
        probs = platt.predict_proba(_logit_arr(raw_p))[:, 1] if use_platt else raw_p
        for rec, p_val, x_row in zip(eligible, probs, X_pred):
            p_float = round(float(p_val), 4)
            if low_cutoff is not None and p_float <= low_cutoff:
                band = "low"
            elif high_cutoff is not None and p_float >= high_cutoff:
                band = "high"
            else:
                band = "mid"
            kp_label = resolve._kind_pair_label(rec["kind_pair"])
            reason = _explain(full_model, x_row, feat_names, kp_label, positive=p_float >= 0.5)
            scored_rows.append((rec["id"], p_float, band, reason, now))

    metrics = {
        "auc": round(auc, 4),
        "brier": round(brier, 4),
        "platt": use_platt,
        "cutoffs": cut_stats,
        "ev_slices": dict(ev_counts),
        "kp_slices": dict(kp_counts),
        "scored": len(scored_rows),
        "low": sum(1 for r in scored_rows if r[2] == "low"),
        "mid": sum(1 for r in scored_rows if r[2] == "mid"),
        "high": sum(1 for r in scored_rows if r[2] == "high"),
    }

    con.execute("DELETE FROM match_calibration")
    if scored_rows:
        con.executemany("INSERT INTO match_calibration VALUES (?, ?, ?, ?, ?)", scored_rows)
    con.execute(
        "INSERT OR REPLACE INTO match_calibration_state"
        " (id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
        " VALUES (1, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)",
        (digest, n_pos, n_neg, round(auc, 4), round(brier, 4), low_cutoff, high_cutoff,
         json.dumps(metrics, ensure_ascii=False), now),
    )
    con.commit()
    return {
        "active": True, "reused": False, "n_pos": n_pos, "n_neg": n_neg,
        "auc": round(auc, 4), "brier": round(brier, 4),
        "low_cutoff": low_cutoff, "high_cutoff": high_cutoff,
        "scored": len(scored_rows),
        "low": metrics["low"], "mid": metrics["mid"], "high": metrics["high"],
    }


def state(con) -> dict | None:
    """Summary of the latest calibration state, or None when never built."""
    if not _has(con, "match_calibration_state"):
        return None
    row = con.execute(
        "SELECT active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at"
        " FROM match_calibration_state WHERE id = 1"
    ).fetchone()
    if row is None:
        return None
    metrics = {}
    try:
        metrics = json.loads(row[7]) if row[7] else {}
    except ValueError:
        pass
    return {
        "active": bool(row[0]), "n_pos": row[1], "n_neg": row[2],
        "auc": row[3], "brier": row[4], "low_cutoff": row[5], "high_cutoff": row[6],
        "metrics": metrics, "updated_at": row[8],
    }


def scores(con) -> dict[int, tuple[float, str, str | None]]:
    """candidate_id -> (p_cal, band, reason), empty dict when calibration is inactive or missing."""
    st = state(con)
    if not st or not st["active"] or not _has(con, "match_calibration"):
        return {}
    return {
        cid: (float(p_cal), band, reason)
        for cid, p_cal, band, reason in con.execute(
            "SELECT candidate_id, p_cal, band, reason FROM match_calibration"
        )
    }
