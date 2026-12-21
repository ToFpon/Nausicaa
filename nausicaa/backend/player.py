"""Le moteur : libmpv, piloté depuis la boucle GLib.

mpv prévient depuis SES fils (propriétés observées, événements) : chaque valeur est rangée puis
remise à la boucle GLib par un seul idle_add en attente à la fois (une rafale de time-pos ne
déborde pas la boucle). Les écouteurs ne sont donc appelés que dans le fil principal.

Image : vo="libmpv", dessinée par ui/video.py (Gtk.GLArea + API de rendu OpenGL de mpv).
Sans interface (tests) : Player(video=False) → vo=null.

keep_open : à la fin d'un fichier, mpv garde la dernière image et passe eof-reached à vrai ; c'est
nous qui enchaînons (file, répétition, reprise), pas la liste interne de mpv (jamais utilisée).
"""

from __future__ import annotations

import locale
import os
import sys
import threading
from typing import Callable, Optional

from gi.repository import GLib

import mpv

OBSERVED = ("pause", "time-pos", "duration", "eof-reached", "volume", "mute", "track-list",
            "media-title", "vid", "dwidth", "dheight", "seekable", "paused-for-cache", "chapter-list",
            "sub-visibility", "speed", "audio-out-params", "metadata", "cache-buffering-state")
# propriétés qui parlent encore de l'ANCIEN fichier tant que le nouveau n'est pas ouvert
OF_FILE = ("time-pos", "duration", "eof-reached", "metadata")
CLIENT_NAME = "Nausicaa"          # nom du flux dans PipeWire / PulseAudio (sinon « mpv »)
STREAM_CHECKS_MS = (150, 1000, 2500)   # après l'ouverture de la sortie son (PipeWire restaure tard)
DEBUG = bool(os.environ.get("NAUSICAA_DEBUG"))


def _debug(*args):
    if DEBUG:
        print("nausicaa:", *args, file=sys.stderr, flush=True)



def _arg(path: str):
    """Chemin pour mpv : python-mpv l'encode en UTF-8, un nom qui n'en est pas (clé FAT, vieux partage
    Samba : « caf\\xe9.mp4 ») levait UnicodeEncodeError — rien ne se lisait, sans message. Ce nom-là part
    en octets, tel qu'il est sur le disque."""
    try:
        path.encode("utf-8")
        return path
    except UnicodeEncodeError:
        return os.fsencode(path)

