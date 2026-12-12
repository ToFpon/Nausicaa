"""YouTube et sites de vidéos par yt-dlp (backend/ytdl.py) : vrai mpv, vrai yt-dlp du système s'il est là, sur une
page web servie en local (yt-dlp « generic » y trouve la vidéo) — pas de réseau : YouTube refuse le bac à sable."""
import functools
import http.server
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
TMP = tempfile.mkdtemp(prefix="nausicaa-ytdl-")
for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ.setdefault(var, os.path.join(TMP, var.lower()))

from gi.repository import GLib  # noqa: E402

import media as testmedia  # noqa: E402
from nausicaa.backend import positions, ytdl  # noqa: E402
from nausicaa.backend.controller import Controller  # noqa: E402
from nausicaa.backend.player import Player  # noqa: E402
from nausicaa.settings import settings  # noqa: E402


def run_until(cond, timeout=15.0):
    ctx = GLib.MainContext.default()
    end = time.time() + timeout
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond():
            return True
        time.sleep(0.02)
    return False


class Site:
    """Petit site : une page avec une balise <video>."""

    def __init__(self):
        self.root = os.path.join(TMP, "www")
        os.makedirs(self.root, exist_ok=True)
        testmedia.video(os.path.join(self.root, "clip.mp4"), 4)
        with open(os.path.join(self.root, "page.html"), "w") as f:
            f.write('<html><head><title>Une belle vidéo</title></head>'
                    '<body><video src="clip.mp4" controls></video></body></html>')
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=self.root)
        handler.log_message = lambda *a: None
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/page.html"

    def stop(self):
        self.server.shutdown()


class PureTest(unittest.TestCase):
    def test_web_page(self):
        self.assertTrue(ytdl.is_web_page("https://www.youtube.com/watch?v=abc&pp=x"))
        self.assertFalse(ytdl.is_web_page("https://exemple.fr/film.mkv?token=1"))
        self.assertFalse(ytdl.is_web_page("http://radio.fr/flux.m3u8"))
        self.assertFalse(ytdl.is_web_page("/home/tof/film.mkv"))

    def test_options(self):
        old = os.environ.get("NAUSICAA_YTDLP")
        try:
            os.environ["NAUSICAA_YTDLP"] = os.path.join(TMP, "absent")
            self.assertEqual(ytdl.mpv_options(), {"ytdl": False})
            fake = os.path.join(TMP, "yt-dlp")
            with open(fake, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
            os.environ["NAUSICAA_YTDLP"] = fake
            opts = ytdl.mpv_options()
            self.assertTrue(opts["ytdl"])
            self.assertEqual(opts["script_opts"], f"ytdl_hook-ytdl_path={fake}")
            self.assertNotIn("js-runtimes", opts["ytdl_raw_options"])     # pas la copie de Phémios
        finally:
            if old is None:
                os.environ.pop("NAUSICAA_YTDLP", None)
            else:
                os.environ["NAUSICAA_YTDLP"] = old

    def test_phemios_copy_first(self):
        bin_dir = os.path.join(os.environ["XDG_DATA_HOME"], "phemios", "bin")
        os.makedirs(bin_dir, exist_ok=True)
        own = os.path.join(bin_dir, "yt-dlp")
        with open(own, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(own, 0o755)
        try:
            self.assertEqual(ytdl.program(), own)
            self.assertTrue(ytdl.from_phemios(own))
        finally:
            os.remove(own)


@unittest.skipUnless(shutil.which("yt-dlp"), "yt-dlp absent")
class PageTest(unittest.TestCase):
    """Une page web (pas un fichier) s'ouvre : yt-dlp en tire la vidéo, son titre devient celui de l'élément."""

    def setUp(self):
        settings.data.clear()
        os.environ["NAUSICAA_YTDLP"] = shutil.which("yt-dlp")
        self.site = Site()

    def tearDown(self):
        self.site.stop()
        os.environ.pop("NAUSICAA_YTDLP", None)

    def _controller(self, **opts):
        return Controller(Player(video=False, audio_output="null", **opts), os.path.join(TMP, "q.json"),
                          positions.Positions(os.path.join(TMP, "pos.json")))

    def test_page_plays_with_title(self):
        c = self._controller(**ytdl.mpv_options())
        try:
            c.open_paths([self.site.url])
            self.assertTrue(run_until(lambda: c.player.duration() > 0, 30), "la page n'a pas été lue")
            self.assertTrue(run_until(lambda: c.item is not None and c.item.title.startswith("Une belle vidéo")),
                            f"titre : {c.item.title if c.item else None!r}")
        finally:
            c.shutdown()

    def test_without_ytdlp_clear_message(self):
        os.environ["NAUSICAA_YTDLP"] = os.path.join(TMP, "absent")
        c = self._controller(ytdl=False)
        errors = []
        c.connect(lambda e, *a: errors.append(a[1]) if e == "error" else None)
        try:
            c.open_paths([self.site.url.replace("127.0.0.1", "127.0.0.1") + "?v=1"])
            self.assertTrue(run_until(lambda: errors, 20))
            self.assertIn("yt-dlp", errors[0])
        finally:
            c.shutdown()


if __name__ == "__main__":
    unittest.main()
