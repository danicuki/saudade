"""First-run data intake: export catalog, file recognition without full extraction,
safe placement into source folders, and derived disk + database state.

No network requests and no local-model calls happen here (`ai_status` only checks
whether local Ollama answers on 127.0.0.1:11434 when explicitly asked by the UI).
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import platform as platform_mod
import re
import secrets
import shutil
import sqlite3
import struct
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from pathlib import Path

from . import (
    db,
    i18n,
    identity,
    ollama,
    paths,
    settings,
    signal_backup,
    sources_instagram,
    sources_twitter,
    voice,
    whatsapp_export,
)
from .i18n import N_, t
from .mbox import GMAIL_FROM

_NO_PROXY_OPENER = ollama._NO_PROXY_OPENER

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DATA = (_REPO_ROOT / "data").resolve()

GMAIL_DISK_FACTOR = 2.5
OTHER_DISK_FACTOR = 1.25
MIN_FREE_PAD = 32 * 1024 * 1024  # 32 MB safety cushion


class IntakeError(ValueError):
    """A user-recoverable intake error carrying a stable `code` and optional metadata."""

    def __init__(self, message: str, code: str = "bad_request", **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


# Ordered source catalog shown by the onboarding assistant (#/welcome).
# All prose is stored with N_() and translated at render time, never at module import.
CATALOG: tuple[dict, ...] = (
    {
        "key": "gmail",
        "db_key": "gmail",
        "group": "main",
        "coming_soon": False,
        "can_wait": True,
        "name": "Gmail",
        "brings": N_("Toda mensagem enviada e recebida desde o começo da conta."),
        "wait": N_("De minutos a 2 dias"),
        "url": "https://takeout.google.com/",
        "extra_urls": (),
        "expected_file": N_("takeout-…zip (ou o arquivo .mbox de dentro dele)"),
        "steps": (
            N_("Abra o Google Takeout conectado na sua conta do Google."),
            N_("Clique em \"Desmarcar tudo\" e marque apenas \"E-mail\" (\"Mail\")."),
            N_("Clique em \"Próxima etapa\"."),
            N_("Escolha destino \"Enviar link de download por e-mail\", frequência \"Exportar uma vez\", tipo \".zip\" e tamanho \"50 GB\" (para o e-mail vir num arquivo só)."),
            N_("Clique em \"Criar exportação\" e aguarde o aviso do Google por e-mail."),
            N_("Baixe o arquivo .zip e arraste-o para cá como veio."),
        ),
        "note": N_("Não precisa descompactar o arquivo .zip. Se o seu navegador já descompactou (o Safari faz isso sozinho), abra a pasta Takeout → Mail (ou E-mail) e arraste o arquivo que termina em .mbox. Depois de extrair as mensagens, o Saudade apaga a cópia interna do .zip para economizar espaço (o original continua onde você baixou)."),
    },
    {
        "key": "contacts",
        "db_key": "agenda",
        "group": "main",
        "coming_soon": False,
        "can_wait": False,
        "name": N_("Agenda de contatos"),
        "brings": N_("Nomes, telefones e e-mails, que ligam os números das conversas às pessoas."),
        "wait": N_("Imediato"),
        "url": "https://contacts.google.com/",
        "extra_urls": (("iCloud", "https://www.icloud.com/contacts/"),),
        "expected_file": N_("contacts.vcf (vCard)"),
        "steps": (
            N_("No Google Contatos: clique em \"Exportar\" e escolha \"vCard (para Contatos do iOS)\"."),
            N_("No iCloud (iPhone): abra Contatos no iCloud, selecione todos os contatos e clique em \"Exportar vCard\"."),
            N_("No aplicativo Contatos do Mac: selecione todos os contatos e vá em Arquivo → Exportar → Exportar vCard."),
            N_("Arraste o arquivo .vcf exportado para cá."),
        ),
        "note": None,
    },
    {
        "key": "linkedin",
        "db_key": "linkedin",
        "group": "main",
        "coming_soon": False,
        "can_wait": True,
        "name": "LinkedIn",
        "brings": N_("Conexões, mensagens trocadas e o histórico da sua carreira."),
        "wait": N_("Até 24 horas"),
        "url": "https://www.linkedin.com/mypreferences/d/download-my-data",
        "extra_urls": (),
        "expected_file": N_("Complete_LinkedInDataExport_…zip"),
        "steps": (
            N_("Abra a página de download de dados do LinkedIn."),
            N_("Escolha a opção de arquivo completo (\"Baixar arquivo de dados maior\" / \"Download larger data archive\")."),
            N_("Clique em \"Solicitar arquivo\" e aguarde o e-mail com o link (chega em até 24 horas)."),
            N_("Baixe o arquivo .zip e arraste-o para cá."),
        ),
        "note": None,
    },
    {
        "key": "facebook",
        "db_key": "facebook",
        "group": "main",
        "coming_soon": False,
        "can_wait": True,
        "name": "Facebook",
        "brings": N_("Amigos, conversas do Messenger, comentários e reações."),
        "wait": N_("De horas a alguns dias"),
        "url": "https://accountscenter.facebook.com/info_and_permissions/dyi",
        "extra_urls": (),
        "expected_file": N_("facebook-…zip (em HTML; podem vir vários arquivos .zip)"),
        "steps": (
            N_("Abra a Central de Contas da Meta em \"Baixar ou transferir informações\"."),
            N_("Selecione o seu perfil do Facebook e escolha \"Todas as informações disponíveis\"."),
            N_("Escolha \"Baixar no dispositivo\"."),
            N_("Defina período \"Desde o início\", formato \"HTML\" e qualidade de mídia \"Baixa\"."),
            N_("Clique em \"Criar arquivos\" e aguarde o aviso quando estiverem prontos."),
            N_("Baixe todos os arquivos .zip gerados e arraste cada um para cá."),
        ),
        "note": N_("Se o Facebook dividir a exportação em vários arquivos .zip, baixe e arraste todos eles."),
    },
    {
        "key": "instagram",
        "db_key": "instagram",
        "group": "main",
        "coming_soon": False,
        "can_wait": True,
        "name": "Instagram",
        "brings": N_("Quem você segue e quem segue você, conversas diretas, amigos próximos."),
        "wait": N_("De horas a alguns dias"),
        "url": "https://accountscenter.instagram.com/info_and_permissions/dyi/",
        "extra_urls": (),
        "expected_file": N_("instagram-…zip (em JSON; podem vir vários arquivos .zip)"),
        "steps": (
            N_("Abra a Central de Contas da Meta em \"Baixar ou transferir informações\"."),
            N_("Selecione o seu perfil do Instagram e escolha \"Todas as informações disponíveis\"."),
            N_("Escolha \"Baixar no dispositivo\"."),
            N_("Defina período \"Desde o início\", formato \"JSON\" e qualidade de mídia \"Baixa\"."),
            N_("Clique em \"Criar arquivos\" e aguarde o aviso quando estiverem prontos."),
            N_("Baixe todos os arquivos .zip gerados e arraste cada um para cá."),
        ),
        "note": N_("Se o Instagram dividir a exportação em vários arquivos .zip, baixe e arraste todos eles."),
    },
    {
        "key": "twitter",
        "db_key": "twitter",
        "group": "main",
        "coming_soon": False,
        "can_wait": True,
        "name": "Twitter/X",
        "brings": N_("Quem você segue e quem segue você, mensagens diretas e menções."),
        "wait": N_("Cerca de 24 horas"),
        "url": "https://x.com/settings/download_your_data",
        "extra_urls": (),
        "expected_file": N_("twitter-…zip"),
        "steps": (
            N_("Abra a página de download de dados do X e confirme sua senha."),
            N_("Clique em \"Solicitar arquivo\" e aguarde cerca de 24 horas."),
            N_("Baixe o arquivo .zip quando estiver pronto e arraste-o para cá."),
        ),
        "note": None,
    },
    {
        "key": "telegram",
        "db_key": "telegram",
        "group": "main",
        "coming_soon": False,
        "can_wait": False,
        "name": "Telegram",
        "brings": N_("Contatos com telefone e conversas do Telegram."),
        "wait": N_("Alguns minutos"),
        "url": "https://desktop.telegram.org/",
        "extra_urls": (),
        "expected_file": N_("result.json (ou um .zip da pasta exportada)"),
        "steps": (
            N_("Instale e abra o Telegram Desktop no computador (o celular não exporta o histórico)."),
            N_("Vá em Configurações → Avançado → Exportar dados do Telegram."),
            N_("Marque \"Lista de contatos\" e \"Conversas pessoais\" (e grupos privados, se quiser) e desmarque fotos, vídeos e arquivos."),
            N_("Em formato, escolha \"JSON legível por máquina\" e clique em \"Exportar\"."),
            N_("Na pasta criada, pegue o arquivo result.json (ou compacte a pasta em .zip) e arraste para cá."),
        ),
        "note": None,
    },
    {
        "key": "signal",
        "db_key": "signal",
        "group": "main",
        "coming_soon": False,
        "can_wait": False,
        "name": "Signal",
        "brings": N_("Contatos, conversas individuais, grupos e ligações do Signal."),
        "wait": N_("Alguns minutos (só Android)"),
        "url": None,
        "extra_urls": (),
        "expected_file": N_("arquivo .zip da pasta de backup do Signal Android + chave de recuperação"),
        "steps": (
            N_("No Signal para Android: vá em Configurações → Conversas → Backups de conversas e ative o backup local."),
            N_("Anote com cuidado a chave de recuperação mostrada pelo Signal."),
            N_("Copie a pasta do backup do celular para o computador e compacte-a em .zip (contendo os arquivos main e metadata)."),
            N_("Arraste o arquivo .zip para cá e digite a chave do backup."),
        ),
        "note": N_("No iPhone o Signal não oferece exportação das conversas. A chave do backup fica guardada só neste computador."),
    },
    {
        "key": "whatsapp",
        "db_key": "whatsapp",
        "group": "main",
        "coming_soon": False,
        "can_wait": False,
        "name": "WhatsApp",
        "brings": N_("Conversas individuais, grupos, contatos e ligações do WhatsApp."),
        "wait": N_("Imediato"),
        "url": None,
        "extra_urls": (),
        "expected_file": N_("WhatsApp Chat - …zip ou Conversa do WhatsApp com …txt"),
        "steps": (
            N_("No celular, abra o WhatsApp e entre na conversa que você quer trazer."),
            N_("No iPhone, toque no nome da pessoa ou do grupo, no alto da tela, e role até o fim. No Android, toque em ⋮ e depois em \"Mais\"."),
            N_("Toque em \"Exportar conversa\" e escolha \"Sem mídia\" (ou \"Incluir mídia\", se quiser trazer também as mensagens de voz)."),
            N_("Envie o arquivo para este computador: por AirDrop, por e-mail para você mesmo, ou salvando no Google Drive ou no iCloud."),
            N_("Arraste o arquivo para cá como veio (.zip ou .txt). Pode arrastar vários de uma vez."),
        ),
        "note": N_("O WhatsApp exporta uma conversa por vez. Comece pelas pessoas mais próximas; dá para acrescentar outras quando quiser."),
        "extra_note": N_("Traga também a agenda de contatos do mesmo celular: é ela que liga os nomes das conversas às pessoas."),
    },
    {
        "key": "icq",
        "db_key": "icq",
        "group": "other",
        "coming_soon": False,
        "can_wait": False,
        "name": N_("ICQ antigo"),
        "brings": N_("Contatos, e-mails antigos e conversas do ICQ clássico (99a a 2003a)."),
        "wait": N_("Imediato"),
        "url": None,
        "extra_urls": (),
        "expected_file": N_("arquivo .zip com as pastas 99a–2003a (pares .idx e .dat)"),
        "steps": (
            N_("Localize as pastas de versão da instalação antiga do ICQ (como 2000a/, 2001a/, 2002a/, 2003a/), onde ficam os arquivos .idx e .dat do seu número."),
            N_("Compacte essas pastas em um arquivo .zip e arraste-o para cá."),
        ),
        "note": None,
    },
)

CATALOG_BY_KEY: dict[str, dict] = {item["key"]: item for item in CATALOG}
DB_TO_INTAKE_KEY: dict[str, str] = {item["db_key"]: item["key"] for item in CATALOG}


# ---------------------------------------------------------------- paths & safety


def _data_dir() -> Path:
    return Path(paths.DATA)


def _sources_dir() -> Path:
    return Path(paths.SOURCES)


def _takeout_dir() -> Path:
    return Path(paths.TAKEOUT)


def _mbox_path() -> Path:
    return Path(paths.MBOX)


def intake_dir() -> Path:
    return _data_dir() / "intake"


def is_main_base() -> bool:
    """True when serving the main database (`data/contacts.db`) rather than demo or scratch."""
    return str(db.DB) != ":memory:" and Path(db.DB).resolve() == (_data_dir() / "contacts.db").resolve()


def _can_read_disk() -> bool:
    """Never inspect the repository's real `data/` or `sources/` from a demo or scratch base."""
    data_resolved = _data_dir().resolve()
    if data_resolved != _DEFAULT_DATA:
        return True
    return is_main_base()


