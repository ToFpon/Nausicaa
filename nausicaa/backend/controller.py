"""Le lecteur et sa file ensemble (boucle GLib, sans GTK : testable seul).

Événements envoyés aux écouteurs (cb(event, *args)) : item (élément courant changé), state (lecture /
pause), position, duration, queue (contenu ou ordre de la file), modes (aléatoire, répétition),
volume, cast (diffusion commencée / finie), tracks (pistes audio / sous-titres), chapters, loaded (fichier ouvert), video (taille de l'image, présence d'une image),
title, resumed (position de reprise), ended (fin de la file), error (élément, message), loading.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Callable, Optional

from gi.repository import GLib

from .. import features
from ..i18n import tr
from ..settings import settings
from . import media
from .media import Item
from .player import Player
from .playqueue import REPEAT_MODES, PlayQueue, load_saved, restore
from .positions import Positions

RESTART_AFTER = 3.0          # « Précédent » après 3 s : retour au début de la vidéo
SAVE_EVERY_MS = 10000



SUB_SCALES = (70, 85, 100, 120, 150, 200)          # taille des sous-titres (%), Préférences → Sous-titres
SUB_COLORS = ("#FFFFFF", "#FFFF00", "#80FFFF", "#80FF80", "#D0D0D0")   # blanc, jaune, cyan, vert, gris clair


def sub_scale(value) -> float:
    """Réglage « sub_scale » (%) → sub-scale de mpv ; valeur retouchée à la main : ramenée entre 50 et 300 %."""
    try:
        return max(50, min(300, int(value))) / 100
    except (TypeError, ValueError):
        return 1.0


def sub_color(value) -> str:
    """Réglage « sub_color » → sub-color de mpv (« #RRGGBB ») ; autre chose : blanc."""
    if isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        return value.upper()
    return "#FFFFFF"

class Controller:
    def __init__(self, player: Optional[Player] = None, queue_file: str = "",
                 positions: Optional[Positions] = None):
        self.player = player or Player(**self._mpv_options())
        self.player.connect(self._on_player)
        self.queue = PlayQueue()
        # valeur inconnue (settings.json modifié à la main, autre version) : KeyError à la construction
        # du panneau, ValueError au changement de mode
        self.queue.repeat = settings["repeat"] if settings["repeat"] in REPEAT_MODES else "consecutive"
        self.queue.shuffled = bool(settings["shuffle"])
        self.queue.connect(self._on_queue)
        self.positions = positions or Positions()
        self.queue_file = queue_file
        self.loading = 0
        self._errors = 0
        self._listeners: list[Callable] = []
        self._save_timer = 0
        self._ended_path: Optional[str] = None
        self._open_seq = 0                     # ouvertures demandées (numéros), appliquées dans l'ordre
        self._open_next = 1
        self._open_replace = 0                 # dernière ouverture qui remplace la file
        self._open_done: dict = {}
        self.cast = None                       # CastSession : la TV lit, mpv reste chargé et en pause
        self._cast_tick = 0
        self._cast_finished_path: Optional[str] = None
        self._cast_seq = 0                     # dernière vidéo envoyée à la TV
        self._cast_lock = threading.Lock()
        self._apply_volume()
        self._autosave = GLib.timeout_add(SAVE_EVERY_MS, self._periodic_save)
        settings.connect(self._on_setting)
        self._yt_client = ""                        # client YouTube de secours pour l'ouverture en cours
        self._yt_tried_item = None                  # vidéo YouTube relancée, et combien de fois
        self._yt_tried: dict = {}

    @staticmethod
    def _mpv_options() -> dict:
        opts = {"hwdec": "auto-safe" if features.enabled("hwdec") else "no"}
        if not os.path.exists("/proc/driver/nvidia"):
            # sans pilote NVIDIA : décodage matériel par VA-API seulement (Intel, AMD). Sinon mpv cherche
            # aussi CUDA à la création du contexte de rendu et écrit « Cannot load libcuda.so.1 »
            opts["gpu_hwdec_interop"] = "vaapi"
        if os.environ.get("NAUSICAA_AO"):              # tests : sortie son factice (« null »)
            opts["ao"] = os.environ["NAUSICAA_AO"]
        if settings["audio_language"]:
            opts["alang"] = settings["audio_language"]
        if settings["subtitle_language"]:
            opts["slang"] = settings["subtitle_language"]
        from . import ytdl
        opts.update(ytdl.mpv_options())                 # YouTube et sites de vidéos : yt-dlp (Phémios d'abord)
        opts["sub_scale"] = sub_scale(settings["sub_scale"])
        opts["sub_color"] = sub_color(settings["sub_color"])
        return opts

    # -- écouteurs --------------------------------------------------------------------------
    def connect(self, cb: Callable):
        self._listeners.append(cb)

    def disconnect(self, cb):
        if cb in self._listeners:
            self._listeners.remove(cb)

    def _emit(self, event: str, *args):
        for cb in list(self._listeners):
            cb(event, *args)

    @property
    def item(self) -> Optional[Item]:
        return self.queue.current

    @property
    def playing(self) -> bool:
        if self.cast is not None:
            return self.cast.playing
        return self.player.playing

    @property
    def paused(self) -> bool:
        return not self.playing if self.cast is not None else self.player.paused

    def position(self) -> float:
        if self.cast is not None:
            return self.cast.position()
        return self.player.position()

    def duration(self) -> float:
        # mpv a le fichier ouvert (en pause) même pendant la diffusion : sa durée est la bonne
        d = self.player.duration()
        if not d and self.cast is not None:
            d = self.cast.status.duration
        return d or 0.0

    # -- ouverture --------------------------------------------------------------------------
    def open_paths(self, paths: list[str], replace: bool = True, play: bool = True,
                   on_done: Optional[Callable] = None, start: Optional[str] = None, enqueue: bool = False):
        """Ouvre fichiers, dossiers, listes de lecture, adresses (lus dans un fil).

        replace : la file est remplacée (ouvrir) ; sinon ajout à la fin (« Ajouter à la file »).
        Une seule vidéo ouverte, « Épisodes suivants » actif : les vidéos de son dossier viennent
        avec elle, la lecture commence par elle. start (bibliothèque) : la file est exactement `paths`
        et la lecture commence par `start` (un film seul, ou une série à partir d'un épisode).
        enqueue (`nausicaa --enqueue`, « Ajouter à la file de Nausicaa » d'Odysseus, demande de Tof) : au bout de la
        file sans couper la vidéo en cours ; rien ne joue (en pause, arrêté, accueil) → lecture du premier ajouté."""
        siblings = (start is None and replace and len(paths) == 1 and os.path.isfile(paths[0]) and media.is_media(paths[0])
                    and features.enabled("next_episodes"))
        self.loading += 1
        self._emit("loading")
        # chaque ouverture a son numéro : un gros dossier (ou un NAS) lu avant une vidéo ouverte juste
        # après finissait PLUS TARD et remplaçait la file ; les ajouts à la file gardent leur ordre
        self._open_seq += 1
        seq = self._open_seq
        if replace:
            self._open_replace = seq

        def work():
            titles: dict = {}
            try:
                if siblings:
                    found, first = media.siblings(paths[0]), os.path.abspath(paths[0])
                else:
                    found = media.expand(paths, titles)
                    first = found[0] if found else None
                    if start is not None and os.path.abspath(start) in found:
                        first = os.path.abspath(start)
            except Exception:  # noqa: BLE001 — liste illisible, nom impossible : rien d'ouvert, mais on le dit
                import traceback
                traceback.print_exc()
                found, first, titles = [], None, {}
            GLib.idle_add(lambda: (arrived(found, first, titles), False)[1])

        def arrived(found, first, titles):
            if seq < self._open_next:                # dépassée (une ouverture plus récente est passée)
                done(found, first, titles, seq=seq)
                return
            self._open_done[seq] = (found, first, titles, done)
            if seq == self._open_replace:
                # la dernière ouverture n'attend pas les plus anciennes (un NAS lent) : elles seront
                # ignorées en arrivant
                for n in [n for n in self._open_done if n < seq]:
                    args = self._open_done.pop(n)
                    args[3](*args[:3], seq=n)
                self._open_next = seq
            # dans l'ordre des demandes : on applique tant que la suivante attendue est arrivée
            while self._open_next in self._open_done:
                n = self._open_next
                args = self._open_done.pop(n)
                self._open_next += 1
                args[3](*args[:3], seq=n)

        def done(found, first, titles, seq):
            self.loading -= 1
            if seq < self._open_replace:
                self._emit("loading")                # dépassée par une ouverture plus récente
                if on_done:
                    on_done(len(found))
                return
            items = [Item(p, titles.get(p, "")) for p in found]
            if replace and not items:
                # rien de lisible (dossier vide, sans vidéo) : la file en cours reste telle quelle, la
                # fenêtre dit « Aucune vidéo trouvée » (avant : file vidée d'abord, film arrêté)
                self._emit("loading")
                if on_done:
                    on_done(0)
                return
            if replace:
                self.stop()
                self.queue.clear()
                self._errors = 0                   # compte des illisibles : celui de la nouvelle file
            new = self.queue.add(items)
            start = next((i for i in new if i.path == first), new[0] if new else None)
            known = 0
            if enqueue and start is None:
                # déjà dans la file : lue quand même si rien ne joue (avant : « Aucune vidéo trouvée », rien)
                start = next((i for i in self.queue.items if i.path == first), None)
                known = 1 if start is not None else 0
            go = (not self.playing) if enqueue else play     # enqueue : pendant une lecture, rien n'est coupé
            if known and go and start is self.item and self.player.path is not None:
                self.set_paused(False)               # c'est elle, en pause : reprise où elle en est
            elif start is not None and (go or self.queue.current is None):
                self.play_item(start, play=go)
            self._emit("loading")
            self.save_soon()
            if on_done:
                on_done(len(new) or known)
        threading.Thread(target=work, daemon=True).start()

    def restore_saved(self, play: bool = True) -> bool:
        """Remet la dernière file, sur l'élément où on l'avait laissée (la reprise fait le reste)."""
        data = load_saved(self.queue_file) if self.queue_file else load_saved()
        if data is None:
            return False
        items = [Item(p, data.get("titles", {}).get(p, "")) for p in data["songs"]]
        restore(self.queue, data, items)
        settings["shuffle"] = self.queue.shuffled
        settings["repeat"] = self.queue.repeat
        if self.queue.current is not None:
            self.play_item(self.queue.current, play=play)
        return True

    @staticmethod
    def saved_queue(queue_file: str = "") -> Optional[dict]:
        return load_saved(queue_file) if queue_file else load_saved()

    # -- commandes --------------------------------------------------------------------------
    def play_item(self, item: Item, play: bool = True, from_start: bool = False):
        if item not in self.queue.items:
            return
        self._remember_position()
        if self._yt_client and item is not self._yt_tried_item:
            self.apply_ytdl()                       # client de secours d'une autre vidéo : retiré
        self.queue.set_current(self.queue.items.index(item))
        start = 0.0
        if features.enabled("resume") and not from_start:
            start = self.positions.get(item.path)
        self._ended_path = None
        if self.cast is not None:
            self.player.load(item.path, play=False, start=start)
            self._cast_load(item, start, play)
        else:
            self.player.load(item.path, play=play, start=start)
        if start:
            self._emit("resumed", start)

    def play_index(self, index: int):
        if 0 <= index < len(self.queue):
            self.play_item(self.queue.items[index])

    def toggle(self):
        if self.player.path is None:
            if self.queue.current is not None:
                self.play_item(self.queue.current)
            elif len(self.queue):
                self.play_index(0)
            return
        if self.cast is not None:
            self.set_paused(self.playing)
            return
        self.player.toggle()

    def set_paused(self, value: bool):
        if self.player.path is None:
            if not value:
                self.toggle()
            return
        if self.cast is not None:
            self.cast.pause() if value else self.cast.play()
            self.cast.status.state = "PAUSED" if value else "PLAYING"     # annoncé par la TV ensuite
            self.cast.status.at = time.monotonic()
            self._emit("state")
        else:
            self.player.set_paused(value)
        if value:
            self._remember_position(save=True)

    def next(self):
        i = self.queue.next_index()
        if self.queue.repeat == "one" and len(self.queue) > 1:       # « Suivant » change de vidéo
            i = (self.queue.pos + 1) % len(self.queue)
        if i is not None:
            self.play_item(self.queue.items[i], play=not self.paused or self.player.path is None)

    def previous(self):
        if self.position() > RESTART_AFTER:
            self.seek_to(0)
            return
        i = self.queue.previous_index()
        if i is not None:
            self.play_item(self.queue.items[i], play=not self.paused or self.player.path is None)

    def restart(self):
        """« Depuis le début » (après une reprise)."""
        if self.item is not None:
            self.positions.forget(self.item.path)
            self.seek_to(0)

    # « seeked » : un saut dans la vidéo, d'où qu'il vienne (clavier, barre, MPRIS) — MPRIS l'annonce
    # (Seeked), sans quoi la barre de progression des clients (KDE, playerctl) dérivait
    def seek(self, seconds: float):
        target = max(0.0, self.position() + seconds)
        duration = self.duration()
        if duration:
            target = min(target, duration)
        if self.cast is not None:
            self.cast.seek(target)
            self._emit("position", target)
        else:
            self.player.seek(seconds)
        self._emit("seeked", target)

    def seek_to(self, seconds: float, exact: bool = True):
        if self.cast is not None:
            self.cast.seek(max(0.0, seconds))
            self._emit("position", max(0.0, seconds))
        else:
            self.player.seek_to(seconds, exact)
        self._emit("seeked", max(0.0, seconds))

    def remove(self, items: list[Item]):
        was_current = self.queue.current
        loaded = self.player.path is not None        # rien d'ouvert (accueil) : retirer ne lance rien
        self.queue.remove(items)
        if was_current is not None and was_current in items:
            self._remember_position(save=True, item=was_current)
            if self.queue.current is not None:
                if loaded:
                    self.play_item(self.queue.current, play=not self.paused)
            else:
                self.stop()
        self.save_soon()

    def clear(self):
        self.stop()
        self.queue.clear()
        self._errors = 0
        self.save_soon()

    def stop(self):
        self._remember_position(save=True)
        if self.cast is not None:
            self.stop_cast(resume=False)
        if self.player.path is not None:
            self.player.stop()
        self._emit("state")

    def move(self, item: Item, index: int):
        self.queue.move(item, index)

    def set_shuffled(self, value: bool):
        self.queue.set_shuffled(value)
        settings["shuffle"] = value

    def cycle_repeat(self) -> str:
        mode = self.queue.cycle_repeat()
        settings["repeat"] = mode
        return mode

    def set_volume(self, volume: float):
        settings["volume"] = int(round(max(0.0, min(float(settings["volume_max"]), volume))))
        if settings["muted"] and volume > 0:
            settings["muted"] = False

    def change_volume(self, delta: float):
        self.set_volume(settings["volume"] + delta)

    def set_muted(self, muted: bool):
        settings["muted"] = muted

    # -- diffusion (Chromecast, TV) ---------------------------------------------------------
    def start_cast(self, session):
        """`session` : CastSession déjà reliée (faite dans un fil). La vidéo continue sur la TV là où elle en
        était ; mpv garde le fichier ouvert, en pause (pistes, titre, durée, générique restent connus)."""
        if self.cast is not None:
            self.stop_cast(resume=False)
        pos = self.player.position()
        if self.player.path is not None:
            self.player.set_paused(True)
        self.cast = session
        session.on_status = lambda st: GLib.idle_add(self._on_cast_status, session, st)
        item = self.item
        if item is not None and self.player.path is not None:
            self._cast_load(item, pos, play=True)
        if not self._cast_tick:
            self._cast_tick = GLib.timeout_add(1000, self._cast_ticking)
        self._emit("cast")
        self._emit("state")

    def stop_cast(self, resume: bool = True):
        """Fin de la diffusion : la lecture revient sur le PC, à la position de la TV."""
        session = self.cast
        if session is None:
            return
        pos, was_playing = session.position(), session.playing
        self.cast = None
        if self._cast_tick:
            GLib.source_remove(self._cast_tick)
            self._cast_tick = 0
        threading.Thread(target=session.stop, daemon=True).start()     # réseau : jamais dans la boucle
        if self.player.path is not None:
            self.player.seek_to(pos)
            if resume and was_playing:
                self.player.set_paused(False)
        self._emit("cast")
        self._emit("state")
        self._emit("position", pos)

    @property
    def cast_name(self) -> str:
        return self.cast.device.name if self.cast is not None else ""

    def _cast_load(self, item: Item, start: float, play: bool = True):
        from . import cast as cast_mod
        session = self.cast
        sub = None if item.stream else cast_mod.subtitle_beside(item.path)
        self._cast_finished_path = None
        session.expect(start)                 # position de la vidéo d'avant : plus prise pour celle-ci
        self._cast_seq += 1
        seq = self._cast_seq

        def work():
            # une vidéo à la fois, seulement la dernière demandée : « Suivant » deux fois de suite envoyait les
            # deux dans un ordre au hasard (la TV pouvait garder la première)
            with self._cast_lock:
                if seq != self._cast_seq or session is not self.cast:
                    return
                try:
                    session.load(item.path, item.display_title, start, sub)
                    if not play:
                        session.pause()
                except Exception as e:       # noqa: BLE001 — TV injoignable, refus
                    GLib.idle_add(self._cast_failed, session, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _cast_failed(self, session, message: str):
        if session is self.cast:
            self.stop_cast(resume=False)
            self._emit("error", self.item, tr("La diffusion a échoué : {0}").format(message))
        return False

    def _cast_ticking(self):
        if self.cast is not None and self.cast.playing:
            self._emit("position", self.position())
        return True

    def _on_cast_status(self, session, st):
        if session is not self.cast:
            return False
        if st.duration and self.item is not None and not self.item.duration:
            self.item.duration = st.duration
        self._emit("state")
        self._emit("position", self.position())
        item = self.item
        if st.state == "IDLE" and item is not None and self._cast_finished_path != item.path:
            if st.idle_reason == "FINISHED":
                self._cast_finished_path = item.path
                self._ended_path = item.path
                self.positions.finished(item.path, self.duration())
                self.positions.save()
                i = self.queue.next_index()
                if self.queue.repeat == "one":
                    i = self.queue.pos
                if i is None:
                    self._emit("ended")
                else:
                    self.play_item(self.queue.items[i])
            elif st.idle_reason == "ERROR":
                self._cast_finished_path = item.path
                self._emit("error", item, tr("La TV ne peut pas lire ce fichier."))
        return False

    # -- réactions --------------------------------------------------------------------------
    def _apply_volume(self):
        vol = min(settings["volume"], settings["volume_max"])
        self.player.set_volume(vol, settings["muted"])
        session = self.cast
        if session is not None:                     # le curseur règle alors le volume de la TV
            frac = 0.0 if settings["muted"] else min(vol, 100) / 100
            threading.Thread(target=session.set_volume, args=(frac,), daemon=True).start()

    def apply_ytdl(self, client: str = ""):
        """yt-dlp installé / mis à jour pendant que Nausicaa tourne : branché sur mpv sans redémarrer. client :
        client YouTube imposé pour la PROCHAINE ouverture (relance après un échec)."""
        from . import ytdl
        self._yt_client = client
        opts = ytdl.mpv_options(client)
        for name in ("script_opts", "ytdl_format", "ytdl_raw_options"):
            if name in opts:
                self.player.set_option(name.replace("_", "-"), opts[name])
        self.player.set_option("ytdl", opts["ytdl"])

    def _on_setting(self, key, value):
        if key == "volume_max" and settings["volume"] > value:
            settings["volume"] = value                # plus d'amplification : retour à 100 %
            return
        if key in ("volume", "muted", "volume_max"):
            self._apply_volume()
            self._emit("volume")
        elif key == "features":
            self.player.set_property("hwdec", "auto-safe" if features.enabled("hwdec") else "no")
            self._emit("title")                       # « Titre enregistré dans le fichier » coupé / remis
        elif key == "audio_language":
            self.player.set_property("alang", value)
        elif key == "subtitle_language":
            self.player.set_property("slang", value)
        elif key == "sub_scale":
            self.player.set_property("sub-scale", sub_scale(value))
        elif key == "sub_color":
            self.player.set_property("sub-color", sub_color(value))

    def _on_queue(self, what: str):
        if what == "items":
            self._emit("queue")
            self.save_soon()
        elif what == "current":
            self._emit("item")
            self.save_soon()
        elif what == "modes":
            self._emit("modes")

    def _on_player(self, name: str, value):
        if name == "pause":
            self._emit("state")
        elif name == "time-pos":
            if self.cast is None:                    # pendant la diffusion, la position est celle de la TV
                self._emit("position", float(value or 0.0))
        elif name == "duration":
            if value and self.item is not None:
                self.item.duration = float(value)
            self._emit("duration", float(value or 0.0))
        elif name == "eof-reached":
            if value and self.player.path is not None:
                self._on_eof()
            elif not value:
                # repartie (« Répéter la vidéo », retour en arrière depuis la fin) : la fin suivante
                # compte de nouveau — avant, la vidéo ne bouclait qu'une fois
                self._ended_path = None
            self._emit("state")
        elif name == "track-list":
            self._emit("tracks")
        elif name in ("paused-for-cache", "cache-buffering-state"):
            self._emit("buffering")                 # flux en attente du réseau : la fenêtre le montre
        elif name == "chapter-list":
            self._emit("chapters")                  # générique de fin d'après les chapitres (credits.py)
        elif name in ("vid", "dwidth", "dheight"):
            self._emit("video")
        elif name == "media-title":
            # flux / page web (YouTube…) : le titre annoncé (yt-dlp) devient celui de l'élément — retenu dans
            # la file, montré par « Reprendre » (avant : « Reprendre « https://www.youtube.com/wat… » »)
            # (mpv annonce d'abord la fin de l'adresse, « watch », puis le vrai titre : on suit, sauf un titre
            # donné par une liste de lecture)
            item = self.item
            if (item is not None and item.stream and (not item.title or getattr(item, "auto_title", False))
                    and isinstance(value, str) and value.strip() and "://" not in value
                    and value != item.path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
                    and self.player.path == item.path):
                item.title = value.strip()
                item.auto_title = True
                self.save_soon()
            self._emit("title")
        elif name == "metadata":
            # titre enregistré dans le fichier : gardé sur l'élément (la file le montre ensuite aussi)
            item = self.item
            if item is not None and not item.stream and self.player.path == item.path:
                title = media.tag_title(value, item.path)
                if title != item.tag_title:
                    item.tag_title = title
                    self._emit("title")
        elif name in ("volume", "mute"):
            pass                                     # c'est nous qui les réglons
        elif name == "speed":
            self._emit("speed")
        elif name == "file-loaded":
            self._errors = 0
            if getattr(self, "_yt_client", ""):
                self.apply_ytdl()                   # client de secours : seulement pour la vidéo relancée
            self._emit("video")
            self._emit("loaded")                    # le NOUVEAU fichier est ouvert (position, durée à lui)
        elif name == "end-file":
            reason, error, entry = value
            if entry is not None and self.player.entry_id is not None and entry != self.player.entry_id:
                return                               # fin d'un fichier d'avant : pas celui qui joue
            if reason == 4 and self.player.path is not None:      # MPV_END_FILE_REASON_ERROR
                self._on_error(error)

    def _on_eof(self):
        """Fin d'une vidéo : vue (position oubliée), puis la suivante selon la répétition."""
        path = self.player.path
        if self._ended_path == path:
            return
        self._ended_path = path
        if self.item is not None:
            self.positions.finished(self.item.path, self.player.duration() or 0.0)
            self.positions.save()
        if self.queue.repeat == "one":
            self.player.set_paused(False)
            return
        i = self.queue.next_index()
        if i is None:
            self._emit("ended")
            return
        self.play_item(self.queue.items[i])

    def mark_finished(self):
        """Générique de fin passé (« Épisode suivant ») : l'épisode est vu. Avant, un générique long le laissait
        « commencé » dans « Reprendre »."""
        if self.item is not None and self.player.path == self.item.path and not self.player.loading:
            self._ended_path = self.item.path
            self.positions.finished(self.item.path, self.duration())
            self.positions.save()

    def _yt_retry(self, item) -> bool:
        """Vidéo YouTube refusée (403 sur les adresses du client par défaut) : relancée une fois par client de
        secours (ytdl.FALLBACK_CLIENTS), sans rien dire. True = relancée."""
        from . import ytdl
        if item is None or not item.stream or not ytdl.is_youtube(item.path) or ytdl.program() is None:
            return False
        tried = self._yt_tried.get(id(item), 0) if self._yt_tried_item is item else 0
        if tried >= len(ytdl.FALLBACK_CLIENTS):
            self.apply_ytdl()
            return False
        self._yt_tried_item = item
        self._yt_tried = {id(item): tried + 1}
        self.apply_ytdl(ytdl.FALLBACK_CLIENTS[tried])
        self.play_item(item)
        return True

    def _on_error(self, code: int):
        item = self.item
        if self._yt_retry(item):
            return
        message = tr("Ce fichier ne peut pas être lu.")
        if item is not None and not item.stream and not os.path.exists(item.path):
            message = tr("Le fichier n'existe plus.")
        elif item is not None and item.stream:
            from . import ytdl
            message = tr("Cette adresse ne peut pas être lue.")
            if ytdl.is_web_page(item.path):
                where = ytdl.source()
                if where == "none":
                    message = tr("Pour lire YouTube et les sites de vidéos, Nausicaa a besoin de yt-dlp.")
                elif where == "system":
                    message = tr("Cette page ne peut pas être lue : le yt-dlp du système est sans doute trop ancien.")
        self.player.path = None
        self._emit("error", item, message)
        self._errors += 1
        if self._errors >= len(self.queue):          # tout est illisible : on s'arrête
            self._emit("state")
            return
        i = self.queue.next_index()
        if i is not None and self.queue.items[i] is not item:
            self.play_item(self.queue.items[i])
        else:
            self._emit("state")

    # -- enregistrement ---------------------------------------------------------------------
    def _remember_position(self, save: bool = False, item: Optional[Item] = None):
        item = item or self.item
        if item is None or self.player.path != item.path or self._ended_path == item.path:
            return
        if self.player.loading:
            return                                   # pas encore ouverte : ni position ni durée à elle
        if not features.enabled("resume"):
            return
        changed = self.positions.remember(item.path, self.position(), self.duration())
        if save and changed:
            self.positions.save()

    def save(self):
        if self._save_timer:
            GLib.source_remove(self._save_timer)
            self._save_timer = 0
        args = (self.position(),) + ((self.queue_file,) if self.queue_file else ())
        self.queue.save(*args)

    def save_soon(self):
        if not self._save_timer:
            self._save_timer = GLib.timeout_add(700, self._save_timeout)

    def _save_timeout(self):
        self._save_timer = 0
        self.save()
        return False

    def _periodic_save(self):
        if self.playing:
            self._remember_position(save=True)
            self.save()
        return True

    def shutdown(self, terminate: bool = True):
        """terminate=False : la fenêtre libère d'abord son contexte de rendu, puis player.shutdown()."""
        try:
            self._remember_position(save=True)
            self.save()
        finally:
            if self.cast is not None:               # la TV s'arrête avec Nausicaa
                session, self.cast = self.cast, None
                try:
                    session.stop()
                except Exception:                    # noqa: BLE001
                    pass
            # quoi qu'il arrive à l'enregistrement, mpv est arrêté (sinon il survivait à la fermeture)
            if self._autosave:
                GLib.source_remove(self._autosave)
                self._autosave = 0
            settings.disconnect(self._on_setting)
            if terminate:
                self.player.shutdown()
