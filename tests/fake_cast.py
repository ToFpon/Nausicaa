"""Fausse TV Chromecast (tests, captures) : mêmes méthodes que pychromecast.Chromecast et son MediaController,
annonces d'état depuis un AUTRE fil (comme pychromecast). Elle va vraiment chercher la vidéo (et les sous-titres)
sur l'adresse reçue : le serveur de Nausicaa est essayé pour de bon."""

from __future__ import annotations

import threading
import urllib.request
from types import SimpleNamespace

from nausicaa.backend.cast import CastDevice


class FakeMedia:
    def __init__(self, tv):
        self.tv = tv
        self.listeners = []
        self.calls = []
        self.status = SimpleNamespace(player_state="IDLE", current_time=0.0, duration=0.0, idle_reason=None)

    def register_status_listener(self, listener):
        self.listeners.append(listener)

    def _announce(self, **kw):
        for k, v in kw.items():
            setattr(self.status, k, v)
        st = SimpleNamespace(**vars(self.status))
        for listener in list(self.listeners):
            threading.Thread(target=listener.new_media_status, args=(st,), daemon=True).start()

    def play_media(self, url, content_type, **kw):
        self.calls.append(("play_media", url, content_type, kw))
        req = urllib.request.Request(url, headers={"Range": "bytes=0-99"})
        with urllib.request.urlopen(req, timeout=5) as r:            # la TV lit le début du fichier
            self.tv.fetched.append((r.status, r.headers.get("Content-Range"), len(r.read())))
        if kw.get("subtitles"):
            with urllib.request.urlopen(kw["subtitles"], timeout=5) as r:
                self.tv.subtitles.append(r.read().decode())
        if self.tv.refuse:
            self._announce(player_state="IDLE", idle_reason="ERROR")
            return
        self._announce(player_state="PLAYING", current_time=float(kw.get("current_time") or 0.0),
                       duration=self.tv.duration, idle_reason=None)

    def pause(self):
        self.calls.append(("pause",))
        self._announce(player_state="PAUSED")

    def play(self):
        self.calls.append(("play",))
        self._announce(player_state="PLAYING")

    def seek(self, t):
        self.calls.append(("seek", t))
        self._announce(current_time=t)

    def stop(self):
        self.calls.append(("stop",))
        self._announce(player_state="IDLE", idle_reason="CANCELLED")

    def finish(self):
        self._announce(player_state="IDLE", idle_reason="FINISHED", current_time=self.status.duration)


class FakeTV:
    def __init__(self, name="TV du salon", duration=30.0):
        self.name = name
        self.model_name = "TCL 50C711"
        self.uri = "127.0.0.1:8009"
        self.duration = duration
        self.refuse = False
        self.fetched = []
        self.subtitles = []
        self.volume = None
        self.disconnected = False
        self.quit = False
        self.media_controller = FakeMedia(self)

    def wait(self, timeout=None):
        pass

    def set_volume(self, v):
        self.volume = v

    def quit_app(self):
        self.quit = True

    def disconnect(self):
        self.disconnected = True


def device(tv: FakeTV) -> CastDevice:
    return CastDevice(tv.name, tv.model_name, "127.0.0.1", tv)
