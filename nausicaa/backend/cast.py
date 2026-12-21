"""Caster vers un Chromecast ou une TV avec Chromecast intégré (Google TV de Tof : TCL 50C711), demande de Tof, idée
venue de catt (skorokithakis/catt, pas dans les dépôts d'Ubuntu) : même principe, intégré à Nausicaa.

- Découverte et commande par `python3-pychromecast` (Ubuntu 24.04 universe, 9.4), importé seulement à l'usage :
  absent, la fonctionnalité est grisée.
- La TV lit le fichier sur NOTRE petit serveur HTTP (`MediaServer`) : une adresse au hasard par fichier (jeton),
  rien d'autre n'est servi ; « Range » géré (la TV saute dans la vidéo) ; arrêté avec la diffusion.
- Sous-titres : un .srt / .vtt posé à côté de la vidéo, converti en WebVTT (le seul format du Chromecast).
- Formats : la TV ne lit pas tout (son DTS / AC3 / TrueHD, vieux codecs vidéo) ; `risks` le dit AVANT d'envoyer,
  d'après les pistes que mpv connaît déjà (pas de conversion : choix de Tof, solution simple).
"""

from __future__ import annotations

import http.server
import mimetypes
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..i18n import tr

DEBUG = bool(os.environ.get("NAUSICAA_DEBUG"))


def debug(*args):
    import sys
    print("[cast]", *args, file=sys.stderr, flush=True)


MEDIA_APP = "CC1AD845"                     # Default Media Receiver de Google
MEDIA_NS = "urn:x-cast:com.google.cast.media"
VIDEO_OK = {"h264", "hevc", "h265", "vp8", "vp9", "av1"}
AUDIO_OK = {"aac", "mp3", "opus", "vorbis", "flac", "pcm_s16le"}
CONTAINER_MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".mkv": "video/x-matroska",
                  ".webm": "video/webm", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
                  ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav"}


def available() -> bool:
    import importlib.util
    return importlib.util.find_spec("pychromecast") is not None


def mime_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return CONTAINER_MIME.get(ext) or mimetypes.guess_type(path)[0] or "video/mp4"


def risks(tracks: list[dict]) -> list[tuple[str, str]]:
    """Pistes que la TV risque de ne pas lire : [("video" | "audio", codec)] (pistes de track-list de mpv ; la
    piste CHOISIE si mpv en a choisi une, sinon la première)."""
    out = []
    for kind, ok in (("video", VIDEO_OK), ("audio", AUDIO_OK)):
        lst = [t for t in tracks if t.get("type") == kind and not t.get("albumart")]
        if not lst:
            continue
        chosen = next((t for t in lst if t.get("selected")), lst[0])
        codec = str(chosen.get("codec") or "").lower()
        if codec and codec not in ok:
            out.append((kind, codec))
    return out


def subtitle_beside(path: str) -> Optional[str]:
    """Sous-titres posés à côté de la vidéo (« Film.srt », « Film.fr.srt », « Film.vtt »)."""
    base = os.path.splitext(path)[0]
    folder = os.path.dirname(path) or "."
    stem = os.path.basename(base)
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return None
    for ext in (".vtt", ".srt"):
        for n in names:
            if n.lower().endswith(ext) and (n[:-len(ext)] == stem or n.startswith(stem + ".")):
                return os.path.join(folder, n)
    return None


TIME_RE = re.compile(r"(\d+:\d{2}:\d{2}),(\d{3})")


def srt_to_vtt(text: str) -> str:
    """SubRip → WebVTT : en-tête, virgules des temps en points, numéros de blocs gardés (permis)."""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("WEBVTT"):
        return text
    return "WEBVTT\n\n" + TIME_RE.sub(r"\1.\2", text)


