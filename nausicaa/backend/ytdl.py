"""YouTube et les sites de vidéos par yt-dlp (demande de Tof : « Ouvrir une adresse » refusait YouTube).

mpv sait lire ces pages par son script intégré ytdl_hook, qui appelle yt-dlp : Nausicaa le coupait (ytdl=False).
Ici, on le rallume avec le MEILLEUR yt-dlp disponible, dans cet ordre :
1. la copie de Phémios (`~/.local/share/phemios/bin/yt-dlp`), tenue à jour par Phémios ;
2. la copie de Nausicaa (`~/.local/share/nausicaa/bin/yt-dlp`), installée depuis les Préférences ou le message
   d'erreur, mise à jour chaque semaine (`updater.py`) — demande de Tof : sans Phémios, le repli sur le yt-dlp
   d'Ubuntu 24.04 (2024.04) est bancal, YouTube le casse vite ;
3. celui du système.
YouTube demande aussi un moteur JavaScript à yt-dlp (≥ 2025.11) : deno de Phémios, puis de Nausicaa, sinon deno /
node ≥ 20 / bun du système (le node d'Ubuntu 24.04, 18, est trop vieux) — même choix que Phémios.
Qualité plafonnée à 1080p (une 4K en VP9 / AV1 par le processeur saccade sur bien des PC).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Optional

FORMAT = "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
# Clients YouTube essayés quand la vidéo échoue (vu chez Tof, tools/ytprobe.py, décembre 2026 : pour certaines
# vidéos, TOUTES les adresses du client par défaut — « TVHTML5 » — répondent 403, même par morceaux, en IPv4 comme
# en IPv6, avec ou sans cookies ; mweb / android_vr aussi ; « web_embedded » (lecteur intégré aux sites) donne un
# flux HLS image + son qui passe). Pas par défaut : web_embedded échoue sur les vidéos dont l'intégration est
# interdite (beaucoup de clips), le client par défaut marche pour la plupart.
FALLBACK_CLIENTS = ("web_embedded",)


def _data_home() -> str:
    return os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")


def phemios_bin() -> str:
    return os.path.join(_data_home(), "phemios", "bin")


def own_bin() -> str:
    """Dossier des copies de Nausicaa."""
    return os.path.join(_data_home(), "nausicaa", "bin")


def _exe(path: str) -> Optional[str]:
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else None


def program() -> Optional[str]:
    """Chemin de yt-dlp (exécutable), ou None."""
    forced = os.environ.get("NAUSICAA_YTDLP")                 # tests
    if forced:
        return _exe(forced)
    return (_exe(os.path.join(phemios_bin(), "yt-dlp")) or _exe(os.path.join(own_bin(), "yt-dlp"))
            or shutil.which("yt-dlp"))


def source(path: Optional[str] = None) -> str:
    """« phemios », « own » (copie de Nausicaa), « system », « none »."""
    path = program() if path is None else path
    if not path:
        return "none"
    folder = os.path.dirname(path)
    if folder == phemios_bin():
        return "phemios"
    if folder == own_bin():
        return "own"
    return "system"


def up_to_date(path: Optional[str]) -> bool:
    """Copie tenue à jour (Phémios ou Nausicaa) : on lui passe les options récentes (--js-runtimes)."""
    return source(path) in ("phemios", "own") or bool(os.environ.get("NAUSICAA_YTDLP_JS"))


def version(path: Optional[str] = None) -> Optional[str]:
    """Version de yt-dlp (le lance : à appeler dans un fil)."""
    path = program() if path is None else path
    if not path:
        return None
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip().splitlines()
    return out[-1] if r.returncode == 0 and out else None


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
    for folder in (phemios_bin(), own_bin()):
        own = _exe(os.path.join(folder, "deno"))
        if own:
            return "deno", own
    for name in ("deno", "node", "nodejs", "bun"):
        p = shutil.which(name)
        if not p or "," in p:
            continue
        if name in ("node", "nodejs") and _node_major(p) < 20:
            continue
        return ("node" if name == "nodejs" else name), p
    return "", ""


def mpv_options(client: str = "") -> dict:
    """Options de mpv : yt-dlp branché s'il y en a un, sinon ytdl coupé (comme avant). client : client YouTube
    imposé (relance après un échec, FALLBACK_CLIENTS)."""
    path = program()
    if not path or "," in path:                    # « , » sépare les script-opts de mpv
        return {"ytdl": False}
    opts = {"ytdl": True, "script_opts": f"ytdl_hook-ytdl_path={path}", "ytdl_format": FORMAT}
    raw = ["no-playlist="]                         # une vidéo : la file, c'est Nausicaa (pas celle de mpv)
    # --js-runtimes n'existe que depuis yt-dlp 2025.11 : celui d'Ubuntu 24.04 (2024.04) refuserait de démarrer.
    # Seulement pour une copie tenue à jour (Phémios, Nausicaa) : la version du système n'est pas connue sans
    # le lancer.
    name, js = js_runtime() if up_to_date(path) else ("", "")
    if name:
        raw.append(f"js-runtimes={name}:{js}")
    if client:
        raw.append(f"extractor-args=youtube:player_client={client}")
    opts["ytdl_raw_options"] = ",".join(raw)
    return opts


def is_youtube(url: str) -> bool:
    return bool(re.match(r"https?://([a-z0-9-]+\.)*(youtube\.com|youtu\.be|youtube-nocookie\.com)/", url, re.I))


def is_web_page(url: str) -> bool:
    """Adresse http(s) qui n'a pas l'air d'un fichier ni d'une liste de lecture (une page : YouTube…)."""
    if not re.match(r"https?://", url, re.I):
        return False
    tail = url.split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[-1].lower()
    from .media import MEDIA_EXTS
    return not tail.endswith(MEDIA_EXTS + (".m3u", ".m3u8", ".pls", ".xspf", ".mpd"))
