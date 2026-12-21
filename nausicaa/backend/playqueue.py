"""File de lecture : éléments dans l'ordre d'ajout, ordre de lecture (mélangé ou non), élément
courant, mode de répétition. Pure logique (pas de mpv, pas de GTK), reprise d'Ithaca, enregistrée entre deux
lancements dans ~/.local/share/nausicaa/queue.json.

L'ordre affiché est l'ordre de lecture : mélanger réordonne la liste, l'élément courant passe en
tête et le reste est tiré au hasard ; démélanger rend l'ordre d'ajout.
"""

from __future__ import annotations

import json
import os
import random
from typing import Callable, Optional

from .media import Item
from ..settings import DATA_DIR

QUEUE_FILE = os.path.join(DATA_DIR, "queue.json")
REPEAT_MODES = ("consecutive", "all", "one")


class PlayQueue:
    def __init__(self, rng: Optional[random.Random] = None):
        self.original: list[Item] = []      # ordre d'ajout
        self.items: list[Item] = []         # ordre de lecture (= affichage)
        self.pos = -1                       # élément courant dans items, -1 : aucun
        self.repeat = "consecutive"
        self.shuffled = False
        self.rng = rng or random.Random()
        self._listeners: list[Callable[[str], None]] = []

    # -- écouteurs : « items » (liste changée), « current » (élément courant), « modes » --------
    def connect(self, cb):
        self._listeners.append(cb)

    def _emit(self, what: str):
        for cb in list(self._listeners):
            cb(what)

    # -- état ---------------------------------------------------------------------------
    @property
    def current(self) -> Optional[Item]:
        return self.items[self.pos] if 0 <= self.pos < len(self.items) else None

    def __len__(self):
        return len(self.items)

    def total_duration(self) -> float:
        return sum(s.duration for s in self.items)

    # -- contenu ---------------------------------------------------------------------------
    def add(self, songs: list[Item]):
        """Ajoute à la fin (mélangé : dispersés au hasard après l'élément courant)."""
        known = {s.path for s in self.original}
        new = []
        for s in songs:
            if s.path not in known:          # un élément n'est qu'une fois dans la file
                known.add(s.path)
                new.append(s)
        if not new:
            return []
        self.original.extend(new)
        if self.shuffled:
            for s in new:
                self.items.insert(self.rng.randint(self.pos + 1, len(self.items)), s)
        else:
            self.items.extend(new)
        self._emit("items")
        return new

    def remove(self, songs: list[Item]):
        """Retire ; si l'élément courant part, le suivant prend sa place (sans changer de position)."""
        gone = {id(s) for s in songs}
        current = self.current
        current_gone = current is not None and id(current) in gone
        before = sum(1 for s in self.items[:max(self.pos, 0)] if id(s) in gone)
        self.original = [s for s in self.original if id(s) not in gone]
        self.items = [s for s in self.items if id(s) not in gone]
        if current is None:
            self.pos = -1
        elif current_gone:
            self.pos = min(self.pos - before, len(self.items) - 1)
            if not self.items:
                self.pos = -1
        else:
            self.pos = self.items.index(current)
        self._emit("items")
        if current_gone:
            self._emit("current")

    def clear(self):
        self.original, self.items, self.pos = [], [], -1
        self._emit("items")
        self._emit("current")

    def move(self, song: Item, new_index: int):
        """Déplace un élément dans l'ordre de lecture (glisser dans la liste)."""
        current = self.current
        self.items.remove(song)
        self.items.insert(max(0, min(new_index, len(self.items))), song)
        if not self.shuffled:
            self.original = list(self.items)
        self.pos = self.items.index(current) if current is not None else -1
        self._emit("items")

    # -- déplacement -----------------------------------------------------------------------
    def set_current(self, index: int):
        self.pos = index if 0 <= index < len(self.items) else -1
        self._emit("current")

    def next_index(self) -> Optional[int]:
        """Morceau suivant selon le mode de répétition (None : fin de la file)."""
        if not self.items:
            return None
        if self.pos < 0:
            return 0
        if self.repeat == "one":
            return self.pos
        if self.pos + 1 < len(self.items):
            return self.pos + 1
        return 0 if self.repeat == "all" else None

    def previous_index(self) -> Optional[int]:
        if not self.items:
            return None
        if self.pos > 0:
            return self.pos - 1
        return len(self.items) - 1 if self.repeat == "all" else 0

    def advance(self) -> Optional[Item]:
        i = self.next_index()
        if i is None:
            return None
        self.set_current(i)
        return self.current

    def back(self) -> Optional[Item]:
        i = self.previous_index()
        if i is None:
            return None
        self.set_current(i)
        return self.current

    # -- modes --------------------------------------------------------------------------
    def set_repeat(self, mode: str):
        if mode in REPEAT_MODES and mode != self.repeat:
            self.repeat = mode
            self._emit("modes")

    def cycle_repeat(self) -> str:
        self.set_repeat(REPEAT_MODES[(REPEAT_MODES.index(self.repeat) + 1) % len(REPEAT_MODES)])
        return self.repeat

    def set_shuffled(self, value: bool):
        if value == self.shuffled:
            return
        self.shuffled = value
        current = self.current
        if value:
            rest = [s for s in self.items if s is not current]
            self.rng.shuffle(rest)
            self.items = ([current] if current is not None else []) + rest
            self.pos = 0 if current is not None else -1
        else:
            self.items = list(self.original)
            self.pos = self.items.index(current) if current is not None else -1
        self._emit("items")
        self._emit("modes")

    # -- persistance ---------------------------------------------------------------------
    def save(self, position: float = 0.0, path: str = QUEUE_FILE):
        data = {"version": 1, "songs": [s.path for s in self.original],
                "titles": {s.path: s.title for s in self.original if s.title},
                "order": [self.original.index(s) for s in self.items] if self.shuffled else None,
                "current": self.current.path if self.current else "", "position": position,
                "repeat": self.repeat, "shuffled": self.shuffled}
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                # ensure_ascii : un nom non UTF-8 (« \udce9 ») passe tel quel ; sans, chaque enregistrement
                # levait UnicodeEncodeError et la file n'était plus jamais enregistrée
                json.dump(data, fh, ensure_ascii=True)
            os.replace(tmp, path)
        except (OSError, ValueError):
            pass