def sanitize_filename(raw_name: str | None, default_stem: str = "arquivo", suffix: str = "") -> str:
    """Turn any untrusted client filename (`../../x.zip`, `C:\\dir\\a.zip`) into a plain safe basename."""
    raw = str(raw_name or "").replace("\x00", "")
    leaf = re.split(r"[/\\]", raw)[-1].strip()
    if suffix:
        stem = leaf[: -len(suffix)] if leaf.lower().endswith(suffix.lower()) else Path(leaf).stem
        ext = suffix
    else:
        p = Path(leaf)
        ext = p.suffix.lower() if re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", p.suffix) else ""
        stem = p.stem if ext else leaf
    clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("._-")[:64]
    if not clean_stem:
        clean_stem = default_stem
    return f"{clean_stem}{ext}"


def _unique_dest(folder: Path, filename: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    folder_resolved = folder.resolve()
    p = Path(filename)
    stem, suffix = p.stem or "arquivo", p.suffix
    candidate = (folder / f"{stem}{suffix}").resolve()
    if candidate.parent != folder_resolved:
        raise IntakeError(t("nome de arquivo inválido"), code="invalid_name")
    if not candidate.exists():
        return candidate
    for idx in range(2, 10_000):
        candidate = (folder / f"{stem}-{idx}{suffix}").resolve()
        if not candidate.exists():
            return candidate
    return (folder / f"{stem}-{secrets.token_hex(4)}{suffix}").resolve()


def _move_private(src: Path, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.parent.resolve() not in dst.resolve().parents:
        raise IntakeError(t("destino inválido"), code="invalid_path")
    shutil.move(str(src), str(dst))
    with contextlib.suppress(OSError):
        os.chmod(dst, 0o600)
    return dst


def _replace_private(src: Path, dst: Path, olds) -> Path:
    """Put `src` in place as `dst`, instead of the files `olds`. The new file is brought into the
    folder first: a disk that fills up, or a move that fails, leaves the old files where they were."""
    olds = list(olds)
    staged = _move_private(src, dst.with_name(f".{dst.name}.{secrets.token_hex(4)}.tmp"))
    try:
        for old in olds:
            if old != dst:
                old.unlink(missing_ok=True)
        os.replace(staged, dst)
    except OSError:
        with contextlib.suppress(OSError):
            shutil.move(str(staged), str(src))
        raise
    return dst


def cleanup_staging() -> int:
    """Delete orphaned `.part` uploads in `data/intake/` on server startup."""
    if not _can_read_disk():
        return 0
    folder = intake_dir()
    if not folder.is_dir():
        return 0
    removed = 0
    for part in folder.glob("*.part"):
        with contextlib.suppress(OSError):
            part.unlink()
            removed += 1
    return removed


def disk_usage_bytes(target: Path | None = None) -> tuple[int, int]:
    """`(free_bytes, total_bytes)` on the filesystem that holds `data/`."""
    probe = Path(target) if target is not None else _data_dir()
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    return int(usage.free), int(usage.total)


def needed_disk_bytes(size: int, *, is_gmail: bool = False, already_written: bool = False) -> int:
    """Estimated bytes required on disk for an upload of `size` bytes."""
    factor = GMAIL_DISK_FACTOR if is_gmail else OTHER_DISK_FACTOR
    if already_written:
        factor = max(0.25, factor - 1.0)
    return int(size * factor) + MIN_FREE_PAD


def check_disk_space(size: int, *, kind_hint: str | None = None, name: str | None = None,
                     already_written: bool = False) -> None:
    """Raise `IntakeError(code='disk_full')` with exact numbers when free space is insufficient."""
    hint = (kind_hint or "").strip().lower()
    lower_name = (name or "").lower()
    is_gmail = hint == "gmail" or "takeout" in lower_name
    needed = needed_disk_bytes(size, is_gmail=is_gmail, already_written=already_written)
    free, total = disk_usage_bytes()
    if free < needed:
        free_gb = f"{free / 2**30:.1f}"
        needed_gb = f"{needed / 2**30:.1f}"
        raise IntakeError(
            t("Espaço em disco insuficiente: livres {free} GB, necessários cerca de {needed} GB.",
              free=free_gb, needed=needed_gb),
            code="disk_full",
            free_bytes=free,
            needed_bytes=needed,
            total_bytes=total,
        )


# ---------------------------------------------------------------- recognition


_FB_STRONG_HTML_RE = re.compile(
    r"(?:^|/)(?:"
    r"personal_information/profile_information/profile_information\.html"
    r"|connections/(?:friends/[^/]+|followers/(?:people_who_followed_you|who_you've_followed))\.html"
    r"|your_facebook_activity/.+\.html"
    r")$"
)
_FB_STRONG_JSON_RE = re.compile(
    r"(?:^|/)(?:"
    r"personal_information/profile_information/profile_information\.json"
    r"|connections/(?:friends/[^/]+|followers/(?:people_who_followed_you|who_you've_followed))\.json"
    r"|your_facebook_activity/.+\.json"
    r")$"
)
_META_TZ_HTML_RE = re.compile(r"(?:^|/)logged_information/location/timezone\.html$")
_BARE_META_MSG_RE = re.compile(
    r"(?:^|/)messages/(?:inbox|archived_threads|message_requests|filtered_threads|e2ee_cutover)/[^/]+/message_\d+\.(?P<ext>html|json)$"
)


def _verify_legacy_instagram_json(z: zipfile.ZipFile, legacy_infos: dict[str, zipfile.ZipInfo]) -> list[str]:
    """Verify 2018-2020 root Instagram JSON files by inspecting their actual JSON keys."""
    verified: list[str] = []
    deferred: list[str] = []
    for cpath, info in legacy_infos.items():
        if info.file_size > 32 * 1024 * 1024:
            continue
        try:
            with z.open(info) as fp:
                obj = json.loads(fp.read().decode("utf-8-sig"))
        except voice.UNREADABLE:
            continue
        if cpath == "profile.json" and isinstance(obj, dict):
            if isinstance(obj.get("username"), str) and (
                {"name", "email", "date_joined", "gender", "private_account", "biography"} & set(obj)
            ):
                verified.append(cpath)
        elif cpath == "connections.json" and isinstance(obj, dict):
            if any(
                isinstance(obj.get(k), dict)
                for k in ("followers", "following", "close_friends", "blocked_users", "follow_requests_sent")
            ):
                verified.append(cpath)
        elif cpath == "messages.json" and isinstance(obj, list):
            if obj and isinstance(obj[0], dict) and isinstance(obj[0].get("participants"), list) and isinstance(obj[0].get("conversation"), list):
                verified.append(cpath)
            elif not obj:
                deferred.append(cpath)
        elif cpath == "likes.json" and isinstance(obj, dict):
            if isinstance(obj.get("media_likes"), list) or isinstance(obj.get("comment_likes"), list):
                verified.append(cpath)
        elif cpath == "comments.json" and isinstance(obj, dict):
            if isinstance(obj.get("media_comments"), list) or isinstance(obj.get("live_comments"), list):
                verified.append(cpath)
        elif cpath == "contacts.json" and isinstance(obj, list):
            if obj and isinstance(obj[0], dict) and ({"first_name", "last_name", "contact"} & set(obj[0])):
                verified.append(cpath)
            elif not obj:
                deferred.append(cpath)
    if verified and deferred:
        verified.extend(deferred)
    return verified
_TAKEOUT_MULTI_RE = re.compile(
    r"(?:-(?:00[2-9]|0[1-9]\d|[1-9]\d{2})|[-_ ]part[-_ ]?[2-9]|-\d+-of-(?:[2-9]|\d{2,})|\([2-9]\))\.zip$",
    re.I,
)
_TAKEOUT_MAIL_DIR_RE = re.compile(r"^Takeout/(?:Mail|E-mail|Gmail|Correio|Correo|Posta|Courrier)/", re.I)


def _is_macos_junk(member_name: str) -> bool:
    norm = member_name.replace("\\", "/")
    return norm.startswith("__MACOSX/") or Path(norm).name.startswith("._")


WHOLE_JSON = 64 * 1024 * 1024   # a JSON file up to this size is read whole to recognize it


def _looks_like_telegram_json(raw: bytes, whole: bool = True) -> dict | None:
    """Inspect JSON bytes for Telegram Desktop's `result.json`: the file, or (not `whole`) its start."""
    stripped = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not stripped.startswith(b"{"):
        return None
    if whole:
        try:
            obj = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(obj, dict):
            return None
        pi = obj.get("personal_information")
        chats = obj.get("chats")
        contacts_block = obj.get("contacts")
        has_pi = isinstance(pi, dict) and "user_id" in pi
        has_chats = isinstance(chats, dict) and isinstance(chats.get("list"), list)
        has_contacts = isinstance(contacts_block, dict) and isinstance(contacts_block.get("list"), list)
        if has_chats or (has_pi and has_contacts) or has_pi:
            n_chats = len(chats.get("list", ())) if isinstance(chats, dict) else 0
            return {"chats": n_chats}
        return None
    sample = stripped[:262_144].decode("utf-8", "ignore")
    if '"personal_information"' in sample and '"user_id"' in sample:   # the chats come after the whole address book
        return {"chats": None}
    if '"chats"' in sample and ('"personal_chat"' in sample or '"date_unixtime"' in sample or '"personal_information"' in sample):
        return {"chats": None}
    return None


def _looks_like_signal_metadata(meta_bytes: bytes) -> bool:
    if not meta_bytes or len(meta_bytes) > 4096:
        return False
    try:
        top = signal_backup._fields(meta_bytes)
        if top.get(1) != 1 or not isinstance(top.get(2), bytes):
            return False
        inner = signal_backup._fields(top[2])
        return (
            isinstance(inner.get(1), bytes)
            and len(inner[1]) == 12
            and isinstance(inner.get(2), bytes)
            and len(inner[2]) == 16
        )
    except Exception:
        return False


def _recognize_sqlite(path: Path, size: int) -> dict:
    try:
        con = db.read_only(path)
        try:
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if {"ZWACHATSESSION", "ZWAMESSAGE"} <= tbls:
                n_chats = int(con.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0] or 0)
                return {
                    "ok": True,
                    "kind": "whatsapp",
                    "reason": None,
                    "size": size,
                    "files": 1,
                    "detail": {"role": "chats", "target": "ChatStorage.sqlite", "threads": n_chats},
                }
            if "ZWAADDRESSBOOKCONTACT" in tbls:
                n_contacts = int(con.execute("SELECT COUNT(*) FROM ZWAADDRESSBOOKCONTACT").fetchone()[0] or 0)
                return {
                    "ok": True,
                    "kind": "whatsapp",
                    "reason": None,
                    "size": size,
                    "files": 1,
                    "detail": {"role": "contacts", "target": "ContactsV2.sqlite", "contacts": n_contacts},
                }
        finally:
            con.close()
    except sqlite3.Error:
        pass
    return {"ok": False, "kind": None, "reason": "unknown", "size": size, "files": 1, "detail": {}}


def _count_vcards(path: Path, limit_bytes: int = 64 * 1024 * 1024) -> int | None:
    if path.stat().st_size > limit_bytes:
        return None
    total = 0
    carry = b""
    needle = b"BEGIN:VCARD"
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            buf = (carry + chunk).upper()
            total += buf.count(needle)
            carry = chunk[-(len(needle) - 1):]   # a card cut between two reads, never a whole one twice
    return total


def _recognize_zip(path: Path, size: int, display_name: str) -> dict:
    with zipfile.ZipFile(path) as z:
        infos = [
            i for i in z.infolist()
            if not i.filename.endswith("/") and not _is_macos_junk(i.filename)
        ]
        norm_map = {i.filename.replace("\\", "/"): i for i in infos}
        names = list(norm_map)
        n_files = len(infos)

        # 1. Gmail Takeout (.mbox inside zip, ignoring __MACOSX and ._*).
        mboxes = [i for norm, i in norm_map.items() if norm.lower().endswith(".mbox")]
        if len(mboxes) == 1:
            info = mboxes[0]
            return {
                "ok": True,
                "kind": "gmail",
                "reason": None,
                "size": size,
                "files": n_files,
                "detail": {"mbox_size": info.file_size},
            }
        if len(mboxes) > 1:
            return {
                "ok": False,
                "kind": None,
                "reason": "multiple_mboxes",
                "size": size,
                "files": n_files,
                "detail": {"mboxes": len(mboxes)},
            }

        # 2. LinkedIn (Connections.csv, or messages.csv with LinkedIn columns).
        by_leaf = {Path(norm).name.lower(): (norm, i) for norm, i in norm_map.items()}
        if "connections.csv" in by_leaf:
            return {
                "ok": True,
                "kind": "linkedin",
                "reason": None,
                "size": size,
                "files": n_files,
                "detail": {"has_connections": True, "has_messages": "messages.csv" in by_leaf},
            }
        if "messages.csv" in by_leaf:
            _, msg_info = by_leaf["messages.csv"]
            with z.open(msg_info) as fp:
                head_csv = fp.read(2048).decode("utf-8-sig", "ignore")
            if "CONVERSATION ID" in head_csv and "SENDER PROFILE URL" in head_csv:
                return {
                    "ok": True,
                    "kind": "linkedin",
                    "reason": None,
                    "size": size,
                    "files": n_files,
                    "detail": {"has_connections": False, "has_messages": True},
                }

        # 3. Twitter/X (data/<known>.js starting with window.YTD.).
        tw_infos = [
            i for norm, i in norm_map.items()
            if (m := sources_twitter._MEMBER.search(norm)) and m.group(1) in sources_twitter.FILES
        ]
        if tw_infos:
            with z.open(tw_infos[0]) as fp:
                tw_head = fp.read(256).lstrip(b"\xef\xbb\xbf \t\r\n")
            if tw_head.startswith(b"window.YTD."):
                return {
                    "ok": True,
                    "kind": "twitter",
                    "reason": None,
                    "size": size,
                    "files": n_files,
                    "detail": {"parts": len(tw_infos)},
                }

        # 4. Meta exports: Instagram (JSON folders, legacy root JSON, HTML) vs Facebook (HTML vs JSON).
        fb_strong_html = [norm for norm in names if _FB_STRONG_HTML_RE.search(norm)]
        fb_strong_json = [norm for norm in names if _FB_STRONG_JSON_RE.search(norm)]
        meta_tz_html = [norm for norm in names if _META_TZ_HTML_RE.search(norm)]
        bare_msg_html: list[str] = []
        bare_msg_json: list[str] = []
        ig_strong: list[tuple[str, str]] = []
        ig_legacy_candidates: dict[str, zipfile.ZipInfo] = {}

        for norm, info in norm_map.items():
            low_norm = norm.lower()
            if "your_facebook_activity/" not in low_norm and "your_instagram_activity/" not in low_norm:
                if bm := _BARE_META_MSG_RE.search(norm):
                    if bm["ext"].lower() == "html":
                        bare_msg_html.append(norm)
                    else:
                        bare_msg_json.append(norm)
                    continue
            cpath = sources_instagram.canonical_member_path(norm)
            if cpath is None:
                continue
            lay = sources_instagram.is_recognized_canonical_path(cpath)
            if lay == "json_legacy":
                ig_legacy_candidates.setdefault(cpath, info)
            elif lay is not None:
                ig_strong.append((cpath, lay))

        if ig_legacy_candidates:
            for cpath in _verify_legacy_instagram_json(z, ig_legacy_candidates):
                ig_strong.append((cpath, "json_legacy"))

        # Bare `messages/inbox/...` (without `your_facebook_activity/` or `your_instagram_activity/`):
        # assign to whichever side already has strong markers; if neither has any, peek inside the first file.
        if (bare_msg_html or bare_msg_json) and not ig_strong and not fb_strong_html and not fb_strong_json:
            probe_norm = (bare_msg_json or bare_msg_html)[0]
            with z.open(norm_map[probe_norm]) as fp:
                probe_text = fp.read(65536).decode("utf-8", "ignore").lower()
            if "your_instagram_activity" in probe_text or (
                "instagram.com" in probe_text and "facebook.com" not in probe_text
            ):
                for b in bare_msg_json:
                    ig_strong.append((b, "json_folders"))
                for b in bare_msg_html:
                    ig_strong.append((b, "html_folders"))
            else:
                fb_strong_html.extend(bare_msg_html)
                fb_strong_json.extend(bare_msg_json)
        elif ig_strong and not (fb_strong_html or fb_strong_json):
            for b in bare_msg_json:
                ig_strong.append((b, "json_folders"))
            for b in bare_msg_html:
                ig_strong.append((b, "html_folders"))
        else:
            fb_strong_html.extend(bare_msg_html)
            fb_strong_json.extend(bare_msg_json)

        if meta_tz_html and not ig_strong:
            fb_strong_html.extend(meta_tz_html)

        ig_score = len(ig_strong)
        fb_score = len(fb_strong_html) + len(fb_strong_json)

        if ig_score > 0 and ig_score > fb_score:
            layouts = sorted({lay for _, lay in ig_strong})
            return {
                "ok": True,
                "kind": "instagram",
                "reason": None,
                "size": size,
                "files": n_files,
                "detail": {
                    "layout": layouts[0] if len(layouts) == 1 else "mixed",
                    "layouts": layouts,
                    "recognized_files": ig_score,
                },
            }
        if fb_strong_html and len(fb_strong_html) >= len(fb_strong_json):
            has_profile = any(norm.endswith("personal_information/profile_information/profile_information.html") for norm in names)
            return {
                "ok": True,
                "kind": "facebook",
                "reason": None,
                "size": size,
                "files": n_files,
                "detail": {"pages": len(fb_strong_html), "has_profile": has_profile},
            }
        if fb_strong_json:
            return {
                "ok": False,
                "kind": None,
                "reason": "facebook_json",
                "size": size,
                "files": n_files,
                "detail": {},
            }

        # An Instagram download with photos and videos only: said as such, never "unknown".
        if not ig_score and not fb_score:
            only_media = sources_instagram.media_only_summary(names)
            if only_media is not None:
                return {
                    "ok": False,
                    "kind": None,
                    "reason": "instagram_media_only",
                    "size": size,
                    "files": n_files,
                    "detail": only_media,
                }

        # 5. Telegram (zip holding result.json).
        tg_candidates = [i for norm, i in norm_map.items() if norm.endswith("result.json")]
        for tg_info in tg_candidates:
            with z.open(tg_info) as fp:
                sample = fp.read(WHOLE_JSON + 1)
            tg_detail = _looks_like_telegram_json(sample, whole=len(sample) <= WHOLE_JSON)
            if tg_detail is not None:
                return {
                    "ok": True,
                    "kind": "telegram",
                    "reason": None,
                    "size": size,
                    "files": n_files,
                    "detail": {"format": "zip", **tg_detail},
                }

        # 6. Signal Android backup (zip holding <prefix>main and <prefix>metadata).
        for norm, main_info in norm_map.items():
            if norm == "main" or norm.endswith("/main"):
                prefix = norm[:-4]
                meta_info = norm_map.get(prefix + "metadata")
                if meta_info is not None and main_info.file_size >= 48 and meta_info.file_size <= 4096:
                    with z.open(meta_info) as fp:
                        meta_bytes = fp.read(4096)
                    if _looks_like_signal_metadata(meta_bytes):
                        return {
                            "ok": True,
                            "kind": "signal",
                            "reason": None,
                            "size": size,
                            "files": n_files,
                            "detail": {"needs_key": True, "at_root": prefix == ""},
                        }

        # 7. Classic ICQ 99a-2003a (<digits>.idx + <digits>.dat).
        lower_to_info = {norm.lower(): i for norm, i in norm_map.items()}
        icq_dbs = 0
        for norm, idx_info in norm_map.items():
            stem, dot, ext = norm.rpartition(".")
            base = stem.rsplit("/", 1)[-1]
            if dot and ext.lower() == "idx" and base.isdigit():
                dat_info = lower_to_info.get((stem + ".dat").lower())
                if dat_info is not None and idx_info.file_size >= 225 and dat_info.file_size >= 213:
                    with z.open(dat_info) as fp:
                        dat_head = fp.read(8)
                    if len(dat_head) == 8 and struct.unpack("<ii", dat_head)[1] == 8:
                        icq_dbs += 1
        if icq_dbs > 0:
            return {
                "ok": True,
                "kind": "icq",
                "reason": None,
                "size": size,
                "files": n_files,
                "detail": {"databases": icq_dbs},
            }

        # 8. Google Takeout without an .mbox: distinguish missing-mail vs another part of a multi-part Takeout.
        if any(norm.startswith("Takeout/") for norm in names):
            has_mail_dir = any(_TAKEOUT_MAIL_DIR_RE.search(norm) for norm in names)
            browser_info = norm_map.get("Takeout/archive_browser.html")
            browser_mentions_mail = False
            if browser_info is not None and browser_info.file_size <= 2 * 1024 * 1024:
                with z.open(browser_info) as fp:
                    html_text = fp.read(512_000).decode("utf-8", "ignore")
                browser_mentions_mail = bool(re.search(r"\b(?:Mail|Gmail|E-mail)\b", html_text))
            if has_mail_dir or browser_mentions_mail or _TAKEOUT_MULTI_RE.search(display_name):
                return {
                    "ok": False,
                    "kind": None,
                    "reason": "takeout_part",
                    "size": size,
                    "files": n_files,
                    "detail": {},
                }
            return {
                "ok": False,
                "kind": None,
                "reason": "no_mail_in_takeout",
                "size": size,
                "files": n_files,
                "detail": {},
            }

        # 9. Per-conversation WhatsApp chat export (.zip holding one chat .txt, with or without media).
        wa_txts: list[tuple[str, bytes, str]] = []
        for norm, txt_info in norm_map.items():
            if not norm.lower().endswith(".txt") or txt_info.file_size > 64 * 1024 * 1024:
                continue
            with z.open(txt_info) as fp:
                raw_txt = fp.read(64 * 1024 * 1024 + 1)
            if len(raw_txt) <= 64 * 1024 * 1024:
                fmt = whatsapp_export.looks_like_export(raw_txt)
                if fmt is not None:
                    wa_txts.append((Path(norm).name, raw_txt, fmt))
        if len(wa_txts) == 1:
            inner_leaf, raw_txt, fmt = wa_txts[0]
            parsed = whatsapp_export.parse(raw_txt, name=display_name)
            title = parsed["title"] or whatsapp_export.title_from_filename(inner_leaf)
            if parsed["messages"]:
                return {
                    "ok": True,
                    "kind": "whatsapp",
                    "reason": None,
                    "size": size,
                    "files": n_files,
                    "detail": {
                        "role": "export",
                        "format": parsed["format"] or fmt,
                        "messages": len(parsed["messages"]),
                        "senders": len(parsed["senders"]),
                        "title": title,
                    },
                }
        if not wa_txts:
            has_wa_media = any(whatsapp_export.is_whatsapp_media_member(norm) for norm in names)
            titled_wa_zip = (
                whatsapp_export.title_from_filename(display_name) is not None
                and any(whatsapp_export.has_media_extension(norm) for norm in names)
            )
            if has_wa_media or titled_wa_zip:
                return {
                    "ok": False,
                    "kind": None,
                    "reason": "whatsapp_no_chat_text",
                    "size": size,
                    "files": n_files,
                    "detail": {},
                }

        return {"ok": False, "kind": None, "reason": "unknown", "size": size, "files": n_files, "detail": {}}


def recognize(path: Path | str, *, name: str | None = None) -> dict:
    """Identify which source `path` belongs to by inspecting its contents without full extraction.

    Never trusts the file extension alone. Returns a dict:
    `{"ok": bool, "kind": str | None, "reason": str | None, "size": int, "files": int | None, "detail": dict}`.
    """
    file = Path(path)
    display_name = name if name is not None else file.name
    size = file.stat().st_size
    if size == 0:
        return {"ok": False, "kind": None, "reason": "empty", "size": 0, "files": 0, "detail": {}}

    with open(file, "rb") as f:
        head = f.read(8192)

    # 1. SQLite database (WhatsApp ChatStorage.sqlite / ContactsV2.sqlite).
    if head.startswith(b"SQLite format 3\x00"):
        return _recognize_sqlite(file, size)

    # 2. vCard address book (.vcf starting with BEGIN:VCARD).
    wide = head[:2] in (b"\xff\xfe", b"\xfe\xff")   # UTF-16, from an old address book
    stripped = (head.decode("utf-16", "ignore").encode() if wide else head).lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped[:11].upper() == b"BEGIN:VCARD":
        cards = None if wide else _count_vcards(file)
        return {
            "ok": True,
            "kind": "contacts",
            "reason": None,
            "size": size,
            "files": 1,
            "detail": {"cards": cards} if cards is not None else {},
        }

    # 3. Standalone JSON (Telegram Desktop result.json).
    if stripped.startswith(b"{"):
        with open(file, "rb") as f:
            raw = f.read(size if size <= WHOLE_JSON else 262_144)
        tg_detail = _looks_like_telegram_json(raw, whole=size <= WHOLE_JSON)
        if tg_detail is not None:
            return {
                "ok": True,
                "kind": "telegram",
                "reason": None,
                "size": size,
                "files": 1,
                "detail": {"format": "json", **tg_detail},
            }

    # 4. A Gmail mailbox already out of its zip (some browsers, Safari among them, unzip what
    #    they download): taken as it is, with nothing left to extract.
    if GMAIL_FROM.match(head):
        return {"ok": True, "kind": "gmail", "reason": None, "size": size, "files": 1,
                "detail": {"format": "mbox", "mbox_size": size}}

    # 5. Zip archive (tested by content, regardless of extension such as `.part`).
    try:
        return _recognize_zip(file, size, display_name)
    except RuntimeError:   # protected by a password, or a compression this Python does not read
        return {"ok": False, "kind": None, "reason": "unknown", "size": size, "files": None, "detail": {}}
    except (zipfile.BadZipFile, OSError, EOFError, zlib.error):
        if display_name.lower().endswith(".zip") or head.startswith(b"PK"):
            return {
                "ok": False,
                "kind": None,
                "reason": "not_a_zip",
                "size": size,
                "files": None,
                "detail": {"truncated": head.startswith(b"PK\x03\x04")},
            }
        # 6. Standalone WhatsApp chat export (.txt).
        if b"\x00" not in head and size <= 64 * 1024 * 1024:
            probe = head if head.count(b"\n") >= 5 or size <= len(head) else None
            if probe is None:
                with open(file, "rb") as f:
                    probe = f.read(262_144)
            fmt = whatsapp_export.looks_like_export(probe)
            if fmt is not None:
                parsed = whatsapp_export.parse(file.read_bytes(), name=display_name)
                if parsed["messages"]:
                    return {
                        "ok": True,
                        "kind": "whatsapp",
                        "reason": None,
                        "size": size,
                        "files": 1,
                        "detail": {
                            "role": "export",
                            "format": parsed["format"] or fmt,
                            "messages": len(parsed["messages"]),
                            "senders": len(parsed["senders"]),
                            "title": parsed["title"],
                        },
                    }
        return {"ok": False, "kind": None, "reason": "unknown", "size": size, "files": None, "detail": {}}


# ---------------------------------------------------------------- placement


def gmail_accounts() -> list[dict]:
    """Existing Gmail account slots on disk (`primary` and `gmail-<n>`)."""
    if not _can_read_disk():
        return []
    takeout = _takeout_dir()
    mbox = _mbox_path()
    sources = _sources_dir()
    out: list[dict] = []
    primary_zips = sorted(takeout.glob("*.zip")) if takeout.is_dir() else []
    if primary_zips or mbox.is_file():
        mtimes = [int(p.stat().st_mtime) for p in [*primary_zips, *([mbox] if mbox.is_file() else [])]]
        out.append({
            "id": "primary",
            "has_zip": bool(primary_zips),
            "has_mbox": mbox.is_file(),
            "mtime": max(mtimes, default=None),
        })
    seen_extra: set[str] = set()
    if sources.is_dir():
        for folder in sorted(p for p in sources.glob("gmail-*") if p.is_dir()):
            seen_extra.add(folder.name)
            zips = sorted(folder.glob("*.zip"))
            target_mbox = takeout / f"{folder.name}.mbox"
            if zips or target_mbox.is_file():
                mtimes = [int(p.stat().st_mtime) for p in [*zips, *([target_mbox] if target_mbox.is_file() else [])]]
                out.append({
                    "id": folder.name,
                    "has_zip": bool(zips),
                    "has_mbox": target_mbox.is_file(),
                    "mtime": max(mtimes, default=None),
                })
    if takeout.is_dir():
        for extra_mbox in sorted(takeout.glob("gmail-*.mbox")):
            acct = extra_mbox.stem
            if acct not in seen_extra:
                out.append({
                    "id": acct,
                    "has_zip": False,
                    "has_mbox": True,
                    "mtime": int(extra_mbox.stat().st_mtime),
                })
    return out


def _next_gmail_account_name() -> str:
    existing = {a["id"] for a in gmail_accounts()}
    sources = _sources_dir()
    if sources.is_dir():
        existing |= {p.name for p in sources.glob("gmail-*")}
    n = 2
    while f"gmail-{n}" in existing:
        n += 1
    return f"gmail-{n}"


def save_signal_key(raw_key: str) -> None:
    """Save the Signal backup recovery key strictly locally in `sources/signal/key.txt` (0600)."""
    cleaned = str(raw_key or "").strip()
    if not cleaned:
        raise IntakeError(t("informe a chave de recuperação do backup do Signal"), code="empty_key")
    folder = _sources_dir() / "signal"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "key.txt"
    tmp = folder / f".key.{secrets.token_hex(4)}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            out.write(cleaned + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def whatsapp_desktop_dir() -> Path:
    """Shared container of WhatsApp for Mac (never touch in `state()`: reading triggers macOS TCC)."""
    return Path.home() / "Library" / "Group Containers" / "group.net.whatsapp.WhatsApp.shared"


def whatsapp_local_available() -> bool:
    """True only inside the desktop window app on macOS, without probing the filesystem."""
    from .web import desktop_api

    return desktop_api.SHELL is not None and sys.platform == "darwin"


def _copy_sqlite_backup(source: Path, target: Path) -> None:
    """Consistent copy of a live SQLite database using the online backup API."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        src_con = db.read_only(source)
        try:
            dst_con = sqlite3.connect(tmp)
            try:
                src_con.backup(dst_con)
            finally:
                dst_con.close()
        finally:
            src_con.close()
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _copy_whatsapp_profile_photos(src_dir: Path, target_dir: Path) -> int:
    """Copy profile pictures from `Media/Profile` into `sources/whatsapp/Profile/` for `photos.py`."""
    from . import photos

    media_profile = src_dir / "Media" / "Profile"
    try:
        if not media_profile.is_dir():
            return 0
        entries = list(media_profile.iterdir())
    except OSError:
        return 0
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            st = entry.stat()
            if not entry.is_file() or not (0 < st.st_size <= photos.MAX_BYTES):
                continue
            dst = target_dir / entry.name
            if not dst.exists() or dst.stat().st_size != st.st_size or int(dst.stat().st_mtime) != int(st.st_mtime):
                shutil.copy2(entry, dst)
                with contextlib.suppress(OSError):
                    os.chmod(dst, 0o600)
            copied += 1
        except OSError:
            continue
    return copied


def _whatsapp_voice_candidates(chat_db: Path, container_dir: Path) -> list[tuple[Path, str, os.stat_result]]:
    """List distinct valid voice audio files (`ZMESSAGETYPE = 3`) inside `<container_dir>/Message/`.

    Never includes photos, videos, documents, files > `voice.MAX_FILE_BYTES`, or paths outside `Message/`.
    """
    src_con = db.read_only(chat_db)
    try:
        tbls = {r[0] for r in src_con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"ZWAMESSAGE", "ZWAMEDIAITEM"} <= tbls:
            return []
        msg_cols = {r[1] for r in src_con.execute("PRAGMA table_info(ZWAMESSAGE)")}
        med_cols = {r[1] for r in src_con.execute("PRAGMA table_info(ZWAMEDIAITEM)")}
        if "ZMEDIAITEM" not in msg_cols or "ZMEDIALOCALPATH" not in med_cols:
            return []
        raw_paths = [
            r[0]
            for r in src_con.execute(
                "SELECT DISTINCT mi.ZMEDIALOCALPATH"
                " FROM ZWAMESSAGE m JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM"
                " WHERE m.ZMESSAGETYPE = 3 AND mi.ZMEDIALOCALPATH IS NOT NULL AND mi.ZMEDIALOCALPATH != ''"
            )
        ]
    finally:
        src_con.close()

    seen: set[Path] = set()
    found: list[tuple[Path, str, os.stat_result]] = []
    for raw_p in raw_paths:
        resolved = voice.resolve_wa_voice_file(container_dir, raw_p)
        if resolved is None:
            continue
        src_file, rel_inside = resolved
        if src_file in seen:
            continue
        try:
            st = src_file.stat()
        except OSError:
            continue
        if not (0 < st.st_size <= voice.MAX_FILE_BYTES):
            continue
        seen.add(src_file)
        found.append((src_file, rel_inside, st))
    return found


def inspect_whatsapp_desktop() -> dict:
    """Count voice message files and total bytes in WhatsApp for Mac without copying anything.

    Never called from `state()`: callers invoke this only on explicit user interaction so
    macOS TCC prompts never fire uninvited on page load.
    """
    src_dir = Path(whatsapp_desktop_dir())
    chat_src = src_dir / "ChatStorage.sqlite"
    try:
        with open(chat_src, "rb") as probe:
            probe.read(16)
        found = _whatsapp_voice_candidates(chat_src, src_dir)
    except PermissionError:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None
    except (FileNotFoundError, NotADirectoryError):
        raise IntakeError("whatsapp_not_installed", code="whatsapp_not_installed") from None
    except sqlite3.OperationalError:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None
    except OSError as exc:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from exc
    return {
        "voice_files": len(found),
        "voice_bytes": sum(int(st.st_size) for _, _, st in found),
    }


def _copy_whatsapp_voice_files(
    candidates: list[tuple[Path, str, os.stat_result]],
    target_msg_dir: Path,
    *,
    on_progress=None,
) -> tuple[int, int]:
    """Copy validated `ZMESSAGETYPE = 3` audio files into `sources/whatsapp/Message/`."""
    if not candidates:
        return 0, 0
    total_needed = sum(int(st.st_size) for _, _, st in candidates)
    check_disk_space(total_needed, kind_hint="whatsapp")
    target_msg_dir.mkdir(parents=True, exist_ok=True)
    target_root = target_msg_dir.resolve()
    copied_files = 0
    copied_bytes = 0
    total_n = len(candidates)
    for idx, (src_file, rel_inside, st) in enumerate(candidates, start=1):
        try:
            dst = (target_msg_dir / rel_inside).resolve()
            if target_root not in dst.parents:
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists() or dst.stat().st_size != st.st_size or int(dst.stat().st_mtime) != int(st.st_mtime):
                shutil.copy2(src_file, dst)
                with contextlib.suppress(OSError):
                    os.chmod(dst, 0o600)
            copied_files += 1
            copied_bytes += int(st.st_size)
        except OSError:
            continue
        if on_progress and (idx == 1 or idx == total_n or idx % 200 == 0):
            on_progress(
                2,
                3,
                t(
                    "Copiando mensagens de voz ({done} de {total})…",
                    done=i18n.fmt_num(idx),
                    total=i18n.fmt_num(total_n),
                ),
            )
    return copied_files, copied_bytes


def copy_whatsapp_desktop(on_progress=None, *, include_voice: bool = True) -> dict:
    """Copy `ChatStorage.sqlite`, `ContactsV2.sqlite`, `Media/Profile`, and (when `include_voice`
    is True) voice message audio files (`ZMESSAGETYPE = 3` only, never photos or videos) from
    WhatsApp for Mac into `sources/whatsapp/`. Returns aggregate counts only."""
    src_dir = Path(whatsapp_desktop_dir())
    chat_src = src_dir / "ChatStorage.sqlite"
    try:
        with open(chat_src, "rb") as probe:
            probe.read(16)
    except PermissionError:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None
    except (FileNotFoundError, NotADirectoryError):
        raise IntakeError("whatsapp_not_installed", code="whatsapp_not_installed") from None
    except OSError as exc:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from exc

    dst_dir = _sources_dir() / "whatsapp"
    dst_dir.mkdir(parents=True, exist_ok=True)
    steps_total = 3 if include_voice else 2
    if on_progress:
        on_progress(0, steps_total, t("Copiando conversas do WhatsApp deste Mac…"))

    for stale in (
        "ChatStorage.sqlite-wal", "ChatStorage.sqlite-shm",
        "ContactsV2.sqlite-wal", "ContactsV2.sqlite-shm",
    ):
        with contextlib.suppress(OSError):
            (dst_dir / stale).unlink(missing_ok=True)

    try:
        _copy_sqlite_backup(chat_src, dst_dir / "ChatStorage.sqlite")
    except PermissionError:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None
    except FileNotFoundError:
        raise IntakeError("whatsapp_not_installed", code="whatsapp_not_installed") from None
    except sqlite3.OperationalError:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None

    if on_progress:
        on_progress(1, steps_total, t("Copiando contatos e fotos de perfil…"))

    contacts_src = src_dir / "ContactsV2.sqlite"
    has_contacts = False
    try:
        has_contacts = contacts_src.is_file()
    except PermissionError:
        raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None
    if has_contacts:
        try:
            _copy_sqlite_backup(contacts_src, dst_dir / "ContactsV2.sqlite")
        except (PermissionError, sqlite3.OperationalError):
            raise IntakeError("whatsapp_no_permission", code="whatsapp_no_permission") from None

    n_photos = _copy_whatsapp_profile_photos(src_dir, dst_dir / "Profile")

    n_voice = 0
    voice_bytes = 0
    if include_voice:
        candidates = _whatsapp_voice_candidates(dst_dir / "ChatStorage.sqlite", src_dir)
        n_voice, voice_bytes = _copy_whatsapp_voice_files(
            candidates, dst_dir / "Message", on_progress=on_progress
        )

    copied_con = db.read_only(dst_dir / "ChatStorage.sqlite")
    try:
        threads = int(copied_con.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0] or 0)
        messages = int(copied_con.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0] or 0)
    finally:
        copied_con.close()

    if on_progress:
        on_progress(steps_total, steps_total, t("Pronto."))
    out = {"threads": threads, "messages": messages, "photos": n_photos}
    if n_voice:
        out["voice"] = n_voice
        out["voice_bytes"] = voice_bytes
    return out


def save_whatsapp_me(raw_name: str) -> str:
    """Append the user's own WhatsApp display name to `whatsapp_my_names` in `config.json`."""
    cleaned = whatsapp_export.strip_bidi(str(raw_name or "")).strip()
    if not cleaned:
        raise IntakeError(t("informe qual nome é o seu"), code="invalid_name")
    try:
        validated = settings.validate("whatsapp_my_names", [cleaned])
    except ValueError as exc:
        raise IntakeError(str(exc), code="invalid_name") from None
    if not validated:
        raise IntakeError(t("informe qual nome é o seu"), code="invalid_name")
    chosen = validated[0]
    current = list(settings.get("whatsapp_my_names") or [])
    existing_keys = {whatsapp_export.wa_key(x) for x in current}
    if whatsapp_export.wa_key(chosen) not in existing_keys:
        current.append(chosen)
        settings.save({"whatsapp_my_names": current})
    return chosen


def _signal_key_present() -> bool:
    folder = _sources_dir() / "signal"
    for fname in ("key.txt", "chave.txt", "key"):
        p = folder / fname
        if p.is_file():
            try:
                if p.read_text(encoding="utf-8", errors="ignore").strip():
                    return True
            except OSError:
                continue
    return False


def place(
    path: Path | str,
    kind: str,
    *,
    name: str | None = None,
    account: str | None = None,
    key: str | None = None,
) -> dict:
    """Move a recognized export file to the exact place its importer reads, with safe names."""
    src = Path(path)
    if kind == "agenda":
        kind = "contacts"
    if kind not in CATALOG_BY_KEY:
        raise IntakeError(t("fonte desconhecida: {kind}", kind=kind), code="unknown_kind")

    info = recognize(src, name=name)
    if not info["ok"] or info["kind"] != kind:
        raise IntakeError(
            t("o arquivo não corresponde ao formato esperado para {kind}", kind=kind),
            code=info.get("reason") or "kind_mismatch",
        )

    sources = _sources_dir()
    takeout = _takeout_dir()
    mbox = _mbox_path()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())

    if kind == "contacts":
        folder = sources / "contacts"
        folder.mkdir(parents=True, exist_ok=True)
        dest = _replace_private(src, folder / "contacts.vcf", folder.glob("*.vcf"))
        return {"kind": kind, "path": dest.name}

    if kind == "whatsapp":
        folder = sources / "whatsapp"
        folder.mkdir(parents=True, exist_ok=True)
        role = info["detail"].get("role")
        if role == "export":
            exports_dir = folder / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)
            title = info["detail"].get("title")
            index = whatsapp_export.load_exports_index(exports_dir)
            live_names = {p.name for p in whatsapp_export.export_files(exports_dir)}
            index = {k: v for k, v in index.items() if k in live_names}
            tkey = whatsapp_export.wa_key(title) if title else ""
            replaced = []
            if tkey:
                for old_file in whatsapp_export.export_files(exports_dir):
                    if old_file.resolve() == src.resolve():
                        continue
                    old_meta = index.get(old_file.name) or {}
                    old_title = old_meta.get("title") or whatsapp_export.title_from_filename(old_file.name)
                    if not old_title and old_file.suffix.lower() == ".zip":
                        with contextlib.suppress(OSError, zipfile.BadZipFile, ValueError):
                            old_title = whatsapp_export.parse(old_file)["title"]
                    if old_title and whatsapp_export.wa_key(old_title) == tkey:
                        replaced.append(old_file)
                        index.pop(old_file.name, None)
            is_zip = zipfile.is_zipfile(src)
            ext = ".zip" if is_zip else ".txt"
            safe = sanitize_filename(name or src.name, default_stem=f"whatsapp-chat-{stamp}", suffix=ext)
            same_name = next((p for p in replaced if p.name == safe), None)
            dest = _replace_private(src, same_name or _unique_dest(exports_dir, safe), replaced)
            index[dest.name] = {"title": title}
            whatsapp_export.save_exports_index(exports_dir, index)
            return {"kind": kind, "path": f"exports/{dest.name}", "role": "export", "title": title}

        target_name = "ChatStorage.sqlite" if role == "chats" else "ContactsV2.sqlite"
        target = folder / target_name
        dest = _replace_private(src, target, (folder / f"{target_name}-wal", folder / f"{target_name}-shm"))
        return {"kind": kind, "path": dest.name, "role": role}

    if kind == "linkedin":
        folder = sources / "linkedin"
        folder.mkdir(parents=True, exist_ok=True)
        safe = sanitize_filename(name or src.name, default_stem=f"linkedin-{stamp}", suffix=".zip")
        dest = _replace_private(src, folder / safe, folder.glob("*.zip"))
        return {"kind": kind, "path": dest.name}

    if kind in ("facebook", "instagram", "twitter", "icq"):
        folder = sources / kind
        safe = sanitize_filename(name or src.name, default_stem=f"{kind}-{stamp}", suffix=".zip")
        dest = _move_private(src, _unique_dest(folder, safe))
        return {"kind": kind, "path": dest.name}

    if kind == "telegram":
        folder = sources / "telegram"
        if info["detail"].get("format") == "json":
            sub = _unique_dest(folder, f"export-{stamp}")
            sub.mkdir(parents=True, exist_ok=True)
            dest = _move_private(src, sub / "result.json")
            return {"kind": kind, "path": f"{sub.name}/{dest.name}"}
        safe = sanitize_filename(name or src.name, default_stem=f"telegram-{stamp}", suffix=".zip")
        dest = _move_private(src, _unique_dest(folder, safe))
        return {"kind": kind, "path": dest.name}

    if kind == "signal":
        folder = sources / "signal"
        folder.mkdir(parents=True, exist_ok=True)
        if info["detail"].get("at_root"):
            # `signal_backup.find_backup` expects `<subdir>/main` and `<subdir>/metadata`.
            sub = _unique_dest(folder, f"signal-backup-{stamp}")
            sub.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(src) as z:
                for member_name in ("main", "metadata"):
                    target = sub / member_name
                    with z.open(member_name) as zf, os.fdopen(
                        os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb"
                    ) as out:
                        shutil.copyfileobj(zf, out)
            with contextlib.suppress(OSError):
                src.unlink(missing_ok=True)
            placed_name = sub.name
        else:
            safe = sanitize_filename(name or src.name, default_stem=f"signal-{stamp}", suffix=".zip")
            dest = _move_private(src, _unique_dest(folder, safe))
            placed_name = dest.name
        if key and str(key).strip():
            save_signal_key(str(key))
        return {"kind": kind, "path": placed_name, "has_key": _signal_key_present()}

    if kind == "gmail":
        existing = gmail_accounts()
        chosen = (account or "").strip()
        if not existing:
            chosen = "primary"
        elif not chosen:
            raise IntakeError(
                t("já existe uma conta do Gmail: escolha se este arquivo substitui uma conta existente ou é outra conta"),
                code="gmail_account_choice",
                accounts=[a["id"] for a in existing],
            )

        unzipped = info["detail"].get("format") == "mbox"   # the mailbox itself: nothing to extract
        if chosen == "primary":
            takeout.mkdir(parents=True, exist_ok=True)
            # The old extracted .mbox goes too: the new zip is then extracted afresh.
            olds = [*takeout.glob("*.zip"), mbox]
            if unzipped:
                dest = _replace_private(src, mbox, olds)
                return {"kind": kind, "account": "primary", "path": dest.name}
            safe = sanitize_filename(name or src.name, default_stem=f"takeout-{stamp}", suffix=".zip")
            dest = _replace_private(src, takeout / safe, olds)
            return {"kind": kind, "account": "primary", "path": dest.name}

        if chosen == "new":
            acct_name = _next_gmail_account_name()
        elif re.fullmatch(r"gmail-[a-z0-9][a-z0-9_-]{0,30}", chosen):
            acct_name = chosen
        else:
            raise IntakeError(t("conta do Gmail inválida"), code="invalid_account")

        folder = sources / acct_name
        folder.mkdir(parents=True, exist_ok=True)
        extra_mbox = takeout / f"{acct_name}.mbox"
        olds = [*folder.glob("*.zip"), extra_mbox]
        if unzipped:
            dest = _replace_private(src, extra_mbox, olds)
            return {"kind": kind, "account": acct_name, "path": dest.name}
        safe = sanitize_filename(name or src.name, default_stem=f"takeout-{stamp}", suffix=".zip")
        dest = _replace_private(src, folder / safe, olds)
        return {"kind": kind, "account": acct_name, "path": f"{acct_name}/{dest.name}"}

    raise IntakeError(t("fonte desconhecida: {kind}", kind=kind), code="unknown_kind")


