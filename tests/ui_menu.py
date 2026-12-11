#!/usr/bin/env python3
"""Menu du clic droit sur l'image, avec de vrais clics (xdotool) sous openbox.

    xvfb-run -a -s "-screen 0 1280x800x24" python3.12 tests/ui_menu.py   # doit finir par « Aucune erreur. »

Vu chez Tof : après un choix dans le menu de l'image (« Piste audio », « Sous-titres »… : un sous-menu), plus
aucune touche ne répondait et le clic gauche sur l'image ne prenait pas, jusqu'à un clic droit. GTK 4.14 envoyait
touches et boutons au menu caché (common.settle_after_menu). Chaque cas, dans son propre processus : clic droit,
sous-menu, entrée ; puis Espace doit mettre en pause, et un clic gauche (souris déplacée vers le milieu de l'image,
comme une vraie main) relancer la lecture. Espace échoue sur l'ancien code (le clic aussi, souris immobile ou
presque : il partait au menu caché).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CASES = [("audio", "Piste audio", "eng|fre"), ("speed", "Vitesse", "× 1,5|Normale"), ("subs", "Sous-titres", "Aucun")]
ROUNDS = int(os.environ.get("NAUSICAA_MENU_ROUNDS", "5"))              # vu chez Tof : à force de recommencer, le clavier finissait par se perdre


def one(submenu: str, entry: str) -> list:
    entries = entry.split("|")
    tmp = tempfile.mkdtemp(prefix="nausicaa-menu-")
    os.environ["HOME"] = os.path.join(tmp, "home")
    for var, sub in (("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                     ("XDG_CACHE_HOME", ".cache")):
        os.environ[var] = os.path.join(tmp, "home", sub)
    os.environ["NAUSICAA_AO"] = "null"
    os.environ["LANGUAGE"] = "fr"
    os.makedirs(os.environ["HOME"])
    sys.path.insert(0, os.path.dirname(HERE))
    sys.path.insert(0, HERE)
    import media
    vid = media.video(os.path.join(tmp, "v.mkv"), 30, audio_tracks=2)
    wm = subprocess.Popen(["openbox", "--sm-disable"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.5)
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11, GLib, Gtk
    from nausicaa.app import NausicaaApp
    from nausicaa.i18n import tr

    app = NausicaaApp()
    errors = []
    state = {}

    def xdo(*args):
        subprocess.run(["xdotool", *args], check=True, timeout=10)

    def screen_pos(widget):
        """Centre d'un widget à l'écran (fenêtre ou menu : chacun sa surface X)."""
        native = widget.get_native()
        _ok, b = widget.compute_bounds(native)
        xid = GdkX11.X11Surface.get_xid(native.get_surface())
        out = subprocess.run(["xdotool", "getwindowgeometry", "--shell", str(xid)], capture_output=True,
                             text=True).stdout
        geo = dict(line.split("=") for line in out.split())
        sx, sy = native.get_surface_transform()
        return int(int(geo["X"]) + sx + b.get_x() + b.get_width() / 2), \
            int(int(geo["Y"]) + sy + b.get_y() + b.get_height() / 2)

    def label(root, text):
        stack = [root]
        while stack:
            w = stack.pop()
            if isinstance(w, Gtk.Label) and w.get_label() == text and w.is_drawable():
                return w
            c = w.get_first_child()
            while c is not None:
                stack.append(c)
                c = c.get_next_sibling()
        return None

    def click_label(pop, text):
        lab = label(pop, text)
        if lab is None:
            errors.append(f"entrée « {text} » introuvable dans le menu")
            return False
        x, y = screen_pos(lab)
        xdo("mousemove", str(x), str(y))
        xdo("click", "1")
        return True

    def steps():
        win = app.get_active_window()
        win.open_paths([vid])
        yield 2500
        pic = win.picture
        cx, cy = screen_pos(pic)
        xdo("mousemove", str(cx), str(cy))
        yield 300
        for rnd in range(ROUNDS):
            xdo("mousemove", str(cx), str(cy))
            yield 300
            xdo("click", "3")
            yield 600
            pop = getattr(pic, "_nausicaa_popover", None)
            if pop is None or not pop.get_visible():
                errors.append(f"tour {rnd + 1} : le clic droit n'ouvre pas le menu")
                return
            before = win.c.playing
            if not click_label(pop, tr(submenu)):
                return
            yield 600
            if win.c.playing != before:
                errors.append(f"tour {rnd + 1} : le clic sur « {tr(submenu)} » a aussi mis en pause / relancé")
            before = win.c.playing
            if not click_label(pop, entries[rnd % len(entries)]):
                return
            yield 800
            if win.c.playing != before:
                errors.append(f"tour {rnd + 1} : le clic sur l'entrée du menu a aussi mis en pause / relancé")
            if pop.get_visible():
                errors.append(f"tour {rnd + 1} : le menu reste ouvert après le choix")
            focus = win.get_focus()
            if focus is not None and (focus is pop or focus.is_ancestor(pop)):
                errors.append(f"tour {rnd + 1} : focus resté dans le menu caché ({type(focus).__name__})")
            playing = win.c.playing
            xdo("key", "space")
            yield 800
            if win.c.playing == playing:
                errors.append(f"tour {rnd + 1} : Espace sans effet après le menu")
            # souris ramenée au milieu de l'image en plusieurs pas, comme une vraie main
            out = subprocess.run(["xdotool", "getmouselocation", "--shell"], capture_output=True,
                                 text=True).stdout
            here = dict(line.split("=") for line in out.split())
            mx, my = int(here["X"]), int(here["Y"])
            for i in range(1, 9):
                xdo("mousemove", str(mx + (cx - mx) * i // 8), str(my + (cy - my) * i // 8))
                yield 30
            yield 300
            playing = win.c.playing
            xdo("click", "1")
            yield 900
            if win.c.playing == playing:
                errors.append(f"tour {rnd + 1} : clic gauche sur l'image sans effet après le menu")
            if errors:
                return

    def go(_app, _win):
        if state.get("started"):
            return
        state["started"] = True
        gen = steps()

        def tick():
            try:
                delay = next(gen)
            except StopIteration:
                app._quit()
                return False
            except Exception as exc:          # noqa: BLE001 — remonté comme une erreur du test
                errors.append(repr(exc))
                app._quit()
                return False
            GLib.timeout_add(delay, tick)
            return False
        GLib.timeout_add(1500, tick)

    app.connect("window-added", go)
    app.run(["nausicaa"])
    wm.terminate()
    shutil.rmtree(tmp, ignore_errors=True)
    return errors


if __name__ == "__main__":
    if len(sys.argv) == 3:                                       # un cas, dans son propre processus
        errs = one(sys.argv[1], sys.argv[2])
        for e in errs:
            print("  " + e)
        sys.exit(1 if errs else 0)
    if not (os.environ.get("DISPLAY") and shutil.which("xdotool") and shutil.which("openbox")):
        print("(pas de DISPLAY, xdotool ou openbox : test sauté)")
        sys.exit(0)
    failed = []
    for name, submenu, entry in CASES:
        r = subprocess.run([sys.executable, os.path.abspath(__file__), submenu, entry], capture_output=True,
                           text=True, timeout=90)
        msgs = [line for line in r.stdout.splitlines() if line.startswith("  ")]
        print(("✓ " if r.returncode == 0 else "✗ ") + f"menu de l'image → {submenu} → {entry} ({ROUNDS} fois)")
        for m in msgs:
            print(m)
        if r.returncode != 0:
            failed.append(name)
    print("\nÉCHEC : " + ", ".join(failed) if failed else "\nAucune erreur.")
    sys.exit(1 if failed else 0)