def read_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read(8 * 1024 * 1024)
    utf16 = raw[:2] in (b"\xff\xfe", b"\xfe\xff")            # sous-titres enregistrés par le Bloc-notes
    for enc in (("utf-16",) if utf16 else ()) + ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def local_ip_for(host: str) -> str:
    """Adresse de CE PC vue par la TV (celle de l'interface qui mène à elle)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ------------------------------------------------ serveur des fichiers
class MediaServer:
    """Sert UNIQUEMENT les fichiers inscrits (/<jeton>/<nom>), avec « Range » ; textes (sous-titres) en mémoire."""

    def __init__(self, bind: str = "0.0.0.0"):
        self.files: dict[str, tuple[str, str]] = {}        # jeton → (chemin, type)
        self.texts: dict[str, tuple[bytes, str]] = {}      # jeton → (contenu, type)
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                if DEBUG:                       # NAUSICAA_DEBUG=1 : ce que la TV demande (Range compris)
                    debug("HTTP", self.command, self.path.split("/")[-1], self.headers.get("Range", "-"),
                          fmt % args)

            def do_HEAD(self):
                self._serve(head=True)

            def do_GET(self):
                self._serve(head=False)

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def _cors(self):
                # le Chromecast lit les sous-titres par une requête « cross-origin »
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Range, Content-Type")

            def _serve(self, head: bool):
                token = urllib.parse.urlparse(self.path).path.strip("/").split("/")[0]
                if token in server.texts:
                    data, mime = server.texts[token]
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    if not head:
                        self.wfile.write(data)
                    return
                entry = server.files.get(token)
                if entry is None:
                    self.send_error(404)
                    return
                path, mime = entry
                try:
                    f = open(path, "rb")
                except OSError:
                    self.send_error(404)
                    return
                with f:
                    size = os.fstat(f.fileno()).st_size
                    start, end = 0, size - 1
                    m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", "").strip())
                    partial = m is not None and (m.group(1) or m.group(2))
                    if partial:
                        if m.group(1):
                            start = int(m.group(1))
                            end = int(m.group(2)) if m.group(2) else size - 1
                        else:                                   # « bytes=-500 » : les 500 derniers
                            start = max(0, size - int(m.group(2)))
                        end = min(end, size - 1)
                        if start >= size or start > end:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    else:
                        self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(end - start + 1))
                    self.end_headers()
                    if head:
                        return
                    f.seek(start)
                    left = end - start + 1
                    try:
                        while left > 0:
                            chunk = f.read(min(256 * 1024, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass                                    # la TV coupe et redemande ailleurs : normal

        self.httpd = http.server.ThreadingHTTPServer((bind, 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def add_file(self, path: str, mime: str = "") -> str:
        token = secrets.token_urlsafe(16)
        self.files[token] = (path, mime or mime_of(path))
        return f"{token}/{urllib.parse.quote(os.path.basename(path))}"

    def add_text(self, data: str, mime: str, name: str) -> str:
        token = secrets.token_urlsafe(16)
        self.texts[token] = (data.encode("utf-8"), mime)
        return f"{token}/{urllib.parse.quote(name)}"

    def clear(self):
        self.files.clear()
        self.texts.clear()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ------------------------------------------------ appareils et diffusion
@dataclass
class CastDevice:
    name: str
    model: str
    host: str
    obj: Any                         # (hôte, port, uuid, modèle, nom) ; pychromecast.Chromecast une fois relié
    uid: str = ""                    # uuid annoncé (garde la case « Ne plus prévenir » même si l'adresse change)

    @property
    def key(self) -> str:
        return self.uid or self.name


def discover(timeout: float = 6.0) -> list[CastDevice]:
    """Chromecast et TV du réseau (zeroconf), triés par nom. Dans un FIL : bloque `timeout` secondes.

    PIÈGE (vu chez Tof) : un pychromecast.Chromecast fait par la découverte retrouve son adresse PAR zeroconf au
    moment de se relier ; la recherche arrêtée, `AssertionError` (zc.loop) dans le fil de pychromecast. On ne garde
    donc que l'adresse (CastInfo : hôte, port, uuid…) et `connect` relie par l'adresse, sans zeroconf."""
    import zeroconf
    from pychromecast import discovery
    zconf = zeroconf.Zeroconf()
    try:
        infos, browser = discovery.discover_chromecasts(timeout=timeout, zeroconf_instance=zconf)
        try:
            browser.stop_discovery()
        except Exception:        # noqa: BLE001
            pass
    finally:
        zconf.close()
    out = []
    for info in infos:
        if not info.host:
            continue
        out.append(CastDevice(str(info.friendly_name or info.host), str(info.model_name or ""), str(info.host),
                              (info.host, info.port or 8009, info.uuid, info.model_name or "", info.friendly_name or ""),
                              str(info.uuid or "")))
    return sorted(out, key=lambda d: d.name.casefold())


def connect(device: CastDevice):
    """pychromecast.Chromecast relié par l'adresse (déjà fait pour les faux appareils des tests)."""
    if not isinstance(device.obj, tuple):
        return device.obj
    import pychromecast
    cast = pychromecast.get_chromecast_from_host(device.obj, tries=2, retry_wait=2, timeout=10)
    device.obj = cast
    return cast


