"""HTTP routes for demonstration mode: sample data and (Part 2) disguised data."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from .. import db, demo_mode, paths, shape as shape_mod
from ..i18n import t, tn
from . import actions, desktop_api
from .server import JOBS, VOICE_JOBS, RawResponse, _public_job, key_file, route, stored_key


def _in_desktop() -> bool:
    return desktop_api.SHELL is not None


@route("GET", "/api/demo")
def get_demo(con, query, body):
    active = demo_mode.active()
    built = demo_mode.read_info()
    # When active (serving demo), `con` is the demo DB; never touch the real DB from demo mode!
    has_real = False if active else shape_mod.has_real_data(con)
    n_contact = 0 if (active or not has_real) else shape_mod.count_people_with_contact(con)
    shape_exists = (demo_mode.demo_folder() / demo_mode.SHAPE_FILE).is_file() if (built and built.get("kind") == "disguised") else False
    return {
        "active": active,
        "kind": demo_mode.current_kind() if active else None,
        "built": built,
        "has_real_data": has_real,
        "people_with_contact": n_contact,
        "min_people": shape_mod.MIN_PEOPLE,
        "has_shape": shape_exists,
        "can_switch": demo_mode.can_switch_automatically(_in_desktop()),
        "in_desktop": _in_desktop(),
        "running_job": _public_job(con, JOBS.running()),
    }


@route("POST", "/api/demo/build")
def post_demo_build(con, query, body):
    """Build `<real_root>/demo/` in the background (`kind`: 'sample' or 'disguised')."""
    if demo_mode.active():
        raise actions.BadRequest(
            t("volte aos seus dados antes de montar outra base de demonstração"),
            code="already_in_demo",
        )
    kind = body.get("kind") or "sample"
    if kind not in ("sample", "disguised"):
        raise actions.BadRequest(t("tipo de demonstração inválido"), code="invalid_kind")
    if kind == "disguised":
        if not shape_mod.has_real_data(con):
            raise actions.BadRequest(
                t("ainda não há dados seus para disfarçar: use os dados de exemplo"),
                code="no_real_data",
            )
        n_contact = shape_mod.count_people_with_contact(con)
        if n_contact < shape_mod.MIN_PEOPLE:
            raise actions.BadRequest(
                t(
                    "sua base tem poucas pessoas com conversa ({count}; o mínimo para disfarçar o formato é {minimum}): use os dados de exemplo",
                    count=n_contact,
                    minimum=shape_mod.MIN_PEOPLE,
                ),
                code="too_few_people",
            )

        real_root = Path(paths.REAL_ROOT).resolve()
        real_db = Path(db.DB).resolve()
        real_cfg = Path(paths.CONFIG).resolve()

        def work_disguised(_job_con, progress):
            progress(0, 8, t(demo_mode.STEP_LABELS["extract_shape"]))
            try:
                meta = demo_mode.build_disguised(
                    real_root,
                    real_db=real_db,
                    real_config=real_cfg,
                    on_progress=progress,
                )
            except shape_mod.ShapeTooSmallError as exc:
                raise SystemExit(
                    t(
                        "sua base tem poucas pessoas com conversa ({count}; o mínimo para disfarçar o formato é {minimum}): use os dados de exemplo",
                        count=exc.n_people,
                        minimum=exc.minimum,
                    )
                ) from None
            except shape_mod.ShapeLeakError as exc:
                raise SystemExit(
                    tn(
                        exc.count,
                        "a verificação final encontrou {n} ocorrência da base de origem; a pasta gerada foi apagada",
                        "a verificação final encontrou {n} ocorrências da base de origem; a pasta gerada foi apagada",
                    )
                ) from None
            except shape_mod.ShapeExhaustedError as exc:
                raise SystemExit(str(exc)) from None
            progress(8, 8, t(demo_mode.STEP_LABELS["done"]))
            return meta

        job = JOBS.start(t("montar dados disfarçados"), work_disguised, meta={"kind": "demo_build", "demo_kind": "disguised"})
        return {"job": job["id"], "kind": "disguised"}

    real_root = Path(paths.REAL_ROOT).resolve()

    def work_sample(_job_con, progress):
        progress(0, 6, t(demo_mode.STEP_LABELS["people"]))
        meta = demo_mode.build_sample(real_root, on_progress=progress)
        progress(6, 6, t(demo_mode.STEP_LABELS["done"]))
        return meta

    job = JOBS.start(t("montar dados de exemplo"), work_sample, meta={"kind": "demo_build", "demo_kind": "sample"})
    return {"job": job["id"], "kind": "sample"}


@route("POST", "/api/demo/switch")
def post_demo_switch(con, query, body):
    """Restart the server or desktop window into `<real_root>/demo/` (`target='demo'`)
    or back into `<real_root>` (`target='real'`)."""
    import json

    from . import server as server_mod

    target = body.get("target")
    if target not in ("demo", "real"):
        raise actions.BadRequest(t("destino inválido"), code="invalid_target")
    busy = JOBS.running() or VOICE_JOBS.running()
    if busy:
        raise actions.BadRequest(
            t("Há um trabalho rodando ({label}). Espere terminar antes de trocar de base.", label=busy["label"]),
            code="busy",
        )
    in_desk = _in_desktop()
    if not demo_mode.can_switch_automatically(in_desk):
        raise actions.BadRequest(
            t("No Windows, a troca automática entre bases é feita pelo aplicativo Saudade."),
            code="manual_switch_required",
        )

    real_root = Path(paths.REAL_ROOT).resolve()
    headers: dict[str, str] = {}

    if target == "demo":
        if demo_mode.active():
            return {"ok": True, "target": "demo", "already": True}
        demo_dir = demo_mode.demo_folder(real_root)
        demo_db = demo_dir / "data" / "contacts.db"
        if not demo_db.is_file():
            raise actions.BadRequest(
                t("a base de demonstração ainda não foi montada"),
                code="demo_not_built",
            )
        # Hand the browser the demo cookie ONLY (never a real key!).
        demo_key = stored_key(key_file(demo_db))
        port = server_mod.current_port()
        if port:
            headers["Set-Cookie"] = f"contatos_demo_{port}={demo_key}; HttpOnly; SameSite=Strict; Path=/"
    else:
        if not demo_mode.active():
            return {"ok": True, "target": "real", "already": True}
        # Security invariant: NEVER read or send the real base's key from demo mode!

    if in_desk:
        from .. import desktop

        desktop.ask_switch(real_root, target)
        threading.Timer(0.35, desktop_api.SHELL.quit).start()
        mode = "desktop"
    else:
        if not server_mod.request_switch(target):
            raise actions.BadRequest(
                t("não foi possível reiniciar este servidor automaticamente"),
                code="switch_unavailable",
            )
        mode = "terminal"

    payload = json.dumps({"ok": True, "target": target, "mode": mode}, ensure_ascii=False).encode("utf-8")
    return RawResponse(payload=payload, content_type="application/json; charset=utf-8", headers=headers)


@route("POST", "/api/demo/reveal-shape")
def post_reveal_shape(con, query, body):
    """Open the demo folder holding `shape.json` in the system file manager (desktop app),
    or return its local filename info when in terminal mode."""
    demo_dir = demo_mode.demo_folder()
    shape_path = demo_dir / demo_mode.SHAPE_FILE
    if not shape_path.is_file():
        raise actions.NotFound("shape.json")
    if _in_desktop():
        try:
            desktop_api._launch(str(demo_dir))
        except Exception:
            raise actions.BadRequest(t("não consegui abrir a pasta"), code="open_failed") from None
        return {"ok": True, "opened": True}
    return {"ok": True, "opened": False, "file": "demo/shape.json"}
