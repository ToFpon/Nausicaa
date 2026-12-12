#!/usr/bin/env python3
"""Diagnostic YouTube : pourquoi mpv reçoit « 403 Forbidden » là où Phémios télécharge sans souci.

    python3 tools/ytprobe.py "https://www.youtube.com/watch?v=…"

Prend le MÊME yt-dlp et le MÊME moteur JavaScript que Nausicaa (backend/ytdl.py), demande les formats que mpv
lirait (ytdl-format de Nausicaa), puis essaie de télécharger le début de chaque piste (image, son) de plusieurs
façons et affiche la réponse de YouTube :
  A. comme mpv / ffmpeg : en-têtes donnés par yt-dlp, « Range: bytes=0- » (fichier entier demandé) ;
  B. comme yt-dlp : par morceaux, « &range=0-1048575 » dans l'adresse ;
  C. morceau par l'en-tête « Range: bytes=0-1048575 » ;
  D. sans les en-têtes de yt-dlp (User-Agent de Python).
N'affiche aucune adresse complète (elles contiennent l'adresse IP) : seulement le client YouTube et le format.
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nausicaa.backend import ytdl  # noqa: E402

CHUNK = 1024 * 1024


def attempt(url: str, headers: dict, label: str):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read(64 * 1024)
            print(f"    {label} : {r.status} ({len(data)} octets lus)")
    except urllib.error.HTTPError as e:
        print(f"    {label} : {e.code} {e.reason}")
    except OSError as e:
        print(f"    {label} : erreur {e}")


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    page = sys.argv[1]
    prog = ytdl.program()
    if not prog:
        print("Aucun yt-dlp.")
        return 1
    print(f"yt-dlp : {ytdl.source(prog)} — version {ytdl.version(prog)}")
    name, js = ytdl.js_runtime() if ytdl.up_to_date(prog) else ("", "")
    print(f"moteur JavaScript : {name or 'aucun'}")
    cmd = [prog, "-J", "--no-playlist", "-f", ytdl.FORMAT]
    if name:
        cmd += ["--js-runtimes", f"{name}:{js}"]
    r = subprocess.run(cmd + [page], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        print("yt-dlp a échoué :\n" + r.stderr[-2000:])
        return 1
    info = json.loads(r.stdout)
    fmts = info.get("requested_formats") or [info]
    print(f"titre : {info.get('title')}")
    for f in fmts:
        url = f.get("url", "")
        client = next((p.split("=", 1)[1] for p in url.split("&") if p.startswith("c=")), "?")
        print(f"\n  format {f.get('format_id')} ({f.get('vcodec')} / {f.get('acodec')}), client {client}, "
              f"protocole {f.get('protocol')}")
        headers = dict(f.get("http_headers") or info.get("http_headers") or {})
        sep = "&" if "?" in url else "?"
        attempt(url, dict(headers, Range="bytes=0-"), "A. comme mpv (Range: bytes=0-)")
        attempt(url + f"{sep}range=0-{CHUNK - 1}", headers, "B. comme yt-dlp (&range=…)")
        attempt(url, dict(headers, Range=f"bytes=0-{CHUNK - 1}"), "C. morceau (Range: bytes=0-…)")
        attempt(url, {"Range": "bytes=0-"}, "D. sans les en-têtes de yt-dlp")
    return 0


if __name__ == "__main__":
    sys.exit(main())
