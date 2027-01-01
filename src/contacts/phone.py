"""The iPhones the owner lets in: this computer's certificate, one key per phone, and the
one-time code that pairs a new one. The contract with the app is `docs/IPHONE.md`.

Everything is kept in a folder of its own beside the database it opens (`contacts.db.phone/`,
readable by the owner only): a demonstration base, or another person's, never lets in a phone
paired with this one. Of each phone's key only a hash is kept. Nothing here opens the network:
`contacts.web.phone_api` does, and only while the owner has the switch on.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

API = 1                 # goes up only when an older app could no longer read an answer
PORT = 8768
CODE_SECONDS = 10 * 60
CODE_TRIES = 5          # wrong codes before the code on the screen stops working
SEEN_EVERY = 60         # seconds between two notes of "last used" on the disk
MAX_PHONES = 20
MAX_NAME = 60


class PairError(ValueError):
    """The code is wrong, already used, or too old."""


def folder(db_path) -> Path:
    db_path = Path(db_path)
    return db_path.with_name(db_path.name + ".phone")


def _write_private(path: Path, data: bytes) -> None:
    """Whole or not at all, readable by the owner only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(data)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(name, default: str) -> str:
    """A phone's name as it is shown: one line, no control characters, not too long."""
    text = " ".join("".join(c if c.isprintable() else " " for c in name).split()) if isinstance(name, str) else ""
    return text[:MAX_NAME].strip() or default


# ------------------------------------------------------------------ certificate

def certificate(place: Path) -> tuple[Path, str]:
    """(file with the key and the certificate, its fingerprint), made on first use. The phone
    trusts this one certificate by its fingerprint, learnt from the QR code, and no authority."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization

    path = place / "server.pem"
    with contextlib.suppress(OSError, ValueError):
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        return path, fingerprint(cert.public_bytes(serialization.Encoding.DER))

    import datetime as dt

    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    who = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Saudade")])   # never the owner's name
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(who).issuer_name(who).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("saudade.local")]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM)
    _write_private(path, pem)
    return path, fingerprint(cert.public_bytes(serialization.Encoding.DER))


def fingerprint(der: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")


# ------------------------------------------------------------------ addresses

def private(address: str) -> bool:
    """An address of a home network, of a private one (Tailscale: 100.64.0.0/10) or of this
    computer: the only ones a phone may come from."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not (ip.is_global or ip.is_multicast or ip.is_unspecified)


