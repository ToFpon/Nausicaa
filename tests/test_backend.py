"""Moteur sans interface : médias, file, positions de reprise, contrôleur sur un vrai mpv (sortie
vidéo et son factices).

    python3.12 -m unittest discover -s tests
"""

import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
TMP = tempfile.mkdtemp(prefix="nausicaa-test-")
for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ[var] = os.path.join(TMP, var.lower())

from gi.repository import GLib  # noqa: E402

import media as testmedia  # noqa: E402
from nausicaa import features  # noqa: E402
from nausicaa.backend import media, playlists, positions  # noqa: E402
from nausicaa.backend.controller import Controller, sub_color, sub_scale  # noqa: E402
from nausicaa.backend.media import Item  # noqa: E402
from nausicaa.backend.player import Player  # noqa: E402
from nausicaa.backend.playqueue import PlayQueue  # noqa: E402
from nausicaa.settings import Settings, settings  # noqa: E402

LIB = testmedia.library(os.path.join(TMP, "lib"))


def run_until(cond, timeout=10.0):
    ctx = GLib.MainContext.default()
    end = time.time() + timeout
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class MediaTest(unittest.TestCase):
    def test_natural_order_and_siblings(self):
        found = media.siblings(LIB["e2"])
        self.assertEqual([os.path.basename(p) for p in found], ["Épisode 1.mp4", "Épisode 2.mp4", "Épisode 10.mp4"])

    def test_siblings_only_for_episodes(self):
        """« 14 / 14 » pour un film rangé avec d'autres films (vu chez Tof) : un film est ouvert SEUL ; des épisodes
        nommés « S01E02 » amènent ceux de LA MÊME série, pas ceux d'une autre série du même dossier."""
        root = os.path.join(TMP, "voisins")
        films = os.path.join(root, "Films")
        mixed = os.path.join(root, "Téléchargements")
        os.makedirs(films, exist_ok=True)
        os.makedirs(mixed, exist_ok=True)
        names = {films: ["Tombé du ciel (2026) GL0P.mkv", "Blade Runner 2049 (2017).mkv", "Dune (2021).mkv"],
                 mixed: ["Dark.S01E01.mkv", "Dark.S01E02.mkv", "Elsbeth.S01E01.mkv", "Elsbeth.S01E02.mkv",
                         "dark s02e01.mkv", "Film (2019).mkv"]}
        for folder, files in names.items():
            for n in files:
                open(os.path.join(folder, n), "wb").close()
        film = os.path.join(films, "Tombé du ciel (2026) GL0P.mkv")
        self.assertEqual(media.siblings(film), [film])
        got = [os.path.basename(p) for p in media.siblings(os.path.join(mixed, "Dark.S01E02.mkv"))]
        self.assertEqual(got, ["Dark.S01E01.mkv", "Dark.S01E02.mkv", "dark s02e01.mkv"])
        self.assertEqual(media.siblings(os.path.join(mixed, "Film (2019).mkv")), [os.path.join(mixed, "Film (2019).mkv")])

    def test_expand_folder(self):
        found = media.expand([LIB["root"]])
        names = [os.path.basename(p) for p in found]
        self.assertIn("chanson.mp3", names)
        self.assertNotIn("notes.txt", names)
        self.assertNotIn("Épisode 2.fr.srt", names)
        self.assertLess(names.index("Épisode 2.mp4"), names.index("Épisode 10.mp4"))

    def test_expand_playlist_and_no_duplicates(self):
        pl = os.path.join(TMP, "liste.m3u")
        playlists.save([Item(LIB["e10"], "Dixième"), Item(LIB["e1"])], pl)
        titles = {}
        found = media.expand([pl, LIB["e1"]], titles)
        self.assertEqual(found, [LIB["e10"], LIB["e1"]])
        self.assertEqual(titles[LIB["e10"]], "Dixième")
        with open(pl, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("\nlib/Séries/La Mer/Épisode 10.mp4\n", text)      # chemin relatif à la liste

    def test_external_subtitles(self):
        self.assertEqual([os.path.basename(p) for p in media.external_subtitles(LIB["e2"])], ["Épisode 2.fr.srt"])

    def test_name_key_bytes(self):
        self.assertIsInstance(media.name_key("⽨ é"), bytes)


class PositionsTest(unittest.TestCase):
    def test_rules(self):
        pos = positions.Positions(os.path.join(TMP, "pos.json"))
        film = LIB["film"]
        self.assertFalse(pos.remember(film, 5, 90))            # tout début : rien
        self.assertEqual(pos.get(film), 0)
        self.assertTrue(pos.remember(film, 40, 90))
        self.assertEqual(pos.get(film), 40)
        pos.save()
        self.assertEqual(positions.Positions(os.path.join(TMP, "pos.json")).get(film), 40)
        self.assertTrue(pos.remember(film, 85, 90))            # fin : vue, oubliée
        self.assertEqual(pos.get(film), 0)
        self.assertTrue(pos.entry(positions.key_for(film)).get("seen"), "vue")
        self.assertTrue(pos.remember(film, 40, 90))            # revue en partie : reprise, toujours vue
        self.assertEqual(pos.get(film), 40)
        self.assertTrue(pos.entry(positions.key_for(film)).get("seen"))
        self.assertEqual(pos.entry(positions.key_for(film)).get("dur"), 90)
        pos.forget(film)                                        # « Depuis le début » : reste vue
        self.assertEqual(pos.get(film), 0)
        self.assertTrue(pos.entry(positions.key_for(film)).get("seen"))
        pos.finished(LIB["e1"], 3)                              # clip court lu jusqu'au bout : vu aussi
        self.assertTrue(pos.entry(positions.key_for(LIB["e1"])).get("seen"))
        self.assertFalse(pos.remember(LIB["e1"], 2, 3))        # clip court
        self.assertFalse(pos.remember("https://exemple/flux", 100, 1000))

    def test_hidden_from_resume(self):
        """« Retirer de Reprendre » : la position reste ; regardée de nouveau, la vidéo revient dans la liste."""
        pos = positions.Positions(os.path.join(TMP, "pos-cache.json"))
        film = LIB["film"]
        self.assertFalse(pos.hide(film), "rien de retenu : rien à cacher")
        pos.remember(film, 40, 90)
        self.assertTrue(pos.hide(film))
        k = positions.key_for(film)
        self.assertTrue(pos.entry(k).get("hidden"))
        self.assertEqual(pos.get(film), 40, "la reprise marche toujours")
        pos.remember(film, 50, 90)
        self.assertFalse(pos.entry(k).get("hidden"), "regardée de nouveau : de retour dans « Reprendre »")
        pos.hide(film)
        self.assertTrue(pos.hide(film, False))
        self.assertFalse(pos.entry(k).get("hidden"), "« Annuler »")

    def test_damaged_file(self):
        path = os.path.join(TMP, "abime.json")
        with open(path, "w") as fh:
            fh.write('{"x": 3, "y": {"pos": "a"}}')
        self.assertEqual(positions.Positions(path).data, {})


class SettingsTest(unittest.TestCase):
    def test_wrong_types_ignored(self):
        path = os.path.join(TMP, "settings.json")
        with open(path, "w") as fh:
            fh.write('{"volume": "fort", "muted": 1, "volume_max": 150, "inconnu": 3}')
        s = Settings(path)
        self.assertEqual(s["volume"], 100)
        self.assertFalse(s["muted"])
        self.assertEqual(s["volume_max"], 150)


class QueueTest(unittest.TestCase):
    def test_add_once_and_remove_current(self):
        q = PlayQueue()
        a, b, c = Item("/a"), Item("/b"), Item("/c")
        q.add([a, b, c, Item("/a")])
        self.assertEqual(len(q), 3)
        q.set_current(1)
        q.remove([b])
        self.assertIs(q.current, c)


class PlayerTest(unittest.TestCase):
    def setUp(self):
        self.player = Player(video=False, audio_output="null")

    def tearDown(self):
        self.player.shutdown()

    def test_start_position_and_eof(self):
        self.player.load(LIB["e1"], start=2.0)
        self.assertTrue(run_until(lambda: self.player.position() >= 2.0))
        self.assertTrue(run_until(lambda: self.player.get("eof-reached")))
        self.assertEqual(len(self.player.tracks("video")), 1)

    def test_two_audio_tracks(self):
        self.player.load(LIB["e2"])
        self.assertTrue(run_until(lambda: len(self.player.tracks("audio")) == 2))
        langs = [t.get("lang") for t in self.player.tracks("audio")]
        self.assertEqual(langs, ["fre", "eng"])
        self.assertTrue(run_until(lambda: len(self.player.tracks("sub")) == 1))   # Épisode 2.fr.srt


class ControllerTest(unittest.TestCase):
    def setUp(self):
        settings.data.clear()
        self.events = []
        self.pos = positions.Positions(os.path.join(TMP, f"pos-{id(self)}.json"))
        self.c = Controller(Player(video=False, audio_output="null"), os.path.join(TMP, f"q-{id(self)}.json"),
                            self.pos)
        self.c.connect(lambda e, *a: self.events.append((e, a)))

    def tearDown(self):
        self.c.shutdown()

    def test_next_episodes_then_chain(self):
        self.c.open_paths([LIB["e2"]])
        self.assertTrue(run_until(lambda: self.c.item is not None))
        self.assertEqual([os.path.basename(i.path) for i in self.c.queue.items],
                         ["Épisode 1.mp4", "Épisode 2.mp4", "Épisode 10.mp4"])
        self.assertEqual(os.path.basename(self.c.item.path), "Épisode 2.mp4")
        self.assertTrue(run_until(lambda: self.c.player.duration() > 0))
        self.c.seek_to(self.c.player.duration() - 1)            # 30 s : on saute à la fin
        self.assertTrue(run_until(lambda: os.path.basename(self.c.player.path or "") == "Épisode 10.mp4", 12))
        self.assertTrue(run_until(lambda: ("ended", ()) in self.events, 12))

    def test_enqueue_keeps_playing_video(self):
        """« Ajouter à la file de Nausicaa » (Odysseus, `nausicaa --enqueue`) : pendant la lecture, au bout de la
        file sans couper la vidéo en cours ; en pause : la lecture démarre sur le premier ajouté."""
        self.c.open_paths([LIB["e2"]])
        self.assertTrue(run_until(lambda: self.c.item is not None and self.c.playing))
        playing = self.c.item
        self.c.open_paths([LIB["film"]], replace=False, enqueue=True)
        self.assertTrue(run_until(lambda: any(i.path == LIB["film"] for i in self.c.queue.items)))
        run_until(lambda: False, 0.5)
        self.assertIs(self.c.item, playing, "la vidéo en cours continue")
        self.assertTrue(self.c.playing)
        self.assertEqual(self.c.queue.items[-1].path, LIB["film"])
        self.c.set_paused(True)
        self.assertTrue(run_until(lambda: not self.c.playing))
        self.c.open_paths([LIB["son"]], replace=False, enqueue=True)
        self.assertTrue(run_until(lambda: self.c.item is not None and self.c.item.path == LIB["son"]))
        self.assertTrue(run_until(lambda: self.c.playing), "en pause : la lecture démarre sur l'ajout")

    def test_next_episodes_off(self):
        features.set_enabled("next_episodes", False)
        try:
            self.c.open_paths([LIB["e2"]])
            self.assertTrue(run_until(lambda: self.c.item is not None))
            self.assertEqual(len(self.c.queue), 1)
        finally:
            features.set_enabled("next_episodes", True)

    def test_unreadable_is_skipped(self):
        self.c.open_paths([LIB["fake"], LIB["e1"]])
        self.assertTrue(run_until(lambda: any(e == "error" for e, _ in self.events), 10))
        self.assertTrue(run_until(lambda: self.c.player.path == LIB["e1"], 10))

    def test_resume(self):
        self.c.open_paths([LIB["film"]])
        self.assertTrue(run_until(lambda: self.c.player.duration() > 0))
        self.c.seek_to(40)
        self.assertTrue(run_until(lambda: self.c.player.position() >= 40))
        self.c.stop()
        self.assertGreaterEqual(self.pos.get(LIB["film"]), 40)
        self.events.clear()
        self.c.play_item(self.c.queue.items[0])
        self.assertTrue(run_until(lambda: self.c.player.position() >= 40))
        self.assertTrue(any(e == "resumed" for e, _ in self.events))
        self.c.restart()
        self.assertTrue(run_until(lambda: self.c.player.position() < 10))
        self.assertEqual(self.pos.get(LIB["film"]), 0)

    def test_volume_limits(self):
        self.c.set_volume(140)
        self.assertEqual(settings["volume"], 100)               # sans amplification : 100 au plus
        settings["volume_max"] = 150
        self.c.set_volume(140)
        self.assertEqual(settings["volume"], 140)
        settings["volume_max"] = 100
        self.assertEqual(settings["volume"], 100)               # amplification coupée : retour à 100
        self.c.set_volume(-5)
        self.assertEqual(settings["volume"], 0)

    def test_queue_saved_and_restored(self):
        self.c.open_paths([LIB["serie"]])
        self.assertTrue(run_until(lambda: len(self.c.queue) == 3))
        self.c.play_index(2)
        self.c.save()
        data = Controller.saved_queue(self.c.queue_file)
        self.assertEqual(data["current"], LIB["e10"])
        self.c.clear()
        self.assertTrue(self.c.restore_saved(play=False))
        self.assertEqual(self.c.item.path, LIB["e10"])

    # -- audit 1.0.5 -----------------------------------------------------------------------------
    def test_repeat_one_loops_again(self):
        """« Répéter la vidéo » : la vidéo repart à chaque fin, pas seulement la première."""
        settings["repeat"] = "one"
        self.c.queue.repeat = "one"
        features.set_enabled("next_episodes", False)
        try:
            self.c.open_paths([LIB["e1"]])                       # 3 s
            self.assertTrue(run_until(lambda: self.c.player.duration() > 0))
            loops = {"n": 0, "low": True}

            def watch(e, *a):
                if e == "position":
                    if a[0] < 1.0 and not loops["low"]:
                        loops["n"] += 1
                    loops["low"] = a[0] < 1.0
            self.c.connect(watch)
            self.assertTrue(run_until(lambda: loops["n"] >= 2, 15), loops)
            self.assertTrue(self.c.playing)
        finally:
            features.set_enabled("next_episodes", True)

    def test_nothing_playable_keeps_queue(self):
        """Ouvrir un dossier sans vidéo : la file en cours reste."""
        self.c.open_paths([LIB["e1"], LIB["e10"]])
        self.assertTrue(run_until(lambda: self.c.item is not None))
        empty = os.path.join(TMP, "vide")
        os.makedirs(empty, exist_ok=True)
        got = []
        self.c.open_paths([empty], on_done=got.append)
        self.assertTrue(run_until(lambda: got == [0]))
        self.assertEqual(len(self.c.queue), 2)
        self.assertEqual(self.c.item.path, LIB["e1"])

    def test_error_count_fresh_queue(self):
        """Des fichiers illisibles d'avant ne comptent plus dans la nouvelle file."""
        self.c._errors = 3
        self.c.open_paths([LIB["fake"], LIB["e1"]])
        self.assertTrue(run_until(lambda: self.c.player.path == LIB["e1"], 10))

    def test_unknown_repeat_setting(self):
        settings["repeat"] = "playlist"
        c = Controller(Player(video=False, audio_output="null"), os.path.join(TMP, "q-repeat.json"), self.pos)
        try:
            self.assertEqual(c.queue.repeat, "consecutive")
            c.queue.cycle_repeat()
        finally:
            c.shutdown()

    def test_feature_strict_bool(self):
        settings["features"] = {"resume": "no"}
        self.assertTrue(features.enabled("resume"))              # valeur par défaut, pas bool("no")
        settings["features"] = {"resume": False}
        self.assertFalse(features.enabled("resume"))
        settings["features"] = {}

    def test_non_utf8_name(self):
        """Nom non UTF-8 (clé FAT, vieux partage) : lu, et la file s'enregistre encore."""
        d = os.path.join(TMP, "nonutf8")
        os.makedirs(d, exist_ok=True)
        bad = os.path.join(os.fsencode(d), b"caf\xe9.mp4")
        shutil.copy(LIB["e1"], bad)
        path = os.fsdecode(bad)
        self.c.open_paths([path])
        self.assertTrue(run_until(lambda: self.c.player.duration() > 0, 10))
        self.assertFalse(any(e == "error" for e, _ in self.events))
        self.c.save()
        data = Controller.saved_queue(self.c.queue_file)
        self.assertEqual(data["current"], path)

    def test_latest_open_wins(self):
        """Une ouverture plus ancienne qui finit après ne remplace pas la file de la plus récente."""
        import threading as th
        real = media.expand
        gate = th.Event()

        def slow(paths, titles=None):
            if paths == [LIB["serie"]]:
                gate.wait(5)
            return real(paths, titles)
        media.expand = slow
        try:
            self.c.open_paths([LIB["serie"]])                   # lente
            features.set_enabled("next_episodes", False)
            self.c.open_paths([LIB["film"]])                    # rapide, plus récente
            self.assertTrue(run_until(lambda: self.c.item is not None and self.c.item.path == LIB["film"]))
            gate.set()
            self.assertTrue(run_until(lambda: self.c.loading == 0, 5))
            run_until(lambda: False, 0.3)
            self.assertEqual([i.path for i in self.c.queue.items], [LIB["film"]])
        finally:
            media.expand = real
            gate.set()
            features.set_enabled("next_episodes", True)

    def test_stale_end_file_ignored(self):
        self.c.open_paths([LIB["e1"]])
        self.assertTrue(run_until(lambda: self.c.player.duration() > 0))
        self.events.clear()
        self.c._on_player("end-file", (4, -13, (self.c.player.entry_id or 0) + 99))   # fichier d'avant
        self.assertFalse(any(e == "error" for e, _ in self.events))
        self.assertIsNotNone(self.c.player.path)

    def test_open_thread_error(self):
        """Une erreur dans la lecture de la liste n'est pas muette : on_done(0), plus rien en cours."""
        real = media.expand
        media.expand = lambda *a, **k: (_ for _ in ()).throw(ValueError("embedded null byte"))
        got = []
        try:
            self.c.open_paths(["/x.m3u"], on_done=got.append)
            self.assertTrue(run_until(lambda: got == [0], 5))
            self.assertEqual(self.c.loading, 0)
        finally:
            media.expand = real


class HuntTest(unittest.TestCase):
    """Chasse de décembre 2026 : chacun échoue sur l'ancien code."""

    def setUp(self):
        settings.data.clear()
        self.d = tempfile.mkdtemp(dir=TMP)
        self.pos = positions.Positions(os.path.join(self.d, "pos.json"))
        self.c = Controller(Player(video=False, audio_output="null"), os.path.join(self.d, "q.json"), self.pos)

    def tearDown(self):
        self.c.shutdown()

    def test_quick_next_keeps_resume(self):
        """« Suivant » deux fois de suite : la vidéo du milieu prenait la durée (ou la position) de la précédente ;
        plus courte que sa position de reprise, elle était notée VUE et sa reprise perdue."""
        a = testmedia.long_video(os.path.join(self.d, "a.mkv"), 100)
        b = testmedia.long_video(os.path.join(self.d, "b.mkv"), 300)
        c3 = testmedia.long_video(os.path.join(self.d, "c.mkv"), 100)
        self.pos.remember(b, 150, 300)
        self.c.open_paths([a, b, c3])
        self.assertTrue(run_until(lambda: self.c.duration() > 99))
        self.c.next()
        self.c.next()
        self.assertTrue(run_until(lambda: self.c.duration() > 99 and not getattr(self.c.player, "loading", False)))
        self.assertEqual(self.pos.get(b), 150)
        self.assertFalse(self.pos.entry(positions.key_for(b)).get("seen"))

    def test_old_file_properties_ignored(self):
        """Propriétés de l'ancien fichier encore en file au moment du changement."""
        self.c.open_paths([LIB["film"], LIB["e2"]])
        self.assertTrue(run_until(lambda: self.c.duration() > 80))
        film = self.c.item
        self.c.next()
        item = self.c.item
        self.assertIsNot(item, film)
        for name, value in (("time-pos", 85.0), ("duration", 90.0), ("eof-reached", True)):
            self.c.player._post(name, value)
        self.c.player._flush()
        self.assertEqual((self.c.position(), self.c.duration()), (0.0, 0.0))
        self.assertIs(self.c.item, item)                          # pas « finie » : pas sautée
        self.assertEqual(self.pos.entry(positions.key_for(item.path)), {})

    def test_seek_while_opening(self):
        """« Depuis le début » (ou → deux fois) avant que mpv ait ouvert le fichier : le saut était perdu."""
        for jump, low, high in ((lambda: self.c.seek_to(0), 0, 5), (lambda: self.c.seek(20), 60, 66)):
            self.pos.remember(LIB["film"], 40, 90)
            self.c.open_paths([LIB["film"]])
            self.assertTrue(run_until(lambda: self.c.item is not None and self.c.player.path is not None))
            self.c.play_item(self.c.item)
            jump()
            self.assertTrue(run_until(lambda: self.c.duration() > 80))
            run_until(lambda: False, 1)
            real = self.c.player.mpv.time_pos
            self.assertTrue(low <= real <= high, real)
            self.c.stop()

    def test_remove_current_while_stopped(self):
        self.c.open_paths([LIB["film"], LIB["e2"]])
        self.assertTrue(run_until(lambda: self.c.playing and not getattr(self.c.player, "loading", False)))
        self.c.stop()
        run_until(lambda: False, 0.3)
        self.c.remove([self.c.item])
        self.assertIsNone(self.c.player.path)                     # accueil : rien ne se lance

    def test_enqueue_already_there(self):
        self.c.open_paths([LIB["film"], LIB["e2"]])
        self.assertTrue(run_until(lambda: self.c.playing and not getattr(self.c.player, "loading", False)))
        self.c.stop()
        got = []
        self.c.open_paths([LIB["e2"]], replace=False, enqueue=True, on_done=got.append)
        self.assertTrue(run_until(lambda: got and self.c.playing))
        self.assertEqual((got, self.c.item.path, len(self.c.queue)), ([1], LIB["e2"], 2))

    def test_shuffled_order_survives_missing_file(self):
        from nausicaa.backend import playqueue
        items = []
        for n in "abcdef":
            open(os.path.join(self.d, n + ".mkv"), "w").close()
            items.append(Item(os.path.join(self.d, n + ".mkv")))
        q = PlayQueue()
        q.add(items)
        q.items = [items[i] for i in (4, 0, 3, 5, 1, 2)]
        q.shuffled, q.pos = True, 0
        q.save(0, self.c.queue_file)
        os.remove(items[3].path)
        data = playqueue.load_saved(self.c.queue_file)
        r = PlayQueue()
        playqueue.restore(r, data, [Item(p) for p in data["songs"]])
        self.assertEqual("".join(os.path.basename(i.path)[0] for i in r.items), "eafbc")

    def test_non_utf8_folder_in_settings(self):
        path = os.path.join(self.d, "settings.json")
        s = Settings(path)
        s["library_dirs"] = ["/x/caf\udce9"]
        self.assertEqual(Settings(path)["library_dirs"], ["/x/caf\udce9"])

    def test_xspf_non_utf8(self):
        out = playlists.save([Item("/x/caf\udce9.mkv", "Caf\udce9")], os.path.join(self.d, "l.xspf"))
        self.assertEqual([e.location for e in playlists.parse(out)], ["/x/caf\udce9.mkv"])

    def test_mark_finished(self):
        """Générique long passé : l'épisode est vu, pas « commencé »."""
        a = testmedia.long_video(os.path.join(self.d, "a.mkv"), 600)
        self.c.open_paths([a])
        self.assertTrue(run_until(lambda: self.c.duration() > 599))
        self.c.seek_to(400)
        self.assertTrue(run_until(lambda: self.c.position() > 399))
        self.c.mark_finished()
        self.c.stop()
        self.assertTrue(self.pos.entry(positions.key_for(a)).get("seen"))
        self.assertEqual(self.pos.get(a), 0)


class NextEpisodePlaysTest(unittest.TestCase):
    """Fin d'une vidéo → la suivante JOUE. mpv (keep-open) se met en pause à la fin ; remis en lecture puis
    « loadfile », il repassait parfois sur la fin de l'ancien fichier et se remettait en pause : l'épisode
    suivant attendait « Lecture » (vu chez Tof). Sans piste son (aid=no), ça arrivait à chaque fois."""

    def test_chain_keeps_playing(self):
        settings.data.clear()
        c = Controller(Player(video=False, audio_output="null", aid="no"), os.path.join(TMP, "q-chain.json"),
                       positions.Positions(os.path.join(TMP, "pos-chain.json")))
        try:
            c.open_paths([LIB["e1"]])                      # 3 s, puis Épisode 2
            self.assertTrue(run_until(lambda: os.path.basename(c.player.path or "") == "Épisode 2.mp4", 12))
            self.assertTrue(run_until(lambda: c.player.position() > 1.0, 6),
                            "l'épisode suivant est resté en pause")
            self.assertFalse(c.player.paused)
        finally:
            c.shutdown()


class SubtitleStyleTest(unittest.TestCase):
    """Taille et couleur des sous-titres (Préférences → Sous-titres) : au démarrage et en direct."""

    def test_values_checked(self):
        self.assertEqual(sub_scale(150), 1.5)
        self.assertEqual(sub_scale("x"), 1.0)
        self.assertEqual(sub_scale(1000), 3.0)
        self.assertEqual(sub_color("#ffff00"), "#FFFF00")
        self.assertEqual(sub_color("jaune"), "#FFFFFF")
        self.assertEqual(sub_color(None), "#FFFFFF")

    def test_startup_and_live(self):
        settings.data.clear()
        settings.data.update({"sub_scale": 150, "sub_color": "#FFFF00"})
        opts = Controller._mpv_options()
        self.assertEqual((opts["sub_scale"], opts["sub_color"]), (1.5, "#FFFF00"))
        c = Controller(Player(video=False, audio_output="null", sub_scale=opts["sub_scale"],
                              sub_color=opts["sub_color"]),
                       os.path.join(TMP, "q-subs.json"), positions.Positions(os.path.join(TMP, "pos-subs.json")))
        try:
            self.assertAlmostEqual(c.player.mpv.sub_scale, 1.5, places=3)
            settings["sub_scale"] = 200
            settings["sub_color"] = "#80FFFF"
            self.assertAlmostEqual(c.player.mpv.sub_scale, 2.0, places=3)
            self.assertEqual(c.player.mpv.sub_color.upper(), "#FF80FFFF")     # mpv l'écrit #AARRGGBB
        finally:
            c.shutdown()
            settings.data.clear()


class TagTitleTest(unittest.TestCase):
    """Titre enregistré dans le fichier : affiché s'il a du sens, sinon le nom du fichier."""

    def test_filter(self):
        path = "/v/Brigade.anonyme.S02E04.FiNAL.VOF.1080p.WEB.H264-PiCKLES.mkv"
        good = "Brigade anonyme - S02E04 - Carmen"
        self.assertEqual(media.tag_title({"title": good}, path), good)
        self.assertEqual(media.tag_title({"TITLE": "  Le   Film  "}, path), "Le Film")
        for junk in ("", "x", "www.monsite.com", "Encoded by Toto", "[tracker.to] Brigade",
                     "Brigade.anonyme.S02E04.FiNAL.VOF.1080p.WEB.H264-PiCKLES",
                     "Brigade.anonyme.S02E04.FiNAL.VOF.1080p.WEB.H264-PiCKLES.mkv", "film.avi",
                     "https://exemple.org/x"):
            self.assertEqual(media.tag_title({"title": junk}, path), "", junk)
        self.assertEqual(media.tag_title(None, path), "")
        self.assertEqual(media.tag_title({"title": 3}, path), "")

    def test_display(self):
        settings.data.clear()
        item = Item("/v/brigade.s02e04.mkv", tag_title="Brigade anonyme - S02E04 - Carmen")
        self.assertEqual(item.display_title, "Brigade anonyme - S02E04 - Carmen")
        features.set_enabled("file_titles", False)
        try:
            self.assertEqual(item.display_title, "brigade.s02e04")
        finally:
            features.set_enabled("file_titles", True)
        self.assertEqual(Item("/v/a.mkv", "De la liste", tag_title="Du fichier").display_title, "De la liste")

    def test_controller_reads_title(self):
        settings.data.clear()
        path = testmedia.video(os.path.join(TMP, "titres", "brigade.s02e04.mkv"), 2, title="Brigade - S02E04 - Carmen")
        c = Controller(Player(video=False, audio_output="null"), os.path.join(TMP, "q-titre.json"),
                       positions.Positions(os.path.join(TMP, "pos-titre.json")))
        events = []
        c.connect(lambda e, *a: events.append(e))
        try:
            c.open_paths([path])
            self.assertTrue(run_until(lambda: c.item is not None and c.item.tag_title))
            self.assertEqual(c.item.display_title, "Brigade - S02E04 - Carmen")
            self.assertIn("title", events)
        finally:
            c.shutdown()


class PlaylistAuditTest(unittest.TestCase):
    def test_utf16(self):
        d = os.path.join(TMP, "pl-u16")
        os.makedirs(d, exist_ok=True)
        out = os.path.join(d, "windows.m3u")
        with open(out, "wb") as fh:
            fh.write("#EXTM3U\r\nÉté.mkv\r\n".encode("utf-16"))
        self.assertEqual([os.path.basename(e.location) for e in playlists.parse(out)], ["Été.mkv"])

    def test_hash_name_survives(self):
        d = os.path.join(TMP, "pl-hash")
        os.makedirs(d, exist_ok=True)
        a, b = os.path.join(d, "#1 Pilot.mkv"), os.path.join(d, "A.mp4")
        out = os.path.join(d, "liste.m3u")
        out = playlists.save([Item(a), Item(b)], out)
        self.assertEqual([e.location for e in playlists.parse(out)], [a, b])

    def test_mixed_encoding(self):
        d = os.path.join(TMP, "pl-mixed")
        os.makedirs(d, exist_ok=True)
        out = os.path.join(d, "mixte.m3u8")
        with open(out, "wb") as fh:
            fh.write("Été.mkv\n".encode("utf-8") + "Hiver é.mkv\n".encode("latin-1"))
        self.assertEqual([os.path.basename(e.location) for e in playlists.parse(out)], ["Été.mkv", "Hiver é.mkv"])


if __name__ == "__main__":
    unittest.main()
