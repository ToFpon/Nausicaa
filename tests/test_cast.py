"""Caster vers une TV : serveur des fichiers (Range, jeton), sous-titres en WebVTT, formats à risque, contrôleur
qui délègue à la TV (fausse TV de fake_cast.py, vrai mpv local en pause)."""

import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import test_backend as tb  # noqa: E402  (dossiers XDG jetables, médias de test, run_until)
from fake_cast import FakeTV, device  # noqa: E402
from nausicaa.backend import cast  # noqa: E402
from nausicaa.backend.controller import Controller  # noqa: E402
from nausicaa.backend.player import Player  # noqa: E402

# vidéos À NOUS : tearDownModule de test_backend efface les siennes (suite complète)
TMP = tempfile.mkdtemp(prefix="nausicaa-cast-")
LIB = tb.testmedia.library(os.path.join(TMP, "lib"))


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.server = cast.MediaServer(bind="127.0.0.1")
        self.addCleanup(self.server.close)
        self.path = os.path.join(TMP, "octets.bin")
        with open(self.path, "wb") as f:
            f.write(bytes(range(256)) * 4)

    def url(self, rel):
        return f"http://127.0.0.1:{self.server.port}/{rel}"

    def test_range(self):
        rel = self.server.add_file(self.path, "video/mp4")
        with urllib.request.urlopen(self.url(rel)) as r:
            self.assertEqual((r.status, len(r.read()), r.headers["Accept-Ranges"]), (200, 1024, "bytes"))
        req = urllib.request.Request(self.url(rel), headers={"Range": "bytes=256-259"})
        with urllib.request.urlopen(req) as r:
            self.assertEqual((r.status, r.read(), r.headers["Content-Range"]), (206, bytes([0, 1, 2, 3]), "bytes 256-259/1024"))
        req = urllib.request.Request(self.url(rel), headers={"Range": "bytes=-2"})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.read(), bytes([254, 255]))
        req = urllib.request.Request(self.url(rel), headers={"Range": "bytes=5000-"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 416)

    def test_only_registered_files(self):
        rel = self.server.add_file(self.path)
        for bad in ("", "x/octets.bin", "../etc/passwd", rel.split("/")[0] + "x/a"):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(self.url(bad))
        self.server.clear()
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.url(rel))


class FormatTest(unittest.TestCase):
    def test_srt_to_vtt(self):
        srt = "﻿1\r\n00:00:01,500 --> 00:00:03,000\r\nBonjour\r\n"
        self.assertEqual(cast.srt_to_vtt(srt), "WEBVTT\n\n1\n00:00:01.500 --> 00:00:03.000\nBonjour\n")
        self.assertEqual(cast.srt_to_vtt("WEBVTT\n\nx"), "WEBVTT\n\nx")

    def test_risks(self):
        tracks = [{"type": "video", "codec": "h264"}, {"type": "audio", "codec": "dts", "selected": True},
                  {"type": "audio", "codec": "aac"}, {"type": "sub", "codec": "subrip"}]
        self.assertEqual(cast.risks(tracks), [("audio", "dts")])
        tracks[1]["selected"], tracks[2]["selected"] = False, True
        self.assertEqual(cast.risks(tracks), [])
        self.assertEqual(cast.risks([{"type": "video", "codec": "mjpeg", "albumart": True},
                                     {"type": "audio", "codec": "mp3"}]), [])        # pochette d'un MP3
        self.assertEqual(cast.risks([{"type": "video", "codec": "mpeg4"}]), [("video", "mpeg4")])

    def test_subtitle_beside(self):
        folder = os.path.join(TMP, "st")
        os.makedirs(folder, exist_ok=True)
        for n in ("Film.mkv", "Film.fr.srt", "Autre.srt"):
            open(os.path.join(folder, n), "w").close()
        self.assertEqual(cast.subtitle_beside(os.path.join(folder, "Film.mkv")), os.path.join(folder, "Film.fr.srt"))
        self.assertIsNone(cast.subtitle_beside(os.path.join(folder, "Rien.mkv")))

    def test_mime(self):
        self.assertEqual(cast.mime_of("a.MKV"), "video/x-matroska")
        self.assertEqual(cast.mime_of("a.mp4"), "video/mp4")