class Player:
    def __init__(self, video: bool = True, audio_output: str = "", **options):
        # mpv refuse de démarrer si les nombres ne s'écrivent pas avec un point (LC_NUMERIC=fr…)
        locale.setlocale(locale.LC_NUMERIC, "C")
        self.entry_id = None                    # numéro donné par mpv au fichier ouvert (loadfile)
        opts = dict(vo="libmpv" if video else "null", keep_open="yes", idle="yes",
                    input_default_bindings=False, input_vo_keyboard=False, osc=False, osd_level=0,
                    sub_auto="fuzzy", audio_file_auto="fuzzy", ytdl=False,
                    screenshot_format="png", hr_seek="yes", force_seekable="yes",
                    volume_max=150, audio_client_name=CLIENT_NAME,
                    # flux (YouTube…) : connexion coupée par le serveur, surtout après un saut → ffmpeg se
                    # reconnecte au lieu de rester planté (vu chez Tof : « on avance dans la vidéo, ça se bloque ») ;
                    # 100 Mo gardés derrière la lecture : revenir un peu en arrière ne recharge rien
                    stream_lavf_o="reconnect=1,reconnect_streamed=1,reconnect_delay_max=5",
                    demuxer_max_back_bytes="100MiB")
        if DEBUG:                               # NAUSICAA_DEBUG=1 : le journal de mpv (réseau, yt-dlp…)
            opts["log_handler"] = lambda level, prefix, text: print(f"mpv [{prefix}] {level}: {text}",
                                                                     end="" if text.endswith("\n") else "\n",
                                                                     file=sys.stderr, flush=True)
            opts["loglevel"] = "info"
        if audio_output:
            opts["ao"] = audio_output
        opts.update(options)
        self.mpv = mpv.MPV(**opts)
        self.values: dict = {}
        self._pending: dict = {}
        self._lock = threading.Lock()
        self._scheduled = False
        self._listeners: list[Callable] = []
        self.path: Optional[str] = None          # fichier chargé (None : rien)
        self.loading = False                     # fichier demandé, pas encore ouvert par mpv
        self._seek_on_load: Optional[float] = None   # saut demandé avant l'ouverture : fait dès qu'elle est finie
        self._started_id = None                  # numéro du fichier que mpv est en train d'ouvrir (son fil)
        self._stream_gen = 0
        self._closed = False
        self._pause_on_load: Optional[bool] = None   # pause voulue pour le fichier en cours d'ouverture
        for name in OBSERVED:
            self.mpv.observe_property(name, self._on_property)
        self.mpv.register_event_callback(self._on_event)

    # -- écouteurs ----------------------------------------------------------------------------
    def connect(self, cb: Callable):
        """cb(name, value) : name = propriété de mpv, ou « end-file » (raison, erreur), « file-loaded »."""
        self._listeners.append(cb)

    def _post(self, name, value):
        with self._lock:
            self._pending[name] = value
            if self._scheduled:
                return
            self._scheduled = True
        GLib.idle_add(self._flush)

    def _flush(self):
        with self._lock:
            pending, self._pending, self._scheduled = self._pending, {}, False
        if self._closed:
            return False
        self._drop_stale(pending)
        # ordre stable : fin de fichier après les propriétés qui l'accompagnent
        for name in sorted(pending, key=lambda n: n in ("end-file", "file-loaded")):
            value = pending[name]
            if name == "file-loaded" and self._pause_on_load is not None:
                # fin d'une vidéo (keep-open) : mpv se met en pause tout seul. Remis en lecture puis
                # « loadfile », il pouvait repasser sur la fin de l'ancien fichier AVANT d'ouvrir le
                # nouveau et se remettre en pause : l'épisode suivant attendait « Lecture » (vu chez Tof,
                # de temps en temps). La pause voulue est donc reposée une fois le fichier chargé.
                want, self._pause_on_load = self._pause_on_load, None
                if bool(self.mpv.pause) != want:
                    self.mpv.pause = want
                self.values["pause"] = want
            if name not in ("end-file", "file-loaded"):
                self.values[name] = value
            if name == "audio-out-params" and value:
                self._schedule_stream_checks()
            for cb in list(self._listeners):
                cb(name, value)
        return False

    def _drop_stale(self, pending: dict):
        """« Suivant » deux fois de suite, ou pile à la fin : la position, la durée et la fin de l'ANCIEN fichier
        arrivaient après le changement et passaient pour celles du nouveau — vidéo jamais ouverte notée vue, sa
        reprise perdue. Elles sont ignorées jusqu'à l'ouverture du bon fichier, puis lues à neuf."""
        started = pending.get("file-loaded")
        if (started is not None and started is not True and self.entry_id is not None and started < self.entry_id):
            del pending["file-loaded"]                # ouverture d'un fichier déjà remplacé
        if not self.loading:
            return
        for name in OF_FILE:
            pending.pop(name, None)
        if "file-loaded" in pending:
            self.loading = False
            target, self._seek_on_load = self._seek_on_load, None
            if target is not None:
                self.seek(target, "absolute")
            for name in OF_FILE:
                try:
                    pending[name] = getattr(self.mpv, name.replace("-", "_"))
                except Exception:  # noqa: BLE001 — pas encore connue : mpv l'annoncera
                    pass
            if target is not None:
                pending["time-pos"] = target             # mpv y arrive : pas l'ancienne position un instant

    # -- volume du flux côté système ------------------------------------------------------------
    def _schedule_stream_checks(self):
        """Volume du flux côté système (PipeWire / PulseAudio, « ao-volume ») remis à 100 % quand la
        sortie son s'ouvre : le volume de Nausicaa (logiciel, celui de la molette) est alors le seul qui
        compte. Sans ça, PipeWire gardait le volume du flux (75 % chez Tof, invisible dans l'appli) :
        120 % dans Nausicaa ≈ 75 % dans VLC, dont le curseur EST le volume du flux.

        mpv ne PRÉVIENT PAS des changements d'ao-volume (observer la propriété ne donnait rien : premier
        essai raté chez Tof) : on le lit nous-mêmes, à l'ouverture de la sortie (audio-out-params), puis
        après 1 s et 2,5 s — PipeWire (restauration du volume mémorisé) peut passer après nous."""
        # pas de source_remove (une source déjà passée ferait un avertissement) : une génération, les
        # contrôles d'une ouverture précédente ne font plus rien
        self._stream_gen += 1
        for ms in STREAM_CHECKS_MS:
            GLib.timeout_add(ms, self._check_stream_volume, ms, self._stream_gen)

    def _check_stream_volume(self, ms, gen):
        if self._closed or gen != self._stream_gen:
            return False
        # PROPRIÉTÉ ao-volume (attribut ao_volume) : mpv["ao-volume"] de python-mpv lit l'OPTION
        # « options/ao-volume », qui n'existe pas — premier essai muet chez Tof
        try:
            volume = self.mpv.ao_volume
        except Exception as e:  # noqa: BLE001 — sortie sans volume (null, ALSA brut…)
            _debug(f"ao-volume illisible ({ms} ms) : {e}")
            return False
        _debug(f"volume du flux : {volume} ({ms} ms)")
        if volume is not None and abs(float(volume) - 100.0) > 0.5:
            try:
                self.mpv.ao_volume = 100.0
                _debug("volume du flux remis à 100", "→", self.mpv.ao_volume)
            except Exception as e:  # noqa: BLE001
                _debug(f"ao-volume non modifiable : {e}")
        return False

    def _on_property(self, name, value):
        self._post(name, value)

    def _on_event(self, event):
        eid = event.event_id.value
        if eid == mpv.MpvEventID.END_FILE:
            data = event.data
            self._post("end-file", (data.reason, data.error, data.playlist_entry_id))
        elif eid == mpv.MpvEventID.START_FILE:
            self._started_id = getattr(event.data, "playlist_entry_id", None)
        elif eid == mpv.MpvEventID.FILE_LOADED:
            self._post("file-loaded", self._started_id or True)

    # -- état ---------------------------------------------------------------------------------
    def get(self, name, default=None):
        v = self.values.get(name)
        return default if v is None else v

    @property
    def paused(self) -> bool:
        return bool(self.values.get("pause", True))

    @property
    def playing(self) -> bool:
        return self.path is not None and not self.paused and not self.values.get("eof-reached")

    def position(self) -> float:
        return float(self.values.get("time-pos") or 0.0)

    def duration(self) -> float:
        return float(self.values.get("duration") or 0.0)

    def tracks(self, kind: str) -> list[dict]:
        """Pistes « audio », « video » ou « sub » (dictionnaires de track-list de mpv)."""
        return [t for t in (self.values.get("track-list") or []) if t.get("type") == kind]

    # -- commandes ----------------------------------------------------------------------------
    def load(self, path: str, play: bool = True, start: float = 0.0):
        self.path = path
        self.values["eof-reached"] = False
        self.values["time-pos"] = start
        self.values["duration"] = 0.0
        self._seek_on_load = None
        self.loading = True
        self.values["pause"] = not play
        self.mpv.pause = not play
        self._pause_on_load = not play
        args = dict(url=path, flags="replace")
        if start > 0:
            args["options"] = f"start={start:.3f}"     # chaîne « clé=valeur » : un dictionnaire est refusé
        args["url"] = _arg(path)
        # arguments nommés : même appel pour mpv 0.37 (Ubuntu 24.04) et 0.38+ (index ajouté avant options)
        result = self.mpv.command("loadfile", **args)
        # « fin de fichier » d'un fichier d'AVANT (illisible, puis « Suivant » tout de suite) : reconnu à son
        # numéro, il n'est plus pris pour une erreur du fichier qu'on vient d'ouvrir
        self.entry_id = result.get("playlist_entry_id") if isinstance(result, dict) else None

    def stop(self):
        self.path = None
        self.loading = False
        self.mpv.command("stop")

    def set_paused(self, value: bool):
        if self.path is None:
            return
        if not value and self.values.get("eof-reached"):
            self.seek(0, "absolute")              # relancer une vidéo finie : depuis le début
            self.values["eof-reached"] = False
        self._pause_on_load = None                 # choix de l'utilisateur : il l'emporte
        # valeur notée tout de suite : mpv ne la confirme qu'un peu plus tard (autre fil), et deux
        # bascules rapprochées (clic puis double-clic) doivent voir la première
        self.values["pause"] = bool(value)
        self.mpv.pause = bool(value)

    def toggle(self):
        # vidéo finie : toujours « relancer » (mpv annonce sa pause de fin un peu après eof-reached)
        self.set_paused(False if self.values.get("eof-reached") else not self.paused)

    def seek(self, seconds: float, reference: str = "relative", exact: bool = True):
        """exact=False : à l'image clé la plus proche (glisser la barre sur un flux : sinon chaque pixel relançait
        le réseau)."""
        if self.path is None:
            return
        if self.loading:
            # mpv refuse un saut tant que le fichier n'est pas ouvert : « Depuis le début » cliqué tout de suite
            # (NAS, YouTube) était perdu, la vidéo restait à la position de reprise
            base = self.position() if reference == "relative" else 0.0
            self._seek_on_load = self.values["time-pos"] = max(0.0, base + float(seconds))
            return
        try:
            self.mpv.command("seek", str(seconds), reference + ("+exact" if exact else "+keyframes"))
        except SystemError:
            pass                                   # pas encore chargé : sans importance

    def seek_to(self, seconds: float, exact: bool = True):
        self.seek(max(0.0, seconds), "absolute", exact)

    def frame_step(self, back: bool = False):
        if self.path is not None:
            self.mpv.command("frame-back-step" if back else "frame-step")

    def set_volume(self, volume: float, muted: bool):
        self.mpv.volume = max(0.0, min(150.0, float(volume)))
        self.mpv.mute = bool(muted)

    def set_property(self, name: str, value):
        try:
            # attribut = PROPRIÉTÉ de mpv ; self.mpv[name] passerait par « options/<name> » (python-mpv)
            setattr(self.mpv, name.replace("-", "_"), value)
        except (SystemError, TypeError, AttributeError, RuntimeError):
            pass                                   # propriété absente (ao-volume sans sortie son…)

    def set_option(self, name: str, value):
        """OPTION de mpv (« options/<name> »), changée en marche : ytdl, script-opts…"""
        try:
            self.mpv[name] = value
        except (SystemError, TypeError, AttributeError, RuntimeError, ValueError):
            pass

    def select_track(self, kind: str, track_id):
        """kind : « aid », « sid » ; track_id : numéro de piste ou « no »."""
        self.set_property(kind, track_id)

    def add_subtitle(self, path: str):
        self.mpv.command("sub-add", _arg(path), "select")

    def screenshot(self, path: str):
        self.mpv.command("screenshot-to-file", _arg(path), "subtitles")

    def shutdown(self):
        """À appeler APRÈS la libération du contexte de rendu (fenêtre détruite), sinon mpv avorte."""
        if self._closed:
            return
        self._closed = True
        self._listeners.clear()
        try:
            self.mpv.terminate()
        except Exception:  # noqa: BLE001 — déjà arrêté
            pass
