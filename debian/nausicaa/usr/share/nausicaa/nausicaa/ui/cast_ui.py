"""Bouton « Caster » de la barre de commandes : appareils du réseau, avertissement si le format risque de ne pas
passer sur la TV (choix de Tof : prévenir, pas convertir), connexion dans un fil."""

from __future__ import annotations

import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .. import features  # noqa: E402
from ..backend import cast as cast_mod  # noqa: E402
from ..i18n import tr  # noqa: E402
from ..settings import settings  # noqa: E402
from .common import alert, shown, toast  # noqa: E402

# remplaçables par les tests (faux appareils)
discover = cast_mod.discover
make_session = cast_mod.CastSession
RESCAN_AFTER = 60.0

CODEC_NAMES = {"ac3": "Dolby Digital (AC3)", "eac3": "Dolby Digital Plus (E-AC3)", "dts": "DTS",
               "truehd": "Dolby TrueHD", "mpeg4": "MPEG-4 Part 2 (DivX, Xvid)", "mpeg2video": "MPEG-2",
               "msmpeg4v3": "DivX 3", "wmv3": "WMV", "vc1": "VC-1", "wmav2": "WMA", "mp2": "MP2"}


def risk_text(risks: list[tuple[str, str]]) -> str:
    lines = []
    for kind, codec in risks:
        name = CODEC_NAMES.get(codec, codec.upper())
        lines.append(tr("Son {0}").format(name) if kind == "audio" else tr("Image {0}").format(name))
    return "\n".join("• " + line for line in lines)


def trusted() -> list[str]:
    return [k for k in settings["cast_trusted"] if isinstance(k, str)]