class DiscoverTest(unittest.TestCase):
    """Vu chez Tof : un Chromecast tiré de la découverte cherchait son adresse par zeroconf APRÈS l'arrêt de la
    recherche (AssertionError zc.loop). On garde l'adresse, on relie par elle."""

    def test_address_kept_and_connect_by_host(self):
        from unittest import mock

        import pychromecast
        from pychromecast import discovery
        info = discovery.CastInfo(set(), "uuid-1", "50C711", "TCL", "192.168.1.20", 8009)
        sans = discovery.CastInfo(set(), "uuid-2", "x", "Pas résolue", None, None)
        browser = mock.Mock()
        with mock.patch.object(discovery, "discover_chromecasts", return_value=([sans, info], browser)):
            found = cast.discover(0.1)
        browser.stop_discovery.assert_called_once()
        self.assertEqual([(d.name, d.host) for d in found], [("TCL", "192.168.1.20")])
        made = mock.Mock()
        with mock.patch.object(pychromecast, "get_chromecast_from_host", return_value=made) as get:
            self.assertIs(cast.connect(found[0]), made)
        self.assertEqual(get.call_args[0][0], ("192.168.1.20", 8009, "uuid-1", "50C711", "TCL"))


class GoogleTvNamespaceTest(unittest.TestCase):
    """Vu chez Tof (TCL 50C711) : le lecteur de la Google TV ne s'annonce pas avec le canal « media » →
    UnsupportedNamespace de pychromecast 9.4. On attend, puis on l'ajoute et on le GARDE aux états suivants."""

    def make(self, announces_media):
        from types import SimpleNamespace

        class SC:
            def __init__(self):
                self.app_namespaces = ["urn:x-cast:com.google.cast.debugoverlay"]
                self.destination_id = "t1"
                self._open_channels = []
                self.connected_handlers = 0
                self._handlers = {cast.MEDIA_NS: SimpleNamespace(channel_connected=self._count)}
                self.receiver_controller = SimpleNamespace(app_id=None, launch_app=self._launch,
                                                           update_status=self._status)

            def _count(self):
                self.connected_handlers += 1

            def _launch(self, app):
                self.receiver_controller.app_id = app

            def _status(self):
                if announces_media:
                    self.app_namespaces = self.app_namespaces + [cast.MEDIA_NS]

            def _ensure_channel_connected(self, dest):
                if dest not in self._open_channels:
                    self._open_channels.append(dest)

            def new_cast_status(self, status):
                self.app_namespaces = list(status.namespaces)
                self.destination_id = status.transport_id

        sc = SC()
        session = cast.CastSession.__new__(cast.CastSession)
        session.device = cast.CastDevice("TCL", "", "127.0.0.1", SimpleNamespace(socket_client=sc))
        return session, sc

    def test_announced_later(self):
        session, sc = self.make(announces_media=True)
        session.ready_media_app(timeout=5, force_after=3)
        self.assertIn(cast.MEDIA_NS, sc.app_namespaces)
        self.assertFalse(getattr(sc, "_nausicaa_ns", False))           # rien forcé

    def test_never_announced_forced_and_kept(self):
        from types import SimpleNamespace
        session, sc = self.make(announces_media=False)
        session.ready_media_app(timeout=5, force_after=0.3)
        self.assertIn(cast.MEDIA_NS, sc.app_namespaces)
        self.assertEqual((sc._open_channels, sc.connected_handlers), (["t1"], 1))
        sc.new_cast_status(SimpleNamespace(namespaces=["urn:x-cast:com.google.cast.cac"], transport_id="t1"))
        self.assertIn(cast.MEDIA_NS, sc.app_namespaces)                 # gardé à l'état suivant
        self.assertEqual(sc.connected_handlers, 1)


