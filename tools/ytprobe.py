#!/usr/bin/env python3
"""Diagnostic YouTube : pourquoi mpv reçoit « 403 Forbidden » là où Phémios télécharge sans souci.

    python3 tools/ytprobe.py "https://www.youtube.com/watch?v=…"

Prend le MÊME yt-dlp et le MÊME moteur JavaScript que Nausicaa (backend/ytdl.py), demande les adresses à yt-dlp de
plusieurs façons (réglages de Nausicaa, comme Phémios, cookies du navigateur réglés dans Phémios, autres clients
YouTube), puis essaie de lire le début de chaque piste comme mpv. Une ligne par essai : « 200 » = YouTube donne la
piste, « 403 » = refusée. Teste aussi IPv4 / IPv6 (YouTube lie ses adresses à l'IP qui les a demandées).
N'affiche aucune adresse complète (elles contiennent l'adresse IP).
"""

import json
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nausicaa.backend import ytdl  # noqa: E402

_real_getaddrinfo = socket.getaddrinfo


def _family(fam):
    def gai(host, *args, **kw):
        res = _real_getaddrinfo(host, *args, **kw)
        only = [r for r in res if r[0] == fam]
        return only or res
    return gai


def fetch(url: str, headers: dict, family=None) -> str:
    socket.getaddrinfo = _family(family) if family else _real_getaddrinfo
    try:
        req = urllib.request.Request(url, headers=dict(headers, Range="bytes=0-"))
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read(16 * 1024)
            return str(r.status)
    except urllib.error.HTTPError as e:
        return str(e.code)
    except OSError as e:
        return f"erreur ({e})"
    finally:
        socket.getaddrinfo = _real_getaddrinfo


def phemios_cookies() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    try:
        with open(os.path.join(base, "phemios", "settings.json"), encoding="utf-8") as f:
            value = json.load(f).get("cookies_browser", "")
            return value if isinstance(value, str) else ""
    except (OSError, ValueError):
        return ""


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    page = sys.argv[1]
    prog = ytdl.program()
    if not prog:
        print("Aucun yt-dlp.")
        return 1
    name, js = ytdl.js_runtime() if ytdl.up_to_date(prog) else ("", "")
    cookies = phemios_cookies()
    print(f"yt-dlp : {ytdl.source(prog)} {ytdl.version(prog)} · moteur JavaScript : {name or 'aucun'} · "
          f"cookies réglés dans Phémios : {cookies or 'aucun'}")
    base = [prog, "-J", "--no-playlist", "--no-warnings"] + (["--js-runtimes", f"{name}:{js}"] if name else [])
    nausicaa_fmt = ["-f", ytdl.FORMAT]
    tries = [("Nausicaa (réglages actuels)", nausicaa_fmt, None),
             ("Nausicaa, lu en IPv4", nausicaa_fmt, socket.AF_INET),
             ("Nausicaa, lu en IPv6", nausicaa_fmt, socket.AF_INET6),
             ("comme Phémios", ["-f", "bv*+ba/b", "-S", "res:1080"]
              + (["--cookies-from-browser", cookies] if cookies else []), None)]
    if cookies:
        tries.append((f"Nausicaa + cookies de {cookies}", nausicaa_fmt + ["--cookies-from-browser", cookies], None))
    for client in ("web_safari", "web", "mweb", "android_vr", "tv_simply", "web_embedded"):
        tries.append((f"client {client}", nausicaa_fmt + ["--extractor-args", f"youtube:player_client={client}"],
                      None))
    tries.append(("format 18 (un seul fichier, 360p)", ["-f", "18"], None))
    for label, extra, family in tries:
        try:
            r = subprocess.run(base + extra + ["--", page], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            print(f"{label:40} : yt-dlp trop long")
            continue
        if r.returncode != 0:
            last = (r.stderr.strip().splitlines() or ["?"])[-1]
            print(f"{label:40} : yt-dlp échoue — {last[:110]}")
            continue
        info = json.loads(r.stdout)
        parts = []
        for f in info.get("requested_formats") or [info]:
            url = f.get("url", "")
            client = next((p.split("=", 1)[1] for p in url.split("&") if p.startswith("c=")), "?")
            headers = dict(f.get("http_headers") or info.get("http_headers") or {})
            parts.append(f"{f.get('format_id')}/{client} → {fetch(url, headers, family)}")
        print(f"{label:40} : " + " · ".join(parts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