def _route_address(towards: str) -> str | None:
    """This computer's address on the way to another one. Nothing is sent: a datagram socket
    that is only connected asks the system which way it would go."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((towards, 9))
        return s.getsockname()[0]
    return None


def _local_name() -> str | None:
    """`name.local`, when this computer announces it (macOS always, Linux with Avahi): the one
    address that stays right after the router gives the computer another number."""
    if sys.platform != "darwin" and not Path("/run/avahi-daemon/socket").exists():
        return None
    label = socket.gethostname().split(".")[0].lower()
    return f"{label}.local" if label and all(c.isalnum() or c == "-" for c in label) and label != "localhost" else None


def addresses(port: int) -> list[str]:
    """Where a phone finds this computer, in the order to try: home network, private network
    (the address Tailscale gives does not change), name."""
    found = [a for a in (_route_address("192.0.2.1"), _route_address("100.100.100.100"))
             if a and private(a) and not ipaddress.ip_address(a).is_loopback]
    if name := _local_name():
        found.append(name)
    return [f"{a}:{port}" for a in dict.fromkeys(found)]


def link(where: list[str], print_: str, code: str) -> str:
    """What the QR code holds (`docs/IPHONE.md`, Pairing)."""
    return f"saudade://pair?v={API}&a={quote(','.join(where), safe=':,')}&f={print_}&c={code}"


def qr_svg(text: str) -> str:
    """The code as an SVG image, black on white in both themes (cameras want the contrast)."""
    import io

    import segno

    out = io.BytesIO()
    segno.make(text, error="m", micro=False).save(out, kind="svg", xmldecl=False, svgns=True, border=3,
                                                  dark="#000", light="#fff", omitsize=True)
    return out.getvalue().decode()


# ------------------------------------------------------------------ the phones

class Phones:
    """The phones of one base. Safe to use from several threads; read again when the file
    changes, so a phone removed by another process stops working too."""

    def __init__(self, place: Path) -> None:
        self.place = Path(place)
        self.path = self.place / "phones.json"
        self._lock = threading.RLock()
        self._stamp = None
        self._state: dict = {"on": False, "port": PORT, "phones": []}
        self._noted: dict[str, float] = {}
        self._code: dict | None = None

    def _load(self) -> dict:
        try:
            info = self.path.stat()
            stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        if stamp != self._stamp:
            state: dict = {}
            if stamp is not None:
                try:
                    state = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return self._state      # not readable this instant: nobody loses access for it
                if not isinstance(state, dict):
                    state = {}
            port = state.get("port")
            self._state = {
                "on": state.get("on") is True,
                "port": port if type(port) is int and (port == 0 or 1024 <= port <= 65535) else PORT,
                "phones": [p for p in state.get("phones") or () if isinstance(p, dict) and p.get("id") and p.get("hash")],
            }
            self._stamp = stamp
        return self._state

    def _save(self) -> None:
        try:
            _write_private(self.path, json.dumps(self._state, ensure_ascii=False, indent=1).encode())
        except OSError:
            self._stamp = False      # what the disk refused does not count: read it again
            raise
        info = self.path.stat()
        self._stamp = (info.st_ino, info.st_mtime_ns, info.st_size)

    # -- the switch

    @property
    def on(self) -> bool:
        with self._lock:
            return self._load()["on"]

    @property
    def port(self) -> int:
        with self._lock:
            return self._load()["port"]

    def switch(self, on: bool) -> None:
        with self._lock:
            self._load()["on"] = bool(on)
            self._code = None
            self._save()

    # -- pairing

    def new_code(self) -> tuple[str, int]:
        """(a code for one phone, when it stops working). The one shown before stops now."""
        with self._lock:
            code = secrets.token_urlsafe(16)
            until = int(time.time()) + CODE_SECONDS
            self._code = {"hash": _hash(code), "until": time.monotonic() + CODE_SECONDS, "tries": 0}
            return code, until

    def pair(self, code, name, model) -> tuple[str, dict]:
        """(the new phone's key, the phone). The code is spent, whoever comes second."""
        with self._lock:
            waiting = self._code
            if waiting is None or time.monotonic() > waiting["until"]:
                self._code = None
                raise PairError()
            if not isinstance(code, str) or not secrets.compare_digest(_hash(code), waiting["hash"]):
                waiting["tries"] += 1
                if waiting["tries"] >= CODE_TRIES:
                    self._code = None
                raise PairError()
            self._code = None
            token = secrets.token_urlsafe(32)
            now = int(time.time())
            phone = {"id": secrets.token_hex(6), "name": clean_name(name, "iPhone"), "model": clean_name(model, ""),
                     "hash": _hash(token), "created": now, "seen": now}
            state = self._load()
            # Past the limit the phone not used for longest leaves: the list never grows forever.
            keep = sorted(state["phones"], key=lambda p: p.get("seen") or 0, reverse=True)[: MAX_PHONES - 1]
            state["phones"] = [*keep, phone]
            self._save()
            return token, self._shown(phone)

    def waiting(self) -> bool:
        """A code on the screen still waits for its phone."""
        with self._lock:
            return self._code is not None and time.monotonic() <= self._code["until"]

    # -- each request

    def check(self, token: str | None) -> dict | None:
        """The phone this key belongs to, or None. Notes that it was used, at most once a minute
        on the disk; a disk that refuses the note refuses nobody."""
        if not token:
            return None
        given = _hash(token)
        with self._lock:
            found = None
            for phone in self._load()["phones"]:
                if secrets.compare_digest(given, str(phone["hash"])):
                    found = phone
            if found is None:
                return None
            now = time.time()
            if now - self._noted.get(found["id"], 0) >= SEEN_EVERY:
                self._noted[found["id"]] = now
                found["seen"] = int(now)
                with contextlib.suppress(OSError):
                    self._save()
            return self._shown(found)

    def remove(self, phone_id: str) -> bool:
        with self._lock:
            state = self._load()
            rest = [p for p in state["phones"] if p["id"] != phone_id]
            if len(rest) == len(state["phones"]):
                return False
            state["phones"] = rest
            self._save()
            return True

    def listed(self) -> list[dict]:
        with self._lock:
            return sorted((self._shown(p) for p in self._load()["phones"]), key=lambda p: -(p["seen"] or 0))

    @staticmethod
    def _shown(phone: dict) -> dict:
        return {k: phone.get(k) for k in ("id", "name", "model", "created", "seen")}


_ALL: dict[str, Phones] = {}
_ALL_LOCK = threading.Lock()


def of(db_path) -> Phones:
    """The phones of the base at `db_path` (one object per base: the pairing code lives in it)."""
    place = folder(db_path)
    with _ALL_LOCK:
        return _ALL.setdefault(str(place), Phones(place))