def prune_extracted_zips() -> int:
    """Delete internal Takeout `.zip` copies in `data/takeout/` and `sources/gmail-*/` once
    their target `.mbox` has been extracted in full (never touches zips outside those folders)."""
    if not _can_read_disk():
        return 0
    from . import extract as extract_mod

    takeout = _takeout_dir()
    mbox = _mbox_path()
    sources = _sources_dir()
    removed = 0

    if takeout.is_dir() and mbox.is_file():
        zips = sorted(takeout.glob("*.zip"))
        if len(zips) == 1:
            try:
                with zipfile.ZipFile(zips[0]) as z:
                    expected = extract_mod._one_mbox(z).file_size
                if mbox.stat().st_size == expected:
                    zips[0].unlink(missing_ok=True)
                    removed += 1
            except (OSError, zipfile.BadZipFile, SystemExit):
                pass

    if sources.is_dir():
        for folder in sorted(p for p in sources.glob("gmail-*") if p.is_dir()):
            target = takeout / f"{folder.name}.mbox"
            zips = sorted(folder.glob("*.zip"))
            if len(zips) == 1 and target.is_file():
                try:
                    with zipfile.ZipFile(zips[0]) as z:
                        expected = extract_mod._one_mbox(z).file_size
                    if target.stat().st_size == expected:
                        zips[0].unlink(missing_ok=True)
                        removed += 1
                except (OSError, zipfile.BadZipFile, SystemExit):
                    pass
    return removed