class CastButton(Gtk.MenuButton):
    def __init__(self, window):
        super().__init__(icon_name="video-display-symbolic", tooltip_text=tr("Caster vers une TV"),
                         valign=Gtk.Align.CENTER)
        self.add_css_class("flat")
        self.window = window
        self.devices: list = []
        self._scanned_at = 0.0
        self._scanning = False
        self._connecting = False

        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6, margin_bottom=6,
                      margin_start=6, margin_end=6, width_request=280)
        title = Gtk.Label(label=tr("Caster vers"), xalign=0)
        title.add_css_class("heading")
        box.append(title)
        self.status = Gtk.Box(spacing=8)
        self.spinner = Gtk.Spinner()
        self.status.append(self.spinner)
        self.status_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        self.status_label.add_css_class("dim-label")
        self.status.append(self.status_label)
        box.append(self.status)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        self.list.connect("row-activated", self._on_row)
        box.append(self.list)
        buttons = Gtk.Box(spacing=6, homogeneous=True)
        self.rescan_button = Gtk.Button(label=tr("Rechercher"))
        self.rescan_button.connect("clicked", lambda *_: self.scan(force=True))
        buttons.append(self.rescan_button)
        self.stop_button = Gtk.Button(label=tr("Arrêter de caster"))
        self.stop_button.add_css_class("destructive-action")
        self.stop_button.connect("clicked", self._on_stop)
        buttons.append(self.stop_button)
        box.append(buttons)
        pop.set_child(box)
        pop.connect("show", lambda *_: self._on_show())
        self.set_popover(pop)
        self.sync()

    # -- état ---------------------------------------------------------------------------------
    def sync(self):
        c = self.window.c
        self.set_visible(features.enabled("cast") and cast_mod.available())
        casting = c.cast is not None
        self.stop_button.set_visible(casting)
        if casting:
            self.add_css_class("accent")
            self.set_tooltip_text(tr("Lecture sur « {0} »").format(c.cast_name))
        else:
            self.remove_css_class("accent")
            self.set_tooltip_text(tr("Caster vers une TV"))
        self._fill()

    def _on_show(self):
        self.sync()
        if time.monotonic() - self._scanned_at > RESCAN_AFTER:
            self.scan()

    def scan(self, force: bool = False):
        if self._scanning:
            return
        self._scanning = True
        self._fill()

        def work():
            try:
                found = discover()
                err = ""
            except Exception as e:                  # noqa: BLE001 — réseau, zeroconf
                found, err = [], str(e)
            GLib.idle_add(self._scanned, found, err)
        threading.Thread(target=work, daemon=True).start()

    def _scanned(self, found, err):
        self._scanning = False
        self._scanned_at = time.monotonic()
        self.devices = found
        self._error = err
        self._fill()
        return False

    def _fill(self):
        child = self.list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        current = self.window.c.cast_name
        for dev in self.devices:
            row = Adw.ActionRow(title=dev.name, subtitle=dev.model or dev.host, activatable=True)
            row.set_use_markup(False)
            row.add_prefix(Gtk.Image(icon_name="video-display-symbolic"))
            if dev.name == current:
                row.add_suffix(Gtk.Image(icon_name="object-select-symbolic"))
            row._device = dev
            self.list.append(row)
        self.list.set_visible(bool(self.devices))
        self.spinner.set_spinning(self._scanning or self._connecting)
        self.spinner.set_visible(self._scanning or self._connecting)
        if self._connecting:
            text = tr("Connexion…")
        elif self._scanning:
            text = tr("Recherche des appareils…")
        elif getattr(self, "_error", ""):
            text = tr("Recherche impossible : {0}").format(self._error)
        elif not self.devices:
            text = tr("Aucun appareil trouvé. La TV doit être allumée et sur le même réseau.")
        else:
            text = ""
        self.status_label.set_label(text)
        self.status.set_visible(bool(text))
        self.rescan_button.set_sensitive(not self._scanning)

    # -- actions ------------------------------------------------------------------------------
    def _on_row(self, _list, row):
        dev = getattr(row, "_device", None)
        if dev is not None:
            self.get_popover().popdown()
            self.cast_to(dev)

    def _on_stop(self, *_):
        self.get_popover().popdown()
        self.window.c.stop_cast()

    def cast_to(self, dev, confirmed: bool = False):
        c = self.window.c
        item = c.item
        if item is None or c.player.path is None:
            toast(self.window, tr("Ouvrez d'abord une vidéo."))
            return
        if item.stream:
            toast(self.window, tr("Un flux en ligne ne peut pas être casté, seulement un fichier."))
            return
        risks = cast_mod.risks(c.player.values.get("track-list") or [])
        # « Ne plus prévenir pour cette TV » (demande de Tof : sa Freebox Player Pop lit tout, sa TCL non ;
        # on ne l'apprend PAS tout seul — la TV annonce « en lecture » même quand elle n'affiche qu'une image verte)
        if risks and not confirmed and dev.key not in trusted():
            check = Gtk.CheckButton(label=tr("Ne plus prévenir pour « {0} »").format(dev.name), halign=Gtk.Align.CENTER)
            self.trust_check = check

            def answer(r):
                if r != "cast":
                    return
                if check.get_active():
                    settings["cast_trusted"] = trusted() + [dev.key]
                self.cast_to(dev, confirmed=True)
            alert(self.window, tr("La TV risque de ne pas lire cette vidéo"),
                  tr("Les Chromecast et les Google TV ne lisent pas tous les formats. Cette vidéo contient :\n"
                     "{0}\n\nVous aurez peut-être une image sans son, ou rien du tout.").format(risk_text(risks)),
                  responses=(("cancel", tr("Annuler")), ("cast", tr("Caster quand même"))),
                  default="cast", suggested="cast", callback=answer, extra=check)
            return
        self._connecting = True
        self._fill()

        def work():
            try:
                session = make_session(dev, lambda _st: None)
                GLib.idle_add(self._connected, session, "")
            except Exception as e:                  # noqa: BLE001 — TV éteinte, refus
                GLib.idle_add(self._connected, None, str(e) or e.__class__.__name__)
        threading.Thread(target=work, daemon=True).start()

    def _connected(self, session, err):
        self._connecting = False
        if session is None:
            toast(self.window, tr("Connexion impossible : {0}").format(shown(err)))
        else:
            self.window.c.start_cast(session)
        self.sync()
        return False
