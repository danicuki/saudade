"""Read a Signal local backup (the folder with `main`, `metadata`, `files`).

Format and key derivation follow Signal's published source (libsignal
`account-keys` / `message-backup`, Signal-Android `LocalArchiver`):

    recovery key (64 chars) --HKDF--> backup key
    backup key --HKDF--> metadata key --AES-CTR--> backup id   (from `metadata`)
    backup key + backup id --HKDF--> HMAC key + AES key
    `main` = IV(16) | AES-256-CBC(gzip(length-delimited protobuf frames)) | HMAC-SHA256(32)

The recovery key is read from a local file and never printed or stored.
"""

from __future__ import annotations

import hmac
import itertools
import string
import zipfile
import zlib
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .i18n import t
from .proto import signal_backup_pb2 as pb


class BadKey(Exception):
    """The recovery key does not open this backup."""


def _hkdf(key: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=info).derive(key)


def backup_key(recovery_key: str) -> bytes:
    pool = "".join(recovery_key.split()).lower()
    if len(pool) != 64 or not pool.isalnum():
        raise BadKey(t("a chave de recuperação deve ter 64 letras e números"))
    return _hkdf(pool.encode(), b"20240801_SIGNAL_BACKUP_KEY", 32)


def backup_id_for(key: bytes, aci: bytes) -> bytes:
    return _hkdf(key, b"20241024_SIGNAL_BACKUP_ID:" + aci, 16)


def message_keys(key: bytes, backup_id: bytes) -> tuple[bytes, bytes]:
    """-> (HMAC key, AES key)"""
    material = _hkdf(key, b"20241007_SIGNAL_BACKUP_ENCRYPT_MESSAGE_BACKUP:" + backup_id, 64)
    return material[:32], material[32:]


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _fields(buf: bytes) -> dict[int, bytes | int]:
    """Tiny protobuf reader for the two-level `metadata` message."""
    out: dict[int, bytes | int] = {}
    pos = 0
    while pos < len(buf):
        tag, pos = _varint(buf, pos)
        if tag & 7 == 0:
            out[tag >> 3], pos = _varint(buf, pos)
        elif tag & 7 == 2:
            size, pos = _varint(buf, pos)
            out[tag >> 3] = buf[pos : pos + size]
            pos += size
        else:
            raise ValueError("unexpected field in backup metadata")
    return out


def backup_id_from_metadata(key: bytes, metadata: bytes) -> bytes:
    encrypted = _fields(_fields(metadata)[2])
    iv, ciphertext = encrypted[1], encrypted[2]
    metadata_key = _hkdf(key, b"20241011_SIGNAL_LOCAL_BACKUP_METADATA_KEY", 32)
    # Aes256Ctr32: 12-byte nonce followed by a 32-bit counter starting at zero.
    cipher = Cipher(algorithms.AES(metadata_key), modes.CTR(iv + b"\x00\x00\x00\x00")).decryptor()
    return cipher.update(ciphertext) + cipher.finalize()


def encrypt_metadata(key: bytes, backup_id: bytes, iv: bytes) -> bytes:
    """Inverse of `backup_id_from_metadata` (used to build test backups)."""
    metadata_key = _hkdf(key, b"20241011_SIGNAL_LOCAL_BACKUP_METADATA_KEY", 32)
    cipher = Cipher(algorithms.AES(metadata_key), modes.CTR(iv + b"\x00\x00\x00\x00")).encryptor()
    inner = b"\x0a\x0c" + iv + b"\x12\x10" + cipher.update(backup_id) + cipher.finalize()
    return b"\x08\x01\x12" + bytes([len(inner)]) + inner


def decrypt_main(main: bytes, hmac_key: bytes, aes_key: bytes) -> bytes:
    """-> the decompressed stream of length-delimited frames."""
    body, mac = main[:-32], main[-32:]
    if not hmac.compare_digest(hmac.new(hmac_key, body, sha256).digest(), mac):
        raise BadKey(t("a chave não confere com este backup"))
    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(body[:16])).decryptor()
    padded = cipher.update(body[16:]) + cipher.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    compressed = unpadder.update(padded) + unpadder.finalize()
    return zlib.decompressobj(wbits=31).decompress(compressed)  # trailing padding is ignored


def encrypt_main(frames: bytes, hmac_key: bytes, aes_key: bytes, iv: bytes) -> bytes:
    """Inverse of `decrypt_main` (used to build test backups)."""
    gz = zlib.compressobj(wbits=31)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(gz.compress(frames) + gz.flush()) + padder.finalize()
    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).encryptor()
    body = iv + cipher.update(padded) + cipher.finalize()
    return body + hmac.new(hmac_key, body, sha256).digest()


def frames(stream: bytes):
    """Yield (BackupInfo, then Frame, Frame, ...) from a decrypted stream."""
    pos = 0
    first = True
    while pos < len(stream):
        size, pos = _varint(stream, pos)
        message = pb.BackupInfo() if first else pb.Frame()
        message.ParseFromString(stream[pos : pos + size])
        pos += size
        first = False
        yield message


def find_backup(folder: Path) -> tuple[bytes, bytes] | None:
    """Newest backup under `folder`, as (main, metadata) bytes. Accepts the
    backup directory itself or a zip of it."""
    candidates: list[tuple[str, object]] = []
    for main in folder.rglob("main"):
        if (main.parent / "metadata").is_file():
            candidates.append((main.parent.name, main.parent))
    for archive in folder.glob("*.zip"):
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                if name.endswith("/main") and name[:-4] + "metadata" in z.namelist():
                    candidates.append((name.split("/")[-2], (archive, name[:-4])))
    if not candidates:
        return None
    _, where = max(candidates, key=lambda c: c[0])
    if isinstance(where, Path):
        return (where / "main").read_bytes(), (where / "metadata").read_bytes()
    archive, prefix = where
    with zipfile.ZipFile(archive) as z:
        return z.read(prefix + "main"), z.read(prefix + "metadata")


def _spellings(recovery_key: str):
    """The key as written, then (if it contains up to two kinds of stray symbol,
    e.g. a character replaced by '#') every way of reading those symbols."""
    pool = "".join(recovery_key.split()).lower()
    symbols = sorted({c for c in pool if not c.isalnum()})
    if not symbols:
        yield pool
    elif len(pool) == 64 and len(symbols) <= 2:
        for combo in itertools.product(string.ascii_lowercase + string.digits, repeat=len(symbols)):
            yield pool.translate(str.maketrans(dict(zip(symbols, combo))))
    else:
        raise BadKey(t("a chave de recuperação deve ter 64 letras e números"))


def open_backup(folder: Path, recovery_key: str):
    """-> iterator of frames for the newest backup in `folder`."""
    found = find_backup(folder)
    if found is None:
        raise FileNotFoundError(folder)
    main, metadata = found
    for spelling in _spellings(recovery_key):
        key = backup_key(spelling)
        hmac_key, aes_key = message_keys(key, backup_id_from_metadata(key, metadata))
        try:
            return frames(decrypt_main(main, hmac_key, aes_key))  # the HMAC proves the key
        except BadKey:
            continue
    raise BadKey(t("a chave não confere com este backup"))