# ---------------------------------------------------------------- disk & DB state


def _files_fingerprint(files: list[Path]) -> str:
    if not files:
        return ""
    h = hashlib.sha256()
    for p in sorted(files, key=lambda x: str(x)):
        try:
            st = p.stat()
            h.update(f"{p.name}:{st.st_size}:{st.st_mtime_ns}\n".encode())
        except OSError:
            continue
    return h.hexdigest()[:24]


_IG_MEDIA_ONLY: dict[tuple, bool] = {}   # the parts of a download (path, size, time) -> media only?


def _instagram_media_only(folder: Path) -> bool:
    """True when the newest download copied into `sources/instagram/` holds media only.

    The upload screen refuses such a file; this is for one copied into the folder by hand, so
    the card says what is wrong instead of offering to import nothing.
    """
    parts = sources_instagram.find_export(folder)
    try:
        key = tuple((str(part), part.stat().st_size, part.stat().st_mtime_ns) for part in parts)
        if key not in _IG_MEDIA_ONLY:
            with sources_instagram.Export(parts) as export:
                found = export.media_only is not None
            _IG_MEDIA_ONLY.clear()
            _IG_MEDIA_ONLY[key] = found
        return _IG_MEDIA_ONLY[key]
    except (zipfile.BadZipFile, OSError, ValueError):
        return False


