"""Préférences persistantes (JSON dans ~/.config/nausicaa). Seules les valeurs choisies par
l'utilisateur sont écrites : une valeur par défaut corrigée plus tard s'applique à tous ceux qui
n'y ont pas touché."""

from __future__ import annotations

import json
import os
from typing import Any

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nausicaa")
CONFIG_FILE = os.path.join(CONFIG_DIR, "settings.json")
DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "nausicaa")
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "nausicaa")

DEFAULTS: dict[str, Any] = {
    "theme": "system",              # system, light, dark
    "language": "system",           # system, fr, en, de (appliqué au prochain démarrage)
    # Lecture
    "volume": 100,                  # 0..volume_max (échelle de mpv, en %)
    "volume_max": 100,              # 100 ou 150 (amplification, comme VLC)
    "muted": False,
    "repeat": "consecutive",        # consecutive (s'arrête à la fin), all, one
    "shuffle": False,
    "seek_short": 5,                # ← / → (secondes)
    "seek_long": 60,                # Ctrl+← / → (secondes)
    "wheel_step": 5,                # un cran de molette (% de volume)
    "credits_auto": False,          # générique de fin : passer tout seul (sinon bouton « Épisode suivant »)
    "credits_countdown": 10,        # secondes avant l'épisode suivant (bouton « Épisode suivant dans N s ») ; 0 = non
    "audio_language": "",           # langues préférées pour mpv (alang / slang), ex. « fr,fre,fra »
    "subtitle_language": "",
    "sub_scale": 100,               # taille des sous-titres, en % (sub-scale de mpv : texte ET stylés .ass)
    "sub_color": "#FFFFFF",         # couleur du texte des sous-titres (sub-color : texte seulement, pas les .ass)
    # Fenêtre
    "window_width": 960,
    "window_height": 600,
    "window_maximized": False,      # fermée maximisée : rouverte maximisée
    "playlist_visible": False,
    "playlist_side": "end",          # file de lecture à droite (end) ou à gauche (start) — gauchers / droitiers
    "show_remaining": False,
    "cast_trusted": [],             # appareils pour lesquels on ne prévient plus des formats à risque (clé : uuid)
    # image dans l'image : taille (px logiques) et position (px de l'écran X11) retenues ; 0 / -1 : aucune
    "pip_width": 0,
    "pip_height": 0,
    "pip_x": -1,
    "pip_y": -1,        # à droite de la barre : temps restant (« -37:15 ») au lieu de la durée
    # bibliothèque de l'accueil (fonctionnalité « library ») : dossiers lus ([] : le dossier Vidéos) et
    # images choisies à la main ({chemin de la série / du film: image})
    "library_dirs": [],
    "library_images": {},
    "ytdl_last_check": 0.0,         # dernière vérification de la copie de yt-dlp de Nausicaa (une fois par semaine)
    "tmdb_key": "",                 # clé d'API TMDB de l'utilisateur (fonctionnalité « tmdb »), v3 ou jeton v4
    "previous_defaults": {},        # application par défaut d'avant, par type (defaultapp.py)
    "features": {},                 # fonctionnalités activées / désactivées (voir features.py)
}


def _fits(value, default) -> bool:
    """Valeur du bon type (un settings.json abîmé ou écrit à la main ne doit rien casser)."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, type(default))


class Settings:
    def __init__(self, path: str = CONFIG_FILE):
        self.path = path
        self.data: dict[str, Any] = {}
        try:
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                self.data = {k: v for k, v in loaded.items() if k in DEFAULTS and _fits(v, DEFAULTS[k])}
        except (OSError, ValueError):
            pass
        self._listeners = []

    def __getitem__(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key, value):
        if self[key] == value:
            return
        self.data[key] = value
        self.save()
        for cb in list(self._listeners):
            cb(key, value)

    def connect(self, cb):
        self._listeners.append(cb)

    def disconnect(self, cb):
        if cb in self._listeners:
            self._listeners.remove(cb)

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                # ensure_ascii : un dossier au nom non UTF-8 bloquait TOUT enregistrement des réglages
                json.dump(self.data, fh, indent=2, ensure_ascii=True)
            os.replace(tmp, self.path)
        except OSError:
            pass


settings = Settings()
