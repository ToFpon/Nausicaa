"""Copie de yt-dlp (et de deno, moteur JavaScript que YouTube demande) propre à Nausicaa, dans
`~/.local/share/nausicaa/bin` — repris de Phémios (`phemios/backend/updater.py`). Demande de Tof : sans Phémios, le
yt-dlp d'Ubuntu 24.04 est figé et YouTube le casse ; entorse acceptée à « paquets apt seulement », comme Phémios.
Jamais installé tout seul : bouton des Préférences ou du message d'erreur ; ensuite mis à jour chaque semaine.
Si Phémios est là, ses copies servent et rien n'est téléchargé ici.

Binaires OFFICIELS seulement (versions de GitHub de yt-dlp et de deno), empreinte SHA-256 vérifiée contre celle que
le projet publie à côté ; écrits sous un nom caché, fsync, puis `os.replace` : un téléchargement coupé ne laisse
jamais un programme à moitié écrit. Le zipapp de yt-dlp demande Python ≥ 3.9 (Ubuntu 24.04 : 3.12).
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import re
import tempfile
import urllib.request
import zipfile
from typing import Callable, Optional

from . import ytdl

YTDLP_BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest"
DENO_BASE = "https://github.com/denoland/deno/releases/latest"
MAX_BYTES = 200 * 1024 * 1024
TIMEOUT = 60
USER_AGENT = "Nausicaa (yt-dlp updater)"
YTDLP_SIZE = "3 Mo"                 # tailles annoncées (Préférences)
DENO_SIZE = "40 Mo"

Progress = Callable[[str, float], None]      # (quoi : « yt-dlp » / « deno », 0..1)


class UpdateError(Exception):
    pass


def _open(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=TIMEOUT)


def fetch(url: str, progress: Optional[Callable[[float], None]] = None, limit: int = MAX_BYTES) -> bytes:
    try:
        with _open(url) as r:
            total = int(r.headers.get("Content-Length") or 0)
            buf = io.BytesIO()
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                buf.write(chunk)
                if buf.tell() > limit:
                    raise UpdateError("too big")
                if progress and total:
                    progress(min(1.0, buf.tell() / total))
            return buf.getvalue()
    except OSError as e:                 # URLError, HTTPError, délai
        raise UpdateError(str(getattr(e, "reason", e))) from None


def latest_tag(base: str = YTDLP_BASE) -> str:
    """Dernière version publiée (l'adresse « latest » redirige vers « …/tag/2026.11.23 »)."""
    try:
        with _open(base) as r:
            final = r.geturl()
    except OSError as e:
        raise UpdateError(str(getattr(e, "reason", e))) from None
    m = re.search(r"/tag/([^/?#]+)", final)
    if not m:
        raise UpdateError("no tag")
    return m.group(1).lstrip("v")


def expected_sum(sums: str, name: str) -> str:
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise UpdateError(f"no checksum for {name}")


def _check(data: bytes, digest: str):
    if hashlib.sha256(data).hexdigest() != digest:
        raise UpdateError("checksum mismatch")


def _install(data: bytes, name: str) -> str:
    folder = ytdl.own_bin()
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{name}-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o755)
        target = os.path.join(folder, name)
        os.replace(tmp, target)
        dfd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
        return target
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def install_ytdlp(progress: Optional[Callable[[float], None]] = None, base: str = YTDLP_BASE) -> str:
    """Télécharge, vérifie et pose le yt-dlp officiel ; renvoie sa version."""
    sums = fetch(f"{base}/download/SHA2-256SUMS", limit=1024 * 1024).decode("utf-8", "replace")
    digest = expected_sum(sums, "yt-dlp")
    data = fetch(f"{base}/download/yt-dlp", progress)
    _check(data, digest)
    if not data.startswith(b"#!") or b"PK" not in data[:4096]:
        raise UpdateError("not a zipapp")
    target = _install(data, "yt-dlp")
    v = ytdl.version(target)
    if not v:
        raise UpdateError("does not run")
    return v


def deno_asset() -> str:
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(
        platform.machine().lower())
    if arch is None:
        raise UpdateError(f"no deno for {platform.machine()}")
    return f"deno-{arch}-unknown-linux-gnu.zip"


def install_deno(progress: Optional[Callable[[float], None]] = None, base: str = DENO_BASE) -> str:
    """Télécharge, vérifie et pose deno ; renvoie son chemin."""
    asset = deno_asset()
    digest = expected_sum(fetch(f"{base}/download/{asset}.sha256sum", limit=64 * 1024).decode(
        "utf-8", "replace"), asset)
    data = fetch(f"{base}/download/{asset}", progress)
    _check(data, digest)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            binary = z.read("deno")
    except (zipfile.BadZipFile, KeyError):
        raise UpdateError("bad zip") from None
    return _install(binary, "deno")


def install_all(progress: Optional[Progress] = None, ytdlp_base: str = YTDLP_BASE,
                deno_base: str = DENO_BASE) -> tuple[str, bool]:
    """yt-dlp, puis deno s'il n'y a aucun moteur JavaScript utilisable. Renvoie (version, deno installé)."""
    v = install_ytdlp(lambda f: progress("yt-dlp", f) if progress else None, ytdlp_base)
    deno = False
    if not ytdl.js_runtime()[0]:
        install_deno(lambda f: progress("deno", f) if progress else None, deno_base)
        deno = True
    return v, deno


def remove_own():
    """Copies de Nausicaa retirées (retour au yt-dlp de Phémios ou du système)."""
    for name in ("yt-dlp", "deno"):
        try:
            os.remove(os.path.join(ytdl.own_bin(), name))
        except FileNotFoundError:
            pass
