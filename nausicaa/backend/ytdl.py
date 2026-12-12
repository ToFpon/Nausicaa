"""YouTube et les sites de vidéos par yt-dlp (demande de Tof : « Ouvrir une adresse » refusait YouTube).

mpv sait lire ces pages par son script intégré ytdl_hook, qui appelle yt-dlp : Nausicaa le coupait (ytdl=False).
Ici, on le rallume avec le MEILLEUR yt-dlp disponible :
- la copie de Phémios (`~/.local/share/phemios/bin/yt-dlp`), tenue à jour par Phémios — celle d'apt est figée et
  YouTube la casse vite (2024.04.09 dans Ubuntu 24.04) ;
- sinon celui du système.
YouTube demande aussi un moteur JavaScript à yt-dlp (≥ 2025.11) : le deno de Phémios, sinon deno / node ≥ 20 / bun
du système (le node d'Ubuntu 24.04, 18, est trop vieux) — même choix que Phémios.
Qualité plafonnée à 1080p (une 4K en VP9 / AV1 par le processeur saccade sur bien des PC).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Optional

FORMAT = "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"


def _phemios_bin() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "phemios", "bin")


def program() -> Optional[str]:
    """Chemin de yt-dlp (exécutable), ou None."""
    forced = os.environ.get("NAUSICAA_YTDLP")                 # tests
    if forced:
        return forced if os.access(forced, os.X_OK) else None
    own = os.path.join(_phemios_bin(), "yt-dlp")
    if os.path.isfile(own) and os.access(own, os.X_OK):
        return own
    return shutil.which("yt-dlp")


def from_phemios(path: Optional[str]) -> bool:
    return bool(path) and os.path.dirname(path) == _phemios_bin()


def _node_major(path: str) -> int:
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL)
        m = re.match(r"v(\d+)", r.stdout.strip())
        return int(m.group(1)) if m else 0
    except (OSError, subprocess.SubprocessError):
        return 0


def js_runtime() -> tuple[str, str]:
    """(nom, chemin) du moteur JavaScript pour yt-dlp, ou ("", "")."""
    own = os.path.join(_phemios_bin(), "deno")
    if os.path.isfile(own) and os.access(own, os.X_OK):
        return "deno", own
    for name in ("deno", "node", "nodejs", "bun"):
        p = shutil.which(name)
        if not p or "," in p:
            continue
        if name in ("node", "nodejs") and _node_major(p) < 20:
            continue
        return ("node" if name == "nodejs" else name), p
    return "", ""


def mpv_options() -> dict:
    """Options de mpv : yt-dlp branché s'il y en a un, sinon ytdl coupé (comme avant)."""
    path = program()
    if not path or "," in path:                    # « , » sépare les script-opts de mpv
        return {"ytdl": False}
    opts = {"ytdl": True, "script_opts": f"ytdl_hook-ytdl_path={path}", "ytdl_format": FORMAT}
    raw = ["no-playlist="]                         # une vidéo : la file, c'est Nausicaa (pas celle de mpv)
    # --js-runtimes n'existe que depuis yt-dlp 2025.11 : celui d'Ubuntu 24.04 (2024.04) refuserait de démarrer.
    # Seulement pour la copie de Phémios, toujours à jour (sa version n'est pas connue sans le lancer).
    name, js = js_runtime() if from_phemios(path) or os.environ.get("NAUSICAA_YTDLP_JS") else ("", "")
    if name:
        raw.append(f"js-runtimes={name}:{js}")
    opts["ytdl_raw_options"] = ",".join(raw)
    return opts


def is_web_page(url: str) -> bool:
    """Adresse http(s) qui n'a pas l'air d'un fichier ni d'une liste de lecture (une page : YouTube…)."""
    if not re.match(r"https?://", url, re.I):
        return False
    tail = url.split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[-1].lower()
    from .media import MEDIA_EXTS
    return not tail.endswith(MEDIA_EXTS + (".m3u", ".m3u8", ".pls", ".xspf", ".mpd"))