_export_people: tuple | None = None  # (the files as they were, what was found in them)


def _whatsapp_export_people(exports_dir: Path, files: list[Path]) -> tuple[list[dict], bool]:
    """Title and senders of each exported chat, and whether one could not be read. The screen asks
    at every visit: the chats are read again only when a file changed."""
    global _export_people
    if not files:
        return [], False
    marks = [str(exports_dir), settings.get("default_region")]
    for path in [*files, exports_dir / whatsapp_export.EXPORTS_INDEX]:
        with contextlib.suppress(OSError):
            st = path.stat()
            marks.append((path.name, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    kept = _export_people
    if kept is None or kept[0] != marks:
        parsed, any_corrupt = whatsapp_export.read_exports_dir(exports_dir)
        kept = _export_people = (marks, ([{"title": c.get("title"), "senders": c["senders"]} for _, c in parsed], any_corrupt))
    return kept[1]


def _inspect_source_disk(key: str) -> dict:
    """Return `{"files": list[Path], "problem": str | None, "extra": dict}` for one source."""
    if not _can_read_disk():
        return {"files": [], "problem": None, "extra": {}}
    sources = _sources_dir()
    takeout = _takeout_dir()
    mbox = _mbox_path()

    if key == "gmail":
        p_zips = sorted(takeout.glob("*.zip")) if takeout.is_dir() else []
        extra_zips: list[Path] = []
        multi_folder = False
        if sources.is_dir():
            for folder in sorted(p for p in sources.glob("gmail-*") if p.is_dir()):
                fz = sorted(folder.glob("*.zip"))
                if len(fz) > 1:
                    multi_folder = True
                extra_zips.extend(fz)
        mboxes = []
        if mbox.is_file():
            mboxes.append(mbox)
        if takeout.is_dir():
            mboxes.extend(sorted(p for p in takeout.glob("*.mbox") if p != mbox))
        all_files = [*p_zips, *extra_zips, *mboxes]
        problem = None
        if len(p_zips) > 1 or multi_folder:
            problem = "multiple_zips"
        elif any(not zipfile.is_zipfile(z) for z in [*p_zips, *extra_zips]):
            problem = "corrupt_file"
        needs_extract = bool(p_zips and not mbox.is_file())
        if sources.is_dir():
            for folder in sorted(p for p in sources.glob("gmail-*") if p.is_dir()):
                if list(folder.glob("*.zip")) and not (takeout / f"{folder.name}.mbox").is_file():
                    needs_extract = True
        return {
            "files": all_files,
            "mboxes": mboxes,
            "zips": [*p_zips, *extra_zips],
            "needs_extract": needs_extract,
            "problem": problem,
            "extra": {"accounts": gmail_accounts()},
        }

    if key == "contacts":
        folder = sources / "contacts"
        files = sorted(folder.glob("*.vcf")) if folder.is_dir() else []
        problem = None
        for f in files:
            try:
                with open(f, "rb") as fp:
                    head = fp.read(4096).lstrip(b"\xef\xbb\xbf \t\r\n")
                if head[:11].upper() != b"BEGIN:VCARD":
                    problem = "corrupt_file"
            except OSError:
                problem = "corrupt_file"
        return {"files": files, "problem": problem, "extra": {}}

    if key in ("linkedin", "facebook", "instagram", "twitter"):
        folder = sources / key
        files = sorted(folder.glob("*.zip")) if folder.is_dir() else []
        problem = "corrupt_file" if any(not zipfile.is_zipfile(f) for f in files) else None
        if key == "instagram" and files and problem is None and _instagram_media_only(folder):
            problem = "instagram_media_only"
        return {"files": files, "problem": problem, "extra": {}}

    if key == "telegram":
        folder = sources / "telegram"
        jsons = sorted(folder.rglob("result.json")) if folder.is_dir() else []
        zips = sorted(folder.glob("*.zip")) if folder.is_dir() else []
        files = [*jsons, *zips]
        problem = None
        if any(not zipfile.is_zipfile(z) for z in zips):
            problem = "corrupt_file"
        elif any(j.stat().st_size == 0 for j in jsons):
            problem = "corrupt_file"
        return {"files": files, "problem": problem, "extra": {}}

    if key == "signal":
        folder = sources / "signal"
        zips = sorted(folder.glob("*.zip")) if folder.is_dir() else []
        mains = [m for m in folder.rglob("main") if (m.parent / "metadata").is_file()] if folder.is_dir() else []
        files = [*zips, *mains]
        has_key = _signal_key_present()
        problem = None
        if any(not zipfile.is_zipfile(z) for z in zips):
            problem = "corrupt_file"
        elif files and not has_key:
            problem = "missing_signal_key"
        return {"files": files, "problem": problem, "extra": {"has_key": has_key}}

    if key == "whatsapp":
        folder = sources / "whatsapp"
        chats = folder / "ChatStorage.sqlite"
        contacts_db = folder / "ContactsV2.sqlite"
        has_chats = chats.is_file()
        has_contacts = contacts_db.is_file()
        exports_dir = folder / "exports"
        exp_files = whatsapp_export.export_files(exports_dir)
        parsed_exports, any_corrupt_exports = _whatsapp_export_people(exports_dir, exp_files)
        files = [p for p in (chats, contacts_db) if p.is_file()] + exp_files
        candidates: list[str] = []
        problem = None
        if any_corrupt_exports:
            problem = "corrupt_file"
        elif has_contacts and not has_chats and not parsed_exports:
            problem = "whatsapp_needs_chats"
        elif parsed_exports:
            owner_keys, candidates = whatsapp_export.resolve_owner(parsed_exports)
            if owner_keys is None:
                problem = "whatsapp_who_is_me"
        return {
            "files": files,
            "problem": problem,
            "extra": {
                "whatsapp_files": {
                    "chats": has_chats,
                    "contacts": has_contacts,
                    "exports": len(parsed_exports),
                },
                "whatsapp_candidates": candidates,
            },
        }

    if key == "icq":
        folder = sources / "icq"
        zips = sorted(folder.rglob("*.zip")) if folder.is_dir() else []
        idxs = [
            p for p in (sorted(folder.rglob("*.idx")) if folder.is_dir() else ())
            if p.stem.isdigit() and p.with_suffix(".dat").is_file()
        ]
        files = [*zips, *idxs]
        problem = "corrupt_file" if any(not zipfile.is_zipfile(z) for z in zips) else None
        return {"files": files, "problem": problem, "extra": {}}

    return {"files": [], "problem": None, "extra": {}}


def mark_imported_fingerprints(con) -> None:
    """Record disk fingerprints of currently imported sources in `meta` so same-second
    replacements in tests and quick consecutive uploads register as `received`."""
    if not _can_read_disk():
        return
    for item in CATALOG:
        key = item["key"]
        db_key = item["db_key"]
        disk = _inspect_source_disk(key)
        if not disk["files"] or disk["problem"] is not None:
            continue
        stamp_key = "ingested_at" if key == "gmail" else f"imported_at:{db_key}"
        if db.get_meta(con, stamp_key) is not None:
            db.set_meta(con, f"intake_fp:{key}", _files_fingerprint(disk["files"]))
    con.commit()


def gmail_needs_extract() -> bool:
    disk = _inspect_source_disk("gmail")
    return bool(disk.get("needs_extract"))


def gmail_needs_ingest(con) -> bool:
    disk = _inspect_source_disk("gmail")
    if disk.get("needs_extract"):
        return True
    mboxes = disk.get("mboxes") or []
    if not mboxes:
        return False
    raw = db.get_meta(con, "ingested_at")
    if raw is None:
        return True
    try:
        ingested_ts = int(float(raw))
    except (TypeError, ValueError):
        return True
    recorded_fp = db.get_meta(con, "intake_fp:gmail")
    current_fp = _files_fingerprint(disk["files"])
    if recorded_fp is not None:
        return current_fp != recorded_fp
    return any(int(p.stat().st_mtime) > ingested_ts for p in mboxes)


PROBLEM_TEXT: dict[str, str] = {
    "missing_signal_key": N_("Falta a chave de recuperação do backup do Signal."),
    "whatsapp_needs_chats": N_("Falta o arquivo ChatStorage.sqlite (você enviou apenas ContactsV2.sqlite)."),
    "whatsapp_who_is_me": N_("Falta indicar qual dos nomes nas conversas exportadas é o seu."),
    "corrupt_file": N_("Um arquivo desta fonte parece incompleto ou corrompido; envie novamente."),
    "multiple_zips": N_("Há mais de um arquivo .zip na mesma pasta de conta do Gmail."),
    "ingest_interrupted": N_("A leitura do e-mail parou no meio."),
    "instagram_media_only": N_(
        "O arquivo do Instagram nesta pasta só traz fotos e vídeos: as conversas e as listas de seguidores não "
        "vieram nele. Envie o outro arquivo .zip do mesmo download, ou peça de novo escolhendo \"Todas as "
        "informações disponíveis\", período \"Desde o início\" e formato \"JSON\"."
    ),
}


def _has_any_database_content(con, have: set[str]) -> bool:
    if "people" in have and con.execute("SELECT 1 FROM people WHERE is_me = 0 LIMIT 1").fetchone():
        return True
    for tbl in ("messages", "chat_messages", "cards", "social_events"):
        if tbl in have and con.execute(f"SELECT 1 FROM {tbl} LIMIT 1").fetchone():
            return True
    return False


def first_run(con) -> bool:
    """True when the database has nobody, no files have been received, and setup was not dismissed."""
    if str(db.DB).endswith("demo.db"):
        return False
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "meta" in have and db.get_meta(con, "intake_dismissed") == "1":
        return False
    if _has_any_database_content(con, have):
        return False
    if _can_read_disk():
        for item in CATALOG:
            if _inspect_source_disk(item["key"])["files"]:
                return False
    return True


def _owner_emails(con, have: set[str]) -> list[str]:
    found: list[str] = []
    for em in settings.get("me") or ():
        norm = em.strip().lower()
        if norm and norm not in found:
            found.append(norm)
    if "me" in have:
        for (em,) in con.execute(f"SELECT email FROM me WHERE {identity.MINE} ORDER BY n_sent DESC, email ASC"):
            norm = (em or "").strip().lower()
            if norm and norm not in found:
                found.append(norm)
    return found


def state(con, *, job_running: bool = False) -> dict:
    """Complete onboarding snapshot derived solely from disk files and SQLite."""
    from .web import data as web_data

    have = web_data.tables(con)
    db_sources = web_data.sources(con)["sources"]
    by_db_key = {s["key"]: s for s in db_sources}

    ingest_interrupted = (
        "meta" in have
        and db.get_meta(con, "ingest_state") == "running"
        and not job_running
    )

    out_sources: list[dict] = []
    any_received = False

    for item in CATALOG:
        key = item["key"]
        db_key = item["db_key"]
        disk = _inspect_source_disk(key)
        files = disk["files"]
        imported = by_db_key.get(db_key)
        imported_ts = imported.get("imported_ts") if imported else None
        if imported_ts is None and "meta" in have:
            raw_ts = db.get_meta(con, "ingested_at" if key == "gmail" else f"imported_at:{db_key}")
            if raw_ts is not None:
                with contextlib.suppress(TypeError, ValueError):
                    imported_ts = int(float(raw_ts))

        problem = disk["problem"]
        if key == "gmail" and ingest_interrupted and problem is None:
            problem = "ingest_interrupted"

        has_new = False
        if files:
            if key == "gmail":
                has_new = gmail_needs_ingest(con)
            elif imported_ts is None:
                has_new = True
            else:
                recorded_fp = db.get_meta(con, f"intake_fp:{key}") if "meta" in have else None
                if recorded_fp is not None:
                    has_new = _files_fingerprint(files) != recorded_fp
                else:
                    has_new = any(int(p.stat().st_mtime) > imported_ts for p in files)

        if problem is not None:
            status = "problem"
        elif has_new:
            status = "received"
            any_received = True
        elif imported is not None or imported_ts is not None:
            status = "imported"
        else:
            status = "none"

        waiting_since = db.get_meta(con, f"intake_waiting:{key}") if "meta" in have else None
        if status in ("received", "imported"):
            waiting_since = None

        total_bytes = 0
        for p in files:
            with contextlib.suppress(OSError):
                total_bytes += p.stat().st_size

        out_sources.append({
            "key": key,
            "db_key": db_key,
            "group": item["group"],
            "coming_soon": item["coming_soon"],
            "can_wait": item["can_wait"],
            "name": t(item["name"]) if key in ("contacts", "icq") else item["name"],
            "brings": t(item["brings"]),
            "wait": t(item["wait"]),
            "url": item["url"],
            "extra_urls": [{"label": lbl, "url": u} for lbl, u in item["extra_urls"]],
            "expected_file": t(item["expected_file"]),
            "steps": [t(step) for step in item["steps"]],
            "note": t(item["note"]) if item["note"] else None,
            "extra_note": t(item["extra_note"]) if item.get("extra_note") else None,
            "status": status,
            "files_count": len(files),
            "total_bytes": total_bytes,
            "has_new_files": has_new,
            "imported": imported,
            "problem": problem,
            "problem_text": t(PROBLEM_TEXT[problem]) if problem in PROBLEM_TEXT else None,
            "waiting_since": waiting_since,
            **disk["extra"],
        })

    from .web import updates_api

    owners = _owner_emails(con, have)
    gmail_entry = next((s for s in out_sources if s["key"] == "gmail"), None)
    gmail_active = bool(
        gmail_entry and (gmail_entry["status"] in ("received", "imported") or ingest_interrupted)
    )
    has_seed = bool(settings.get("me"))

    free_b, total_b = disk_usage_bytes()
    home_counts = web_data.home(con)
    dismissed = bool("meta" in have and db.get_meta(con, "intake_dismissed") == "1")
    is_first = (
        not str(db.DB).endswith("demo.db")
        and not dismissed
        and not any_received
        and not _has_any_database_content(con, have)
        and not any(s["files_count"] > 0 for s in out_sources)
    )

    return {
        "main_base": is_main_base(),
        "first_run": is_first,
        "dismissed": dismissed,
        "ingest_interrupted": ingest_interrupted,
        "owner_emails": owners,
        "needs_owner_email": bool(gmail_active and not has_seed),
        "pending_me": identity.pending_me(con),
        "me_needs_identify": updates_api._me_needs_identify(con),
        "whatsapp_local": {"available": whatsapp_local_available()},
        "disk": {"free_bytes": free_b, "total_bytes": total_b},
        "summary": {
            "people": home_counts["people"]["total"],
            "ranked": home_counts["people"]["ranked"],
            "orgs": home_counts["orgs"],
            "lists": home_counts["lists"],
            "sources_imported": len(db_sources),
        },
        "sources": out_sources,
    }


# ---------------------------------------------------------------- local AI info


def system_ram_bytes() -> int | None:
    """Total physical memory in bytes using stdlib only (`os.sysconf` or `ctypes`), else `None`."""
    try:
        if hasattr(os, "sysconf"):
            names = os.sysconf_names
            if "SC_PAGE_SIZE" in names and "SC_PHYS_PAGES" in names:
                page = int(os.sysconf("SC_PAGE_SIZE"))
                pages = int(os.sysconf("SC_PHYS_PAGES"))
                if page > 0 and pages > 0:
                    return page * pages
        if os.name == "nt":
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)) and stat.ullTotalPhys > 0:
                return int(stat.ullTotalPhys)
    except Exception:
        return None
    return None