def load_saved(path: str = QUEUE_FILE) -> Optional[dict]:
    """File enregistrée (chemins encore présents seulement), None s'il n'y en a pas."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("songs"):
        return None
    songs, order = data["songs"], data.get("order")
    if not isinstance(songs, list):
        return None
    keep = [i for i, p in enumerate(songs) if isinstance(p, str) and ("://" in p or os.path.isfile(p))]
    data["songs"] = [songs[i] for i in keep]
    if isinstance(order, list):
        # ordre mélangé : un seul fichier supprimé entre-temps le faisait perdre en entier
        new = {old: i for i, old in enumerate(keep)}
        data["order"] = [new[i] for i in order if isinstance(i, int) and i in new]
    return data if data["songs"] else None


def restore(queue: PlayQueue, data: dict, songs: list[Item]):
    """Remet la file enregistrée (songs : éléments relus, dans l'ordre de data["songs"])."""
    by_path = {s.path: s for s in songs}
    original = [by_path[p] for p in data["songs"] if p in by_path]
    queue.original = original
    queue.shuffled = bool(data.get("shuffled"))
    order = data.get("order")
    if queue.shuffled and isinstance(order, list) and sorted(order) == list(range(len(data["songs"]))):
        paths = [data["songs"][i] for i in order]
        queue.items = [by_path[p] for p in paths if p in by_path]
    else:
        queue.items = list(original)
    queue.repeat = data.get("repeat") if data.get("repeat") in REPEAT_MODES else "consecutive"
    cur = data.get("current")
    queue.pos = next((i for i, s in enumerate(queue.items) if s.path == cur), -1)
    queue._emit("items")
    queue._emit("modes")
    queue._emit("current")
