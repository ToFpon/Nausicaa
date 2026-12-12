"""Point d'entrée de l'application Nausicaa."""

from __future__ import annotations

import os
import signal
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, VERSION  # noqa: E402
from .i18n import tr  # noqa: E402

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


class NausicaaApp(Adw.Application):
    """Instance unique : « nausicaa vidéo.mkv » lancé une seconde fois l'envoie à la première
    (la file est remplacée, comme un double-clic dans le gestionnaire de fichiers)."""

    def __init__(self, queue_file: str = ""):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN)
        GLib.set_application_name(APP_NAME)
        self.add_main_option("version", ord("v"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             tr("Afficher la version"), None)
        self.add_main_option("enqueue", ord("e"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             tr("Ajouter à la file au lieu de la remplacer"), None)
        self._queue_file = queue_file
        self.controller = None
        self.window = None
        self._inhibit = 0
        self._ytdl_busy = False
        self.ytdl_listeners: list = []      # cb() : copie de yt-dlp installée / mise à jour (Préférences)

    def do_startup(self):
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_path(os.path.join(DATA_DIR, "base.css"))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        pip_css = Gtk.CssProvider()                 # au-dessus du gtk.css de l'utilisateur (data/pip.css)
        pip_css.load_from_path(os.path.join(DATA_DIR, "pip.css"))
        Gtk.StyleContext.add_provider_for_display(display, pip_css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        icons = os.path.join(DATA_DIR, "icons")
        if os.path.isdir(icons):
            Gtk.IconTheme.get_for_display(display).add_search_path(icons)
        from .ui.preferences import apply_theme
        apply_theme()
        from .backend.controller import Controller
        self.controller = Controller(queue_file=self._queue_file)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: (self._quit(), False)[1])
        for name, cb, accels in (("preferences", self._prefs, ["<Control>comma"]),
                                 ("about", self._about, []),
                                 ("quit", self._quit, ["<Control>q"])):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, cb=cb: cb())
            self.add_action(a)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)
        self.mpris = None
        self._sync_mpris()
        from .settings import settings
        settings.connect(self._on_setting)
        GLib.timeout_add_seconds(30, lambda: (self._ytdl_weekly(), False)[1])

    # -- MPRIS : panneau de GNOME, touches multimédia, casque Bluetooth --------------------------
    def _sync_mpris(self):
        from . import features
        on = features.enabled("mpris") and self.get_dbus_connection() is not None
        if on and self.mpris is None:
            from .backend.mpris import Mpris
            self.mpris = Mpris(self.controller, self.present, self._quit, self._mpris_fullscreen)
            self.mpris.start()
        elif not on and self.mpris is not None:
            self.mpris.stop()
            self.mpris = None

    def _mpris_fullscreen(self, value):
        """value None : lire l'état ; sinon passer en plein écran ou en sortir."""
        win = self.window
        if value is None:
            return win is not None and win.is_fullscreen()
        if win is not None:
            # par toggle_fullscreen : depuis l'image dans l'image, il faut d'abord en sortir (sinon plein
            # écran sans décoration, en-tête et commandes cachés)
            GLib.idle_add(lambda: (value != win.is_fullscreen() and win.toggle_fullscreen(), False)[1])
        return value

    def _on_setting(self, key, _value):
        if key == "features":
            self._sync_mpris()

    def do_shutdown(self):
        if self.mpris is not None:
            self.mpris.stop()
            self.mpris = None
        self._close_window()
        if self.controller is not None:
            self.controller.shutdown()          # contexte de rendu déjà libéré : mpv peut s'arrêter
        Adw.Application.do_shutdown(self)

    # -- fenêtre --------------------------------------------------------------------------------
    def _main_window(self):
        if self.window is None:
            from .ui.window import MainWindow
            self.window = MainWindow(self)
            self.window.connect("close-request", self._on_close_request)
        return self.window

    def _on_close_request(self, win):
        # une seule fenêtre : la fermer, c'est quitter (le lecteur s'arrête avec elle)
        GLib.idle_add(lambda: (self._quit(), False)[1])
        return False

    def present(self):
        win = self._main_window()
        win.present()

    def do_activate(self):
        self.present()

    def do_open(self, files, n, hint):
        paths = [f.get_path() or f.get_uri() for f in files]
        if paths:                                # avant present : la fenêtre ne montre pas l'accueil
            self._main_window().open_paths([p for p in paths if p])
        self.present()

    def do_command_line(self, cmd):
        opts = cmd.get_options_dict().end().unpack()
        if opts.get("version"):
            cmd.print_literal(f"{APP_NAME} {VERSION}\n")
            return 0
        cwd = cmd.get_cwd() or os.path.expanduser("~")
        paths = []
        for a in cmd.get_arguments()[1:]:
            f = Gio.File.new_for_commandline_arg_and_cwd(a, cwd)
            paths.append(f.get_path() or f.get_uri())
        if opts.get("enqueue"):
            # « Ajouter à la file de Nausicaa » (Odysseus) : au bout de la file, sans couper la vidéo en cours ; la
            # fenêtre n'est montrée que si Nausicaa vient de démarrer (une vidéo en plein écran reste devant)
            fresh = self.window is None
            if paths:
                self._main_window().open_paths(paths, replace=False, enqueue=True)
            if fresh:
                self.present()
            return 0
        if paths:
            self._main_window().open_paths(paths)
        self.present()
        return 0

    def _close_window(self):
        win, self.window = self.window, None
        if win is not None:
            win.teardown()
            if self.controller is not None:
                self.controller.stop()          # avant la fenêtre : sinon mpv voit sa sortie vidéo disparaître
            # la fenêtre (et son contexte de rendu de mpv) part AVANT l'arrêt de mpv, sinon mpv avorte
            win.destroy()
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)

    def _quit(self):
        from .settings import settings
        if self.window is not None and self.window.pip:          # quitté en image dans l'image
            self.window.remember_pip()
            settings["window_width"], settings["window_height"] = self.window._pip_saved[:2]
        elif self.window is not None and not self.window.is_fullscreen() and not self.window.is_maximized():
            settings["window_width"] = self.window.get_width()
            settings["window_height"] = self.window.get_height()
        self.sync_inhibit(False)
        self._close_window()
        self.quit()

    # -- veille ---------------------------------------------------------------------------------
    def sync_inhibit(self, playing: bool):
        """Pendant la lecture : ni économiseur d'écran, ni mise en veille."""
        if playing and not self._inhibit and self.window is not None:
            self._inhibit = self.inhibit(self.window, Gtk.ApplicationInhibitFlags.IDLE
                                         | Gtk.ApplicationInhibitFlags.SUSPEND, tr("Lecture d'une vidéo"))
        elif not playing and self._inhibit:
            self.uninhibit(self._inhibit)
            self._inhibit = 0

    # -- yt-dlp de Nausicaa (YouTube et sites de vidéos ; backend/updater.py) ----------------------
    def install_ytdlp(self, done=None, progress=None) -> bool:
        """Installe / met à jour la copie de yt-dlp de Nausicaa (et deno s'il manque un moteur JavaScript), dans un
        fil. `progress(quoi, fraction)` et `done(résultat, erreur)` : appelés dans le fil principal."""
        if self._ytdl_busy:
            return False
        self._ytdl_busy = True
        import threading
        from .backend import updater

        def report(what, frac):
            if progress is not None:
                GLib.idle_add(lambda: (progress(what, frac), False)[1])

        def finished(res, err):
            self._ytdl_busy = False
            if err is None:
                from .settings import settings
                import time
                settings["ytdl_last_check"] = time.time()
                if self.controller is not None:
                    self.controller.apply_ytdl()            # servi tout de suite, sans redémarrer
                for cb in list(self.ytdl_listeners):        # Préférences : nouvelle version affichée
                    cb()
            if done is not None:
                done(res, err)
            return False

        def work():
            try:
                res = updater.install_all(report)
                GLib.idle_add(finished, res, None)
            except Exception as e:                          # réseau, empreinte, disque : dit à l'utilisateur
                GLib.idle_add(finished, None, e)
        threading.Thread(target=work, daemon=True, name="nausicaa-ytdlp").start()
        return True

    @property
    def ytdl_busy(self) -> bool:
        return self._ytdl_busy

    def _ytdl_weekly(self):
        """Une fois par semaine, NOTRE copie seulement (celle de Phémios est tenue par Phémios, celle du système
        n'est jamais touchée) : nouvelle version publiée → téléchargée, sans rien dire."""
        import threading
        import time
        from .backend import updater, ytdl
        from .settings import settings
        if ytdl.source() != "own" or self._ytdl_busy:
            return
        if time.time() - float(settings["ytdl_last_check"] or 0) < 7 * 86400:
            return

        def work():
            try:
                newer = updater.latest_tag() != (ytdl.version() or "")
            except Exception:                               # pas de réseau : on réessaiera au prochain lancement
                return
            GLib.idle_add(lambda: (self.install_ytdlp() if newer else
                                   settings.__setitem__("ytdl_last_check", time.time()), False)[1])
        threading.Thread(target=work, daemon=True, name="nausicaa-ytdlp-check").start()

    # -- fenêtres annexes ------------------------------------------------------------------------
    def _prefs(self):
        from .ui.preferences import PreferencesWindow
        d = PreferencesWindow()
        d.set_transient_for(self.window)
        d.present()

    def _about(self):
        about = Adw.AboutWindow(transient_for=self.window, modal=True,
                                application_name=APP_NAME, application_icon=APP_ID, version=VERSION,
                                developer_name="Tof",
                                comments=tr("Un petit lecteur vidéo pour GNOME, qui lit vos vidéos et rien "
                                            "d'autre."),
                                website="https://github.com/ToFpon/Nausicaa",
                                issue_url="https://github.com/ToFpon/Nausicaa/issues",
                                license_type=Gtk.License.GPL_3_0)
        about.add_credit_section(tr("Inspiré de"), ["Celluloid https://celluloid-player.github.io", "VLC"])
        about.add_acknowledgement_section(tr("Moteurs"), ["mpv https://mpv.io", "python-mpv"])
        # « Nom adresse » : libadwaita en fait un lien
        about.add_acknowledgement_section(tr("Affiches"), ["TMDB https://www.themoviedb.org"])
        about.add_acknowledgement_section(tr("Remerciements"),
                                          ["Ponce De Leon https://forum.zorin.com/u/Ponce-De-Leon"])
        about.add_legal_section("TMDB", None, Gtk.License.CUSTOM,
                                tr("Affiches (en option) : ce produit utilise l'API de TMDB mais n'est ni approuvé "
                                   "ni certifié par TMDB. https://www.themoviedb.org"))
        about.present()


def _process_name(name: str):
    """Nom du processus pour le noyau : « nausicaa » dans le Moniteur système, ps, killall."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(15, ctypes.c_char_p(name.encode()[:15]), 0, 0, 0)     # 15 = PR_SET_NAME
    except (OSError, AttributeError):
        pass


def main(argv=None) -> int:
    _process_name("nausicaa")
    import faulthandler
    faulthandler.enable(all_threads=True)
    GLib.set_prgname(APP_ID)
    app = NausicaaApp()
    return app.run(argv if argv is not None else sys.argv)