def _platform_code() -> str:
    p = sys.platform
    if p == "darwin":
        return "darwin"
    if p.startswith("win"):
        return "win32"
    return "linux"


def _is_apple_silicon(plat: str | None = None) -> bool:
    code = _platform_code() if plat is None else plat
    return code == "darwin" and platform_mod.machine().lower() in ("arm64", "aarch64")


def _fetch_ollama_tags(url: str, timeout: float = 5.0, *, rewrite: bool = True) -> list[dict]:
    """Query Ollama's `/api/tags` strictly bypassing system HTTP proxies via `ollama.urlopen`."""
    with ollama.urlopen(url, timeout=timeout, rewrite=rewrite) as resp:
        payload = json.load(resp)
    models = payload.get("models", []) if isinstance(payload, dict) else []
    return models if isinstance(models, list) else []


def used_ollama_models() -> dict[str, list[str]]:
    """Models Saudade's local-AI steps use (including `story_reader_model` / `story_writer_model`
    from settings, ignoring any invalid `:cloud` tag)."""
    from . import circles, embed, orgs, pipeline, relations, resolve, tags, topics

    reader = str(settings.get("story_reader_model") or settings.DEFAULT_STORY_MODEL).strip()
    writer = str(settings.get("story_writer_model") or settings.DEFAULT_STORY_MODEL).strip()
    if "cloud" in reader.lower() or not reader:
        reader = settings.DEFAULT_STORY_MODEL
    if "cloud" in writer.lower() or not writer:
        writer = settings.DEFAULT_STORY_MODEL
    try:
        models_map = pipeline.gpu_models()
    except SystemExit:
        uses = [
            ("embed", embed.MODEL),
            ("topics", topics.LABEL_MODEL),
            ("judge", resolve.MODEL),
            ("orgs", orgs.MODEL),
            ("circulos", circles.NAME_MODEL),
            ("tag", tags.MODEL),
            ("story", reader),
            ("story", writer),
            ("fichas", reader),
            ("fichas", writer),
            ("relacoes-modelo", relations.MODEL),
        ]
        models_map = {}
        for cmd, m in uses:
            cmds = models_map.setdefault(m, [])
            if cmd not in cmds:
                cmds.append(cmd)
    return {m: cmds for m, cmds in models_map.items() if "cloud" not in m.lower()}


