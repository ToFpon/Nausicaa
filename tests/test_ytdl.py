"""YouTube et sites de vidéos par yt-dlp (backend/ytdl.py) : vrai mpv, vrai yt-dlp du système s'il est là, sur une
page web servie en local (yt-dlp « generic » y trouve la vidéo) — pas de réseau : YouTube refuse le bac à sable."""
import functools
import hashlib
import http.server
import io
import zipfile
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
from nausicaa.backend import positions, updater, ytdl  # noqa: E402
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
        self.server.server_close()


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
            self.assertEqual(ytdl.source(), "phemios")
        finally:
            os.remove(own)


class _Handler(http.server.BaseHTTPRequestHandler):
    """Faux GitHub : « latest » redirige vers la version, puis les fichiers de self.server.files."""

    def do_GET(self):
        files = self.server.files
        if self.path == "/r":
            self.send_response(302)
            self.send_header("Location", "/r/tag/2099.12.31")
            self.end_headers()
            return
        data = files.get(self.path, b"ok" if self.path.startswith("/r/tag/") else None)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class UpdaterTest(unittest.TestCase):
    """Copie de yt-dlp / deno propre à Nausicaa (demande de Tof) : empreinte vérifiée, rien de posé sinon, et
    elle passe avant celle du système, après celle de Phémios."""

    def setUp(self):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.srv.files = {}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}/r"
        self.saved = {k: os.environ.pop(k, None) for k in ("http_proxy", "HTTP_PROXY", "NAUSICAA_YTDLP")}
        updater.remove_own()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        updater.remove_own()
        for k, v in self.saved.items():
            if v is not None:
                os.environ[k] = v

    @staticmethod
    def zipapp():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("__main__.py", "print('2099.12.31')\n")
        return b"#!/usr/bin/env python3\n" + buf.getvalue()

    def serve_ytdlp(self, digest=None):
        data = self.zipapp()
        self.srv.files = {"/r/download/yt-dlp": data,
                          "/r/download/SHA2-256SUMS":
                              f"{digest or hashlib.sha256(data).hexdigest()}  yt-dlp\n".encode()}

    def test_install_ytdlp(self):
        self.serve_ytdlp()
        self.assertEqual(updater.install_ytdlp(base=self.base), "2099.12.31")
        self.assertEqual(ytdl.source(), "own")
        self.assertEqual(ytdl.program(), os.path.join(ytdl.own_bin(), "yt-dlp"))
        self.assertTrue(ytdl.up_to_date(ytdl.program()))
        self.assertEqual(updater.latest_tag(self.base), "2099.12.31")

    def test_bad_checksum_installs_nothing(self):
        self.serve_ytdlp(digest="0" * 64)
        with self.assertRaises(updater.UpdateError):
            updater.install_ytdlp(base=self.base)
        self.assertNotEqual(ytdl.source(), "own")
        folder = ytdl.own_bin()
        self.assertFalse(os.path.isdir(folder) and [f for f in os.listdir(folder) if f.startswith(".")])

    def test_install_deno(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("deno", "#!/bin/sh\necho deno 2.9\n")
        data = buf.getvalue()
        asset = updater.deno_asset()
        self.srv.files = {f"/r/download/{asset}": data,
                          f"/r/download/{asset}.sha256sum": f"{hashlib.sha256(data).hexdigest()}  {asset}\n".encode()}
        path = updater.install_deno(base=self.base)
        self.assertEqual(ytdl.js_runtime(), ("deno", path))

    def test_own_copy_gets_js_runtime(self):
        self.serve_ytdlp()
        updater.install_ytdlp(base=self.base)
        name, js = ytdl.js_runtime()
        opts = ytdl.mpv_options()
        self.assertEqual(opts["script_opts"], f"ytdl_hook-ytdl_path={ytdl.program()}")
        if name:
            self.assertIn(f"js-runtimes={name}:{js}", opts["ytdl_raw_options"])

    def test_live_switch_on(self):
        """Installée pendant que Nausicaa tourne : branchée sur mpv sans redémarrer."""
        c = Controller(Player(video=False, audio_output="null", ytdl=False), os.path.join(TMP, "q-live.json"),
                       positions.Positions(os.path.join(TMP, "pos-live.json")))
        try:
            self.serve_ytdlp()
            updater.install_ytdlp(base=self.base)
            c.apply_ytdl()
            self.assertTrue(c.player.mpv["ytdl"])
            self.assertIn(ytdl.own_bin(), str(c.player.mpv["script-opts"]))
        finally:
            c.shutdown()

    def test_unreachable(self):
        with self.assertRaises(updater.UpdateError):
            updater.install_ytdlp(base="http://127.0.0.1:9/r")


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


class _Slow(http.server.BaseHTTPRequestHandler):
    """Serveur lent avec Range (imite un flux : un saut loin oblige à recharger)."""
    protocol_version = "HTTP/1.1"
    RATE = 400_000

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = os.path.join(self.server.root, self.path.lstrip("/").split("?")[0])
        size = os.path.getsize(path)
        start, end = 0, size - 1
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start, end = int(a), int(b) if b else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(32768, left))
                    self.wfile.write(chunk)
                    left -= len(chunk)
                    time.sleep(len(chunk) / self.RATE)
            except (BrokenPipeError, ConnectionResetError):
                pass