@dataclass
class CastState:
    state: str = "IDLE"              # PLAYING, PAUSED, BUFFERING, IDLE
    position: float = 0.0
    duration: float = 0.0
    idle_reason: str = ""            # FINISHED, ERROR, CANCELLED, INTERRUPTED
    at: float = 0.0                  # time.monotonic() de la dernière nouvelle


class CastSession:
    """Une diffusion vers un appareil : charger, lecture / pause, avance, volume, arrêt. `on_status(CastState)` est
    appelé depuis le fil de pychromecast (l'appelant repasse dans la boucle GLib)."""

    def __init__(self, device: CastDevice, on_status: Callable[[CastState], None],
                 server: Optional[MediaServer] = None):
        self.device = device
        self.on_status = on_status
        self.server = server or MediaServer()
        self.own_server = server is None
        self.status = CastState()
        self.base = ""
        self._waiting = False
        cast = connect(device)
        cast.wait(timeout=15)
        if getattr(cast, "status", True) is None:            # pas de réponse : TV éteinte, autre réseau, pare-feu
            try:
                cast.disconnect(timeout=1, blocking=False)
            except Exception:    # noqa: BLE001
                pass
            raise OSError(tr("« {0} » ne répond pas (TV éteinte, autre réseau ou pare-feu)").format(device.name))
        self.mc = cast.media_controller
        self.mc.register_status_listener(self)
        host = device.host or str(getattr(cast, "uri", "")).rsplit(":", 1)[0]
        self.base = f"http://{local_ip_for(host)}:{self.server.port}/"

    # écouteur de pychromecast
    def new_media_status(self, s):
        if DEBUG:
            debug("TV", getattr(s, "player_state", None), getattr(s, "idle_reason", None),
                  getattr(s, "current_time", None), getattr(s, "duration", None),
                  getattr(s, "content_type", None), getattr(s, "media_custom_data", None))
        if self._waiting:                    # la TV parle encore de la vidéo d'avant
            return
        st = CastState(str(getattr(s, "player_state", "") or "IDLE"),
                       float(getattr(s, "current_time", 0) or 0.0), float(getattr(s, "duration", 0) or 0.0),
                       str(getattr(s, "idle_reason", "") or ""), time.monotonic())
        if not st.duration and self.status.duration:
            st.duration = self.status.duration
        self.status = st
        self.on_status(st)

    def position(self) -> float:
        """Position estimée : la TV ne l'annonce qu'aux changements d'état."""
        st = self.status
        if st.state == "PLAYING" and st.at:
            pos = st.position + (time.monotonic() - st.at)
            return min(pos, st.duration) if st.duration else pos
        return st.position

    @property
    def playing(self) -> bool:
        return self.status.state in ("PLAYING", "BUFFERING")

    def expect(self, start: float):
        """Une nouvelle vidéo va être envoyée : ce que la TV dit d'ici là concerne l'ancienne."""
        self._waiting = True
        self.status = CastState("BUFFERING", start, 0.0, "", time.monotonic())

    def load(self, path: str, title: str = "", start: float = 0.0, subtitles: Optional[str] = None):
        self.server.clear()
        url = self.base + self.server.add_file(path)
        sub_url = None
        if subtitles:
            try:
                vtt = srt_to_vtt(read_text(subtitles))
                sub_url = self.base + self.server.add_text(vtt, "text/vtt", "sous-titres.vtt")
            except OSError:
                sub_url = None
        self.status = CastState("BUFFERING", start, 0.0, "", time.monotonic())
        kwargs = {"title": title or os.path.basename(path), "current_time": start or None}
        if sub_url:
            kwargs.update(subtitles=sub_url, subtitles_lang="fr-FR", subtitles_mime="text/vtt")
        self.ready_media_app()
        if DEBUG:
            debug("LOAD", url, mime_of(path), kwargs)
        self._waiting = False
        self.mc.play_media(url, mime_of(path), **kwargs)

    def ready_media_app(self, timeout: float = 20.0, force_after: float = 3.0):
        """Lecteur de la TV (Default Media Receiver) lancé ET prêt AVANT d'envoyer la vidéo.

        PIÈGE vu chez Tof (TCL 50C711, Google TV) : pychromecast 9.4 envoie la vidéo dès le PREMIER état où le
        lecteur apparaît ; la Google TV l'annonce d'abord sans son canal « media » → UnsupportedNamespace, rien ne
        démarre. On lance le lecteur, on redemande l'état jusqu'à voir ce canal ; s'il n'est toujours pas annoncé
        après `force_after` s, on l'ajoute nous-mêmes (le lecteur le comprend, il ne le dit simplement pas)."""
        cast = self.device.obj
        sc = getattr(cast, "socket_client", None)
        if sc is None:                                         # faux appareil des tests
            return
        if MEDIA_NS in sc.app_namespaces and getattr(sc.receiver_controller, "app_id", None) == MEDIA_APP:
            return
        rc = sc.receiver_controller
        rc.launch_app(MEDIA_APP)
        start = time.monotonic()
        asked = 0.0
        while time.monotonic() - start < timeout:
            running = getattr(rc, "app_id", None) == MEDIA_APP
            if running and MEDIA_NS in sc.app_namespaces:
                return
            if running and time.monotonic() - start > force_after:
                if DEBUG:
                    debug("canal media forcé ; canaux annoncés :", sc.app_namespaces)
                self._force_media_ns(sc)
                return
            if time.monotonic() - asked > 1.5:
                asked = time.monotonic()
                try:
                    rc.update_status()
                except Exception:    # noqa: BLE001 — réponse plus tard
                    pass
            time.sleep(0.25)
        raise OSError(tr("La TV n'a pas ouvert son lecteur vidéo."))

    def _force_media_ns(self, sc):
        """Canal « media » ajouté par nous, et GARDÉ : chaque nouvel état de la TV remplace la liste des canaux
        (pause, avance, volume échouaient ensuite de la même façon)."""
        def add():
            if MEDIA_NS in sc.app_namespaces or getattr(sc.receiver_controller, "app_id", None) != MEDIA_APP:
                return
            sc.app_namespaces = list(sc.app_namespaces) + [MEDIA_NS]
            dest = sc.destination_id
            fresh = dest not in getattr(sc, "_open_channels", [])
            sc._ensure_channel_connected(dest)                    # noqa: SLF001 — rien de public en 9.4
            handler = sc._handlers.get(MEDIA_NS)                   # noqa: SLF001
            if fresh and handler is not None:
                handler.channel_connected()
        if not getattr(sc, "_nausicaa_ns", False):
            original = sc.new_cast_status

            def new_cast_status(status):
                original(status)
                add()
            sc.new_cast_status = new_cast_status
            sc._nausicaa_ns = True        # écouteur = le socket_client lui-même : l'attribut d'instance passe devant
        add()

    def play(self):
        self.mc.play()

    def pause(self):
        self.mc.pause()

    def seek(self, seconds: float):
        self.status = CastState(self.status.state, max(0.0, seconds), self.status.duration, "", time.monotonic())
        self.mc.seek(max(0.0, seconds))

    def set_volume(self, fraction: float):
        try:
            self.device.obj.set_volume(max(0.0, min(1.0, fraction)))
        except Exception:        # noqa: BLE001 — TV qui refuse : le volume reste celui de la TV
            pass

    def stop(self):
        try:
            self.mc.stop()
        except Exception:        # noqa: BLE001 — TV déjà éteinte
            pass
        # vu chez Tof : la vidéo arrêtée, le lecteur restait ouvert (écran sombre, icône du cast au milieu) ;
        # on le ferme, la TV revient à ce qu'elle montrait avant (comme les applications de Google)
        try:
            self.device.obj.quit_app()
            time.sleep(0.3)          # le message part avant la déconnexion (appelé dans un fil)
        except Exception:        # noqa: BLE001
            pass
        try:
            self.device.obj.disconnect()
        except Exception:        # noqa: BLE001
            pass
        if self.own_server:
            self.server.close()