def _inspect_tags_payload(
    listed: list[dict],
    models_map: dict[str, list[str]],
    required_tags: set[str],
) -> tuple[list[dict], list[str], dict[str, int]]:
    from . import pipeline

    have_tags: set[str] = set()
    installed: list[dict] = []
    seen_installed: set[str] = set()
    sizes_by_tag: dict[str, int] = {}
    for entry in listed:
        if not isinstance(entry, dict):
            continue
        entry_tags: set[str] = set()
        for key in ("name", "model"):
            if entry.get(key):
                tag = pipeline._tag(str(entry[key]))
                have_tags.add(tag)
                entry_tags.add(tag)
        raw_name = str(entry.get("name") or entry.get("model") or "").strip()
        if not raw_name:
            continue
        norm_tag = pipeline._tag(raw_name)
        if norm_tag in seen_installed:
            continue
        seen_installed.add(norm_tag)
        raw_size = entry.get("size")
        size_bytes = (
            int(raw_size)
            if isinstance(raw_size, (int, float)) and not isinstance(raw_size, bool) and raw_size >= 0
            else 0
        )
        if size_bytes > 0:
            for tag in entry_tags:
                sizes_by_tag.setdefault(tag, size_bytes)
        installed.append({
            "name": raw_name,
            "size": size_bytes,
            "used": bool(entry_tags & required_tags),
        })
    missing = [model for model in models_map if pipeline._tag(model) not in have_tags]
    return installed, missing, sizes_by_tag