class BufferingTest(unittest.TestCase):
    """Saut loin dans un flux lent : la fenêtre est prévenue (événement « buffering », paused-for-cache), puis la
    lecture reprend ; saut approché (keyframes) accepté."""

    def test_seek_far_reports_buffering(self):
        root = os.path.join(TMP, "slow")
        os.makedirs(root, exist_ok=True)
        clip = os.path.join(root, "long.mp4")
        import subprocess
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=25:duration=120", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=120", "-c:v", "libx264", "-preset", "ultrafast", "-g", "50",
                        "-b:v", "1500k", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", clip],
                       check=True)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
        srv.daemon_threads = True
        srv.root = root
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        settings.data.clear()
        c = Controller(Player(video=False, audio_output="null", cache="yes"), os.path.join(TMP, "q-slow.json"),
                       positions.Positions(os.path.join(TMP, "pos-slow.json")))
        events = []
        c.connect(lambda e, *a: events.append(e))
        try:
            c.open_paths([f"http://127.0.0.1:{srv.server_port}/long.mp4"])
            self.assertTrue(run_until(lambda: c.player.position() > 1, 30), "le flux ne démarre pas")
            c.seek_to(60, exact=False)
            c.seek_to(90)
            self.assertTrue(run_until(lambda: "buffering" in events, 15), "pas d'événement « buffering »")
            self.assertTrue(run_until(lambda: c.player.position() > 91, 40), f"bloqué à {c.player.position()}")
            self.assertTrue(run_until(lambda: not c.player.values.get("paused-for-cache"), 10))
        finally:
            c.shutdown()
            srv.shutdown()
            srv.server_close()


class FallbackClientTest(unittest.TestCase):
    """Vidéo YouTube refusée par le client par défaut (403 sur toutes ses adresses, vu chez Tof) : relancée une fois
    avec « web_embedded » (ytdl.FALLBACK_CLIENTS), sans message ; le client de secours est retiré ensuite. Faux
    yt-dlp : sans ce client, il donne une adresse refusée (403) ; avec, la vraie vidéo."""

    def test_retry_with_web_embedded(self):
        site = Site()
        fake = os.path.join(TMP, "fake-yt-dlp")
        forbidden = site.url.replace("page.html", "interdit.mp4")
        good = site.url.replace("page.html", "clip.mp4")
        log = os.path.join(TMP, "fake-yt-dlp.log")
        with open(fake, "w") as f:
            f.write(f"""#!{sys.executable}
import json, sys
args = " ".join(sys.argv[1:])
open({log!r}, "a").write(args + "\\n")
if "--version" in sys.argv:
    print("2099.12.31"); sys.exit(0)
url = {good!r} if "player_client=web_embedded" in args else {forbidden!r}
print(json.dumps({{"id": "x", "title": "Vidéo YouTube", "url": url, "ext": "mp4", "protocol": "http",
                  "extractor": "youtube", "webpage_url": sys.argv[-1]}}))
""")
        os.chmod(fake, 0o755)
        os.environ["NAUSICAA_YTDLP"] = fake
        old = ytdl.is_youtube
        ytdl.is_youtube = lambda url: True                    # adresse locale prise pour YouTube
        settings.data.clear()
        c = Controller(Player(video=False, audio_output="null", **ytdl.mpv_options()),
                       os.path.join(TMP, "q-yt.json"), positions.Positions(os.path.join(TMP, "pos-yt.json")))
        errors = []
        c.connect(lambda e, *a: errors.append(a) if e == "error" else None)
        try:
            c.open_paths([site.url.replace("page.html", "watch?v=abc")])
            self.assertTrue(run_until(lambda: c.player.duration() > 0, 40), f"pas relancée ; erreurs : {errors}")
            self.assertEqual(errors, [])
            with open(log) as f:
                calls = [line for line in f if "--version" not in line]
            self.assertTrue(any("web_embedded" not in line for line in calls), "pas d'essai par défaut d'abord")
            self.assertTrue(any("player_client=web_embedded" in line for line in calls), "pas de relance")
            self.assertTrue(run_until(lambda: c._yt_client == "", 5), "client de secours resté")
            self.assertNotIn("web_embedded", str(c.player.mpv["ytdl-raw-options"]))
        finally:
            c.shutdown()
            ytdl.is_youtube = old
            os.environ.pop("NAUSICAA_YTDLP", None)
            site.stop()


if __name__ == "__main__":
    unittest.main()