class ControllerCastTest(unittest.TestCase):
    def setUp(self):
        self.c = Controller(Player(video=False, audio_output="null"), os.path.join(TMP, f"q-cast-{id(self)}.json"),
                            tb.positions.Positions(os.path.join(TMP, f"pos-cast-{id(self)}.json")))
        self.addCleanup(lambda: self.c.shutdown())
        self.events = []
        self.c.connect(lambda e, *a: self.events.append(e))
        self.c.open_paths([LIB["e1"], LIB["e2"]])
        self.assertTrue(tb.run_until(lambda: self.c.player.duration() > 0))
        self.tv = FakeTV(duration=self.c.player.duration())
        self.session = cast.CastSession(device(self.tv), lambda st: None,
                                        cast.MediaServer(bind="127.0.0.1"))
        self.addCleanup(self.session.server.close)

    def test_cast_and_back(self):
        self.c.seek_to(1.0)
        tb.run_until(lambda: abs(self.c.player.position() - 1.0) < 0.3)
        sub = os.path.splitext(LIB["e1"])[0] + ".srt"
        with open(sub, "w") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nSalut\n")
        self.addCleanup(os.remove, sub)
        self.c.start_cast(self.session)
        mc = self.tv.media_controller
        self.assertTrue(tb.run_until(lambda: self.c.playing and self.tv.subtitles))
        name, url, mime, kw = mc.calls[0]
        self.assertEqual(mime, "video/mp4")
        self.assertAlmostEqual(kw["current_time"], 1.0, delta=0.3)          # reprise là où on en était
        self.assertEqual(self.tv.fetched[0][0], 206)                          # la TV a lu le fichier
        self.assertTrue(self.tv.subtitles[0].startswith("WEBVTT"))
        self.assertTrue(self.c.player.paused)                                 # le PC ne joue pas en même temps
        self.assertIn("cast", self.events)
        # commandes envoyées à la TV
        self.c.set_paused(True)
        self.assertTrue(tb.run_until(lambda: ("pause",) in mc.calls and not self.c.playing))
        self.c.seek_to(2.0)
        self.assertIn(("seek", 2.0), mc.calls)
        self.c.set_volume(40)
        self.assertTrue(tb.run_until(lambda: self.tv.volume == 0.4))
        # retour sur le PC, à la position de la TV
        self.c.set_paused(False)
        tb.run_until(lambda: self.c.playing)
        self.c.stop_cast()
        self.assertIsNone(self.c.cast)
        self.assertTrue(tb.run_until(lambda: ("stop",) in mc.calls and self.tv.disconnected))
        self.assertTrue(self.tv.quit)                                     # lecteur de la TV fermé
        self.assertTrue(tb.run_until(lambda: self.c.player.playing and self.c.player.position() >= 1.9))

    def test_finished_plays_next_on_tv(self):
        self.c.start_cast(self.session)
        mc = self.tv.media_controller
        self.assertTrue(tb.run_until(lambda: self.c.playing))
        mc.finish()
        self.assertTrue(tb.run_until(lambda: len([c for c in mc.calls if c[0] == "play_media"]) == 2))
        self.assertEqual(self.c.item.path, LIB["e2"])
        self.assertIn("%C3%89pisode%202.mp4", mc.calls[1][1])
        self.assertTrue(self.c.player.paused)

    def test_quick_next_sends_last_only(self):
        """« Suivant » deux fois pendant que la TV ouvre son lecteur : seule la dernière vidéo part, et une annonce
        de la TV sur la vidéo d'avant ne donne pas sa position à la nouvelle."""
        import threading
        from types import SimpleNamespace
        self.c.start_cast(self.session)
        mc = self.tv.media_controller
        self.assertTrue(tb.run_until(lambda: any(x[0] == "play_media" for x in mc.calls) and self.c.playing))
        tb.run_until(lambda: False, 0.3)
        mc.calls.clear()
        gate = threading.Event()
        self.session.ready_media_app = lambda *a, **k: gate.wait(5)
        self.c.next()
        self.session.new_media_status(SimpleNamespace(player_state="IDLE", idle_reason="FINISHED", current_time=29.0,
                                                      duration=30.0))
        self.assertLess(self.c.position(), 5)
        self.c.next()
        last = os.path.basename(self.c.item.path)
        gate.set()
        self.assertTrue(tb.run_until(lambda: any(x[0] == "play_media" for x in mc.calls)))
        tb.run_until(lambda: False, 0.5)
        sent = [urllib.parse.unquote(x[1].rsplit("/", 1)[-1]) for x in mc.calls if x[0] == "play_media"]
        self.assertEqual(sent[-1], last)
        self.assertEqual(os.path.basename(self.c.item.path), last)

    def test_utf16_subtitles(self):
        p = os.path.join(TMP, "u.srt")
        with open(p, "wb") as f:
            f.write("1\n00:00:01,000 --> 00:00:02,000\nété\n".encode("utf-16"))
        self.assertIn("été", cast.read_text(p))

    def test_tv_refuses(self):
        self.tv.refuse = True
        errors = []
        self.c.connect(lambda e, *a: e == "error" and errors.append(a[1]))
        self.c.start_cast(self.session)
        self.assertTrue(tb.run_until(lambda: errors))


if __name__ == "__main__":
    unittest.main()