def _ignored_env_host(con=None) -> str | None:
    def _read(c) -> str | None:
        has_meta = c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
        return db.get_meta(c, "ollama_env_ignored") if has_meta else None

    if con is not None:
        with contextlib.suppress(sqlite3.Error):
            return _read(con)
        return None
    if str(db.DB) != ":memory:" and Path(db.DB).is_file():
        with contextlib.suppress(sqlite3.Error):
            own = db.connect()
            try:
                return _read(own)
            finally:
                own.close()
    return None


def ai_status(con=None) -> dict:
    """Read-only check of active Ollama availability, local Ollama status, `OLLAMA_HOST` hint,
    installed models, required models, and system RAM."""
    from . import pipeline

    models_map = used_ollama_models()
    required_tags = {pipeline._tag(m) for m in models_map}
    plat = _platform_code()
    apple_silicon = _is_apple_silicon(plat)
    active_base = ollama.base()
    remote = active_base != ollama.LOCAL

    error: str | None = None
    listed: list[dict] = []
    try:
        listed = _fetch_ollama_tags(pipeline.OLLAMA_TAGS)
        ollama_running = True
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
            raise
        ollama_running = False
        error = type(exc).__name__

    known_sizes: dict[str, int] = {}
    if ollama_running:
        installed, missing, active_sizes = _inspect_tags_payload(listed, models_map, required_tags)
        known_sizes.update(active_sizes)
    else:
        installed = []
        missing = list(models_map)

    if remote:
        local_error: str | None = None
        try:
            local_listed = _fetch_ollama_tags(pipeline.OLLAMA_TAGS, timeout=2.5, rewrite=False)
            local_running = True
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            local_running = False
            local_error = type(exc).__name__
        if local_running:
            local_installed, local_missing, local_sizes = _inspect_tags_payload(
                local_listed, models_map, required_tags
            )
            for tag, sz in local_sizes.items():
                known_sizes.setdefault(tag, sz)
        else:
            local_installed = []
            local_missing = list(models_map)
    else:
        local_running = ollama_running
        local_error = error
        local_installed = installed
        local_missing = missing

    detected_env = ollama.env_host()
    ignored_env = _ignored_env_host(con) if detected_env else None
    shown_env = detected_env if (detected_env and detected_env != active_base and detected_env != ignored_env) else None

    missing_set = set(missing)
    ram = system_ram_bytes()
    return {
        "host": {
            "base": active_base,
            "address": ollama.address(active_base),
            "remote": remote,
        },
        "local": {
            "base": ollama.LOCAL,
            "ollama_running": local_running,
            "error": local_error,
            "installed": local_installed,
            "missing_models": local_missing,
            "ready": local_running and not local_missing,
        },
        "env_host": shown_env,
        "ollama_running": ollama_running,
        "error": error,
        "platform": plat,
        "apple_silicon": apple_silicon,
        "ollama_url": "https://ollama.com/download",
        "ollama_tags_url": ollama.at(pipeline.OLLAMA_TAGS),
        "installed": installed,
        "models": [
            {
                "name": model,
                "commands": cmds,
                "installed": ollama_running and model not in missing_set,
                "size": known_sizes.get(pipeline._tag(model)),
            }
            for model, cmds in models_map.items()
        ],
        "missing_models": missing,
        "ready": ollama_running and not missing,
        "ram_bytes": ram,
        "ram_gb": round(ram / 2**30, 1) if ram else None,
    }


def save_ai_host(con, raw_host: str) -> str:
    """Save the user's explicit Ollama host choice (`""` = this computer; non-empty = private
    network machine validated with `ollama.check_private`). Remembers a dismissed `OLLAMA_HOST`
    in `meta` so the alert does not reappear for the same address."""
    if not isinstance(raw_host, str):
        raise IntakeError(t("informe o endereço do Ollama"), code="invalid_host")
    cleaned = raw_host.strip()
    if not cleaned:
        settings.save({"ollama_host": ""})
        if con is not None and (detected := ollama.env_host()):
            db.set_meta(con, "ollama_env_ignored", detected)
            con.commit()
        return ollama.LOCAL

    try:
        checked = settings.validate("ollama_host", cleaned)
    except ollama.HostError as exc:
        raise IntakeError(str(exc), code=exc.code) from None
    except ValueError as exc:
        raise IntakeError(str(exc), code="invalid_host") from None

    settings.save({"ollama_host": checked})
    if con is not None:
        if not checked:
            if detected := ollama.env_host():
                db.set_meta(con, "ollama_env_ignored", detected)
        else:
            con.execute("DELETE FROM meta WHERE key = 'ollama_env_ignored'")
        con.commit()
    return ollama.base()


def _fmt_pull_bytes(n: int) -> str:
    b = max(0, int(n))
    if b >= 2**30:
        return t("{n} GB", n=i18n.fmt_num(b / 2**30, 1))
    if b >= 2**20:
        return t("{n} MB", n=i18n.fmt_num(b / 2**20, 1 if b < 10 * 2**20 else 0))
    return t("{n} KB", n=i18n.fmt_num(max(1, round(b / 1024)), 0))


def validate_pull_model(raw_model) -> str:
    """Ensure `raw_model` is one of the local models Saudade uses (never `:cloud`)."""
    if not isinstance(raw_model, str) or not raw_model.strip():
        raise IntakeError(t("informe qual modelo baixar"), code="invalid_model")
    model = raw_model.strip()
    if "cloud" in model.lower():
        raise IntakeError(
            t("Modelo '{model}' roda fora desta máquina; recusado.", model=model),
            code="cloud_model",
        )
    from . import memoria

    allowed = set(used_ollama_models())
    for m_ask in (memoria.VECTOR_MODEL, memoria.ANSWER_MODEL):
        if m_ask and "cloud" not in m_ask.lower():
            allowed.add(m_ask)
    with contextlib.suppress(Exception):
        if memoria.path().is_file():
            cur_v = memoria.status().get("vector_model")
            if isinstance(cur_v, str) and cur_v and "cloud" not in cur_v.lower():
                allowed.add(cur_v)
    if model not in allowed:
        raise IntakeError(
            t("O modelo '{model}' não faz parte da lista usada pelo Saudade.", model=model),
            code="unknown_model",
        )
    return model


def _classify_pull_error(model: str, err_msg: str) -> IntakeError:
    low = err_msg.lower()
    if any(w in low for w in ("no space left", "not enough space", "disk full", "insufficient space", "enospc")):
        return IntakeError(
            t("Falta espaço em disco para baixar {model}: {reason}", model=model, reason=err_msg),
            code="disk_full",
        )
    return IntakeError(
        t("O Ollama recusou o download de {model}: {reason}", model=model, reason=err_msg),
        code="ollama_error",
    )


def pull_ollama_model(model: str, on_progress=None) -> dict:
    """Stream `POST {base}/api/pull` from the active Ollama and report `on_progress(done, total, detail)`."""
    model = validate_pull_model(model)
    target_addr = ollama.address()
    body = json.dumps({"model": model, "stream": True}).encode()
    request = urllib.request.Request(ollama.PULL_URL, body, {"Content-Type": "application/json"})

    try:
        resp_ctx = ollama.urlopen(request, timeout=600)
    except urllib.error.HTTPError as exc:
        raw_err = ""
        with contextlib.suppress(Exception):
            raw_err = exc.read().decode("utf-8", "replace")
        err_msg = ""
        if raw_err.strip():
            with contextlib.suppress(ValueError):
                parsed = json.loads(raw_err)
                if isinstance(parsed, dict):
                    err_msg = str(parsed.get("error") or "").strip()
            if not err_msg:
                err_msg = raw_err.strip()
        raise _classify_pull_error(model, err_msg or f"HTTP {exc.code}") from None
    except OSError as exc:
        raise IntakeError(
            t("O Ollama em {address} não respondeu ({error}).", address=target_addr, error=type(exc).__name__),
            code="ollama_unreachable",
            error_type=type(exc).__name__,
        ) from None

    saw_any = False
    saw_success = False
    last_done = 0
    last_total: int | None = None

    with resp_ctx as resp:
        while True:
            try:
                raw_line = resp.readline()
            except OSError as exc:
                raise IntakeError(
                    t("A conexão com o Ollama em {address} caiu durante o download de {model} ({error}).",
                      address=target_addr, model=model, error=type(exc).__name__),
                    code="ollama_unreachable",
                    error_type=type(exc).__name__,
                ) from None
            if not raw_line:
                break
            line = (
                raw_line.decode("utf-8", "replace").strip()
                if isinstance(raw_line, (bytes, bytearray))
                else str(raw_line).strip()
            )
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                raise IntakeError(
                    t("A conexão com o Ollama em {address} caiu durante o download de {model} ({error}).",
                      address=target_addr, model=model, error="JSONDecodeError"),
                    code="ollama_unreachable",
                    error_type="JSONDecodeError",
                ) from None
            if not isinstance(event, dict):
                continue
            saw_any = True
            err_msg = str(event.get("error") or "").strip()
            if err_msg:
                raise _classify_pull_error(model, err_msg)
            status_txt = str(event.get("status") or "").strip()
            if status_txt == "success":
                saw_success = True
            raw_tot = event.get("total")
            raw_done = event.get("completed")
            if isinstance(raw_tot, (int, float)) and not isinstance(raw_tot, bool) and raw_tot > 0:
                tot_b = int(raw_tot)
                done_b = (
                    max(0, min(tot_b, int(raw_done)))
                    if isinstance(raw_done, (int, float)) and not isinstance(raw_done, bool)
                    else 0
                )
                last_done, last_total = done_b, tot_b
                if on_progress is not None:
                    on_progress(
                        done_b,
                        tot_b,
                        t("Baixando {model}: {done} de {total}",
                          model=model, done=_fmt_pull_bytes(done_b), total=_fmt_pull_bytes(tot_b)),
                    )
            elif on_progress is not None and status_txt and status_txt != "success":
                if last_total is None:
                    on_progress(0, None, t("Preparando o download de {model}…", model=model))
                else:
                    on_progress(last_done, last_total, t("Verificando {model}…", model=model))

    if not saw_any or (not saw_success and (last_total is None or last_done < last_total)):
        raise IntakeError(
            t("A conexão com o Ollama em {address} caiu durante o download de {model} ({error}).",
              address=target_addr, model=model, error="EOFError"),
            code="ollama_unreachable",
            error_type="EOFError",
        )
    if on_progress is not None and last_total:
        on_progress(
            last_total,
            last_total,
            t("Baixando {model}: {done} de {total}",
              model=model, done=_fmt_pull_bytes(last_total), total=_fmt_pull_bytes(last_total)),
        )
    return {"model": model, "host": ollama.base(), "bytes": last_total or 0}
