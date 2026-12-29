# Nausicaa — notes de travail

Lecteur vidéo GTK4 / libadwaita en Python sur libmpv, dans l'esprit de Celluloid (simple, sans Flatpak),
avec les gestes de souris de VLC. Ossature reprise d'Ithaca (`ToFpon/Ithaca`, elle-même reprise
d'Odysseus) : i18n, réglages, fonctionnalités, vrais dialogues, file de lecture, listes de lecture,
tests, paquet.

## Règles

- Répondre à Tof en français, tutoiement, avis francs. Messages de commit en français.
- Dossiers des dépôts chez Tof (la casse compte, dans les commandes à lui donner) : ~/argos, ~/Calypso,
  ~/Ithaca, ~/Nausicaa, ~/Odysseus, ~/Sirene, ~/Telemaque. Toujours donner les commandes complètes, `git pull` compris.
- Cible : Zorin OS 18.1 (Ubuntu 24.04, GNOME 46, X11, GTK 4.14, libadwaita 1.5, libmpv2 0.37,
  python3-mpv 1.0.4, Python 3.12). Pas d'API plus récente (pas d'Adw.Dialog, Adw.AlertDialog…).
  Paquets apt seulement.
- Thème GTK du système : `data/base.css` ne fait que de la mise en page. Seule couleur fixe : le noir
  derrière l'image (bandes autour d'un film), comme tout lecteur vidéo.
- Dialogues : de vraies fenêtres (`common.AlertDialog`, `common.DialogWindow`, `Adw.PreferencesWindow`,
  `Adw.AboutWindow`).
- Chaque fonctionnalité facultative est dans `nausicaa/features.py` (click_pause, play_flash, wheel_volume,
  minimize_pause, resume, next_episodes, skip_credits, mpris, hwdec, auto_fullscreen, file_titles, library, tmdb, cast) et se consulte au moment de l'usage.
- Tout texte visible passe par `tr()` / `ntr()`. Après modification : `python3.12 tools/update-pot.py`,
  compléter `data/locale/en.po` et `de.po`, puis `msgfmt -c --statistics` et `msgcmp`.
- Toute fonction passée à `idle_add` / `timeout_add` renvoie False (sauf répétition voulue).
- Commandes : comme Ithaca (fichiers par Edit / Write, une action git par commande avec `git -C`,
  message long par `commit -F`).

## Architecture

- `ui/video.py` : `VideoView(Gtk.GLArea)` — mpv dessine par son API de rendu OpenGL
  (`MpvRenderContext`, comme Celluloid) ; widget GTK ordinaire, X11 et Wayland, pas d'identifiant de
  fenêtre. Fonctions OpenGL demandées à EGL ou GLX selon GTK (`_uses_glx`). Rendu : FBO de GTK lu par
  `glGetIntegerv(GL_FRAMEBUFFER_BINDING)`, `flip_y`. `update_cb` vient du fil de mpv → un seul
  `idle_add` en attente. Pièges :
  - mpv (vo=libmpv) refuse d'ouvrir une vidéo tant que le contexte de rendu n'existe pas (le fichier
    « ne peut pas être lu ») : `VideoView.when_ready(cb)` ; la fenêtre ouvre tout par là. La vidéo est
    donc TOUJOURS réalisée : l'accueil et la page « son seul » sont posés dessus (`PictureArea`,
    Gtk.Overlay), jamais un Gtk.Stack (il ne réalise que la page affichée). Sur ces pages : vidéo à
    opacité 0, classe `.page` (fond transparent) → le fond de fenêtre du thème se voit, comme Ithaca
    (validé chez Tof, 0.1.7 ; sous Xvfb sans compositeur, `window.csd` ne s'applique pas : tester avec
    `--css` sur `window.background`).
  - Fermeture : contexte de rendu libéré (fenêtre détruite) AVANT `mpv.terminate()`, sinon « Aborted ».
    `app._close_window` : stop, teardown, destroy, boucle vidée, puis `controller.shutdown()`.
  - Rendu logiciel (llvmpipe : machine virtuelle, Xvfb) : les filtres d'échelle par défaut de mpv
    dessinent une grille de rayures noires → `scale/dscale/cscale=bilinear` seulement dans ce cas
    (`GL_RENDERER` lu à la réalisation).
  - Relire l'image par `glReadPixels` après `ctx.render` donne du noir (mpv change de FBO) : vérifier
    l'image par `Gtk.WidgetPaintable` (ui_smoke `frame_has_colour`).
- `backend/player.py` : `mpv.MPV` (keep_open : c'est nous qui enchaînons, jamais la liste interne de
  mpv ; pas de raccourcis ni d'OSC de mpv). Propriétés observées → `_post` (une rafale = un seul
  idle_add) → écouteurs dans le fil principal. `LC_NUMERIC=C` obligatoire. `loadfile` en arguments
  nommés (mpv 0.37 et 0.38+), options en CHAÎNE « start=12.3 » (un dictionnaire est refusé).
  `set_paused` note la pause tout de suite (mpv la confirme plus tard : clic + double-clic voyaient
  l'ancienne valeur) ; vidéo finie : bascule = relancer (mpv annonce sa pause de fin après eof-reached).
  Épisode suivant resté en pause (vu chez Tof, de temps en temps) : à la fin, keep-open met mpv en pause ;
  remis en lecture puis `loadfile`, mpv repassait parfois sur la fin de l'ANCIEN fichier avant d'ouvrir le
  nouveau et se remettait en pause. La pause voulue par `load` (`_pause_on_load`) est reposée au
  « file-loaded » ; un `set_paused` de l'utilisateur l'annule. Sans piste son (`aid=no`) : à chaque fois →
  `NextEpisodePlaysTest` (échoue sans le correctif).
- `backend/controller.py` : file + lecteur ; événements item / state / position / duration / queue /
  modes / volume / tracks / video / title / resumed / ended / error / loading. Fin d'une vidéo →
  position oubliée, suivante selon la répétition ; illisible → message et suivante. Volume 0..100
  (150 avec « Volume maximal »). `NAUSICAA_AO=null` : sortie son factice (tests).
- `backend/positions.py` : reprise par chemin réel + taille ; rien avant 15 s, rien pour < 60 s, fin
  (5 %, 20 s au moins) = vue. `backend/media.py` : extensions, ordre naturel (`name_key`, ctypes, en
  octets, repris d'Odysseus), `expand`, `siblings` (épisodes suivants : seulement des ÉPISODES, `library.same_show` —
  vu chez Tof : un film rangé avec 13 autres films ouvrait une file « 14 / 14 » ; nom « Série S01E02 » → les épisodes de
  la MÊME série du dossier, sans nom de série → les autres vidéos sans nom de série si elles ont l'air d'épisodes, sinon
  la vidéo seule ; testé `test_siblings_only_for_episodes`). Compteur « 2 / 3 » sous le titre : seulement pendant une
  lecture (retour à l'accueil : plus de « 1 / 8 » sous « Nausicaa »). `playlists.py` / `playqueue.py` :
  repris d'Ithaca.
- `ui/window.py` : ToolbarView (en-tête, commandes en bas) dans un OverlaySplitView (file à droite).
  Fenêtré : barres toujours visibles ; plein écran : image jusqu'aux bords, barres + pointeur effacés
  après 2 s pendant la lecture (pas sur une barre, pas avec un menu ouvert, pas en pause). Clic gauche
  = bascule immédiate ; 2e clic du double-clic = bascule inverse + plein écran (`_click_toggled`).
  Réduction : X11 MINIMIZED, Wayland SUSPENDED (`_hidden_flags`) ; reprise seulement si c'est nous qui
  avons mis en pause. `ui/osd.py` : encart « osd » du thème. `ui/controls.py`, `ui/playlist_panel.py`
  (ListBox, glisser pour réordonner), `ui/shortcuts.py` (ShortcutsWindow en XML).
  Plein écran : la barre de commandes QUITTE l'Adw.ToolbarView pour `float_revealer` (Gtk.Revealer posé
  sur l'image, centré en bas, 60 % de l'écran entre 480 et 820 px) — demande
  de Tof (comme Celluloid / VLC) ; dans la zone du bas de la ToolbarView, coins et ombre étaient rognés.
  `controls_visible()` pour les tests. Capsule (`.floating-controls`) et encart du volume (`.nausicaa-osd`) :
  `alpha(@window_bg_color, 0.72)` (translucide : l'image se devine, validé chez Tof en 0.1.5 ; aucun flou
  possible — Blur my Shell floute le bureau DERRIÈRE la fenêtre, pas la vidéo dedans, et GTK 4.14 n'a pas
  de backdrop-filter) + `@view_bg_color` posé dessus (dégradé uni), texte `@view_fg_color`, barres en
  couleur d'accent — comme les Propriétés d'Odysseus chez Tof (son thème : view_bg_color = violet à 20 % ;
  window_bg_color seul = le gris des listes, refusé). Pas la classe « osd » de libadwaita (noir, barre
  blanche). En-tête du plein écran : style du thème, rien d'imposé. Validé chez Tof (0.1.4).
  `tools/screenshot.py --css=FICHIER` imite un thème (@define-color).
- Image dans l'image (Ctrl+P, bouton à icône à nous `data/icons/…/nausicaa-pip-symbolic.svg` — Adwaita 46
  n'en a pas —, menus ; demande de Tof, X11 seulement voulu) : `MainWindow.enter_pip / leave_pip`. En-tête et
  barre de commandes `set_visible(False)` (un Gtk.Revealer fermé garde la LARGEUR minimale de son contenu :
  la fenêtre ne descendait pas sous ~530 px), file cachée, 28 % de l'écran (400 à 640 px) à la proportion
  de l'image. Sans décoration (`set_decorated(False)`), coins carrés et fond noir par `data/pip.css` chargé
  à USER + 1 (le gtk.css de Tof, priorité USER, arrondissait `window.csd` et laissait des restes violets aux
  coins — une priorité plus haute gagne, quelle que soit la spécificité). Bords à nous : 12 px près d'un
  bord / coin = curseur de redimensionnement et `begin_resize` (`_pip_edge`). Au survol : capsule
  précédent / lecture / suivant et bouton de retour en haut à gauche. Sortie : fenêtre recentrée.
  Première fois en 16:9 (bandes noires pour un film en 2.39, comme Firefox) ; ensuite taille et position
  retenues (`pip_width/height/x/y`, à la sortie et à la fermeture) — position gardée seulement si la fenêtre
  y tient encore entière, sinon le coin. Taille par défaut ≠ taille vue sans décoration (400 × 225 →
  390 × 215) : écart mesuré à la mise en place et compensé (`_pip_frame`). Déplacement : message EWMH
  `_NET_MOVERESIZE_WINDOW` + XMoveWindow (`x11.move`) ; la mise en place (150 / 450 ms) passe après un
  déplacement trop rapproché (le test attend 0,7 s).
  `translate_coordinates` : (x, y) dans le PyGObject de Zorin, (ok, x, y) ailleurs → `_to_window`.
  `ui/x11.py` (libX11 par ctypes, sa propre connexion) : `_NET_WM_STATE_ABOVE` par ClientMessage à la
  racine, `XMoveWindow` en bas à droite de la zone utile (`GdkX11.X11Monitor.get_workarea`), après le
  redimensionnement (150 et 450 ms) ; hors X11, rien. Clic = pause ; glisser (> 8 px) = `begin_move` et
  pause du clic annulée ; double-clic / Échap = retour (taille, maximisée, file d'avant). Taille enregistrée
  à la fermeture : celle d'avant (`_pip_saved`). Testé : `image_dans_l_image` d'ui_smoke (openbox, xprop).
  `tools/screenshot.py --pip` capture l'écran réel.
- Plein écran à l'ouverture (fonctionnalité `auto_fullscreen`, coupée par défaut, idée de Tof, comme VLC) :
  `open_paths(replace=True)` et « Reprendre » posent `_fs_pending` ; plein écran dès que la liste des pistes
  est connue (`_auto_fullscreen`, événements video / tracks) s'il y a une vraie piste vidéo — une pochette de
  MP3 / FLAC est une piste vidéo `albumart` pour mpv : ignorée. Ajout à la file, vidéo suivante : jamais (Échap
  reste un choix). Testé : `plein_ecran_a_l_ouverture` d'ui_smoke (`media.sound_with_cover` : image faite à part,
  une entrée lavfi « color » coupait le son à 0,05 s).
- Titre enregistré dans le fichier (fonctionnalité `file_titles`, active par défaut, idée de Tof) : propriété
  `metadata` de mpv observée → `media.tag_title` (clé « title » sans casse) → `Item.tag_title`, affiché par
  `display_title` (après le titre d'une liste de lecture, avant le nom du fichier) : titre de la fenêtre, file
  (gardé sur l'élément une fois lu), MPRIS, page « son seul ». Écartés (signatures de rippeurs) : nom du
  fichier lui-même, « www. », http, « Encoded by »…, un mot finissant en .com / .to / .org…, < 2 ou > 200
  caractères. Coupée : nom du fichier, en direct (événement « title »). Testé : `TagTitleTest`.
- Bibliothèque sur l'accueil (fonctionnalité `library`, COUPÉE par défaut, idée de Tof ; v1 sans Internet) :
  `backend/library.py` (pur, testé `test_library`) lit les dossiers `library_dirs` ([] = Vidéos de xdg-user-dirs)
  dans un fil à chaque retour sur l'accueil : films = vidéos à la racine, seules dans leur dossier, ou dans un
  dossier qui n'a pas l'air d'une série ; séries = « Toto saison 1 », « Toto saison 2 » (rangement de Tof)
  regroupées sans casse, aussi « Toto/Saison 1 », « Season 02 », « S03 », « Staffel », ou dossier d'épisodes
  (S01E02, 1x02, « Épisode », numéros) ; ordre naturel ; épisode « Série S01E02 » / « Série 1x02 » posé à la RACINE
  ou seul dans un dossier = épisode de sa série (`_split_episodes`, nom = ce qui précède, sinon le dossier ; avant :
  compté comme un film, vu chez Tof : accueil sans séries), même saison trouvée à deux endroits réunie
  (`_episode_order` : numéro d'épisode, puis nom — « Toto.S01E09 » se triait avant « Toto 01 ») ; `clean_title` (« Film.2019.1080p… » → « Film (2019) »,
  dernière année gardée : « Blade Runner 2049 (2017) »). Affiches `backend/posters.py` : image choisie
  (`library_images`), image posée à côté (poster / folder / cover / front, « Film-poster.jpg »), vignette
  freedesktop de GNOME, sinon image à 20 % tirée par la LIBMPV (vo=image, frames=1 : 0,1 s, aucune dépendance
  de plus) ; recadrée 2:3 300 × 450, cache ~/.cache/nausicaa/posters ; un fil (`PosterWorker`, la plus récente
  d'abord, `cancel_all` à chaque relecture). Vu / durée : `positions.py` garde maintenant `dur` et `seen` (fin
  de lecture → `finished`, « Depuis le début » garde « vu », 5000 entrées). `ui/library.py` : Gtk.Stack
  (ensemble / page d'une série), sections Reprendre / Séries / Films (Gtk.FlowBox de `Card` : Gtk.Picture
  COVER dans un Adw.Clamp — sinon le Picture demandait la largeur de l'image et la grille s'étirait), page d'une
  série par saison (Adw.PreferencesGroup), « Reprendre / Lire SxxEyy » (`next_episode`). Lecture : film seul
  (`open_paths(start=)`, pas les autres films du dossier), épisode = toute la série dans la file à partir de lui.
  Clic droit : choisir une image / image d'origine / vu - non vu ; UN menu posé sur la page (cartes reconstruites
  à chaque relecture : un menu détruit après fermeture plantait GTK 4.14). Accueil = Gtk.Stack classique /
  bibliothèque (`_sync_welcome`, en direct). Préférences → Général → Bibliothèque : dossiers. Testé :
  `test_library`, `bibliotheque` d'ui_smoke ; capture `tools/screenshot.py --library [--show=NOM]`.
  Saisons regroupées par `library.name_key` (casse ET ponctuation ignorées : « Hunting : Chasseurs » et
  « Hunting - Chasseurs », vu chez Tof). Positions d'avant cette version : pas de durée → rien d'affiché (pas de
  « presque fini » faux). Relecture demandée pendant une autre : refaite à la fin (`_again`), jamais perdue.
  « Retirer de Reprendre » (demande d'un utilisateur, validée par Tof ; PAS d'interrupteurs par section : c'est
  une bibliothèque, choix de Tof) : petite croix au survol / au focus clavier comme les récents de Calypso
  (`_with_close` : Gtk.Overlay carte + croix, pas de bouton dans le bouton) et entrée du clic droit ; toast
  « Annuler ». « Reprendre » = `library.continue_watching` (pur, testé `ContinueWatchingTest`) : films commencés +
  UNE carte par série d'après sa dernière activité (épisode commencé → on le reprend ; épisode fini → le suivant
  non vu, « À suivre : S01E04 », saison suivante comprise ; série finie → rien) — avant, seuls les épisodes
  commencés et pas finis y étaient : une série regardée épisode par épisode n'apparaissait jamais (capture de Tof).
  La croix retire la DERNIÈRE vidéo regardée (`Resume.hide`). Le bouton de la page d'une série (`library.show_next`) suit la même règle (`hidden_too`), sur SES seuls épisodes. `positions.hide` : drapeau `hidden`, la POSITION RESTE (la reprise marche) ; regardée de nouveau,
  la vidéo revient (remember écrit une entrée neuve). Menus de la page : un par forme (`_popup`, clé = entrées
  du Gio.Menu, `_labels`), gardés, jamais détruits, détachés à l'unrealize. PIÈGE GTK 4.14 (menu tronqué avec
  barre de défilement, vu chez Tof, deux fois) : un Gtk.PopoverMenu accroché à la FENÊTRE, à un Gtk.Stack ou à
  un Gtk.ScrolledWindow reçoit une hauteur trop petite (sous un vrai gestionnaire de fenêtres : openbox ; 108 px
  pour 134) ; accroché à un widget À L'INTÉRIEUR de la zone défilante, il a sa taille. Ancres : `home_anchor`
  (boîte de la page d'ensemble), `show_anchor` (boîte stable autour de `show_box`, qui est vidée à chaque série :
  jamais un menu dans une boîte vidée par clear_box). Testé : « menu en entier » d'ui_smoke (échoue sur l'ancien
  code). Menus de l'image (Overlay) et de la file (ListBox) : entiers.
- Affiches de TMDB (fonctionnalité `tmdb`, coupée par défaut, demande de Tof) : `backend/tmdb.py`, avec la clé
  de L'UTILISATEUR (choix de Tof : rien lié à un compte de l'application ; réglage `tmdb_key`, Préférences →
  Général → « Affiches de TMDB », Adw.PasswordEntryRow + lien vers la page des clés). Clé v3 (api_key=) ou jeton
  v4 (eyJ…, en-tête Bearer). search/tv | search/movie (année d'un film ; titre entier puis la partie avant « : »
  / « - »), puis /{tv,movie}/{id}/images : affiche dans la langue de Nausicaa (fr-FR / de-DE / en-US), puis sans
  texte, puis anglaise, la mieux notée. Réponses (et « pas trouvé », 14 jours) dans ~/.cache/nausicaa/tmdb.json,
  images dans …/tmdb/ ; clé changée → `forget_cache`. Ordre : image choisie > image à côté > TMDB > vignette GNOME
  > image tirée de la vidéo. Clé refusée (401) / réseau : `last_error` → un toast par session (`_tmdb_trouble`).
  Mention exigée par TMDB : groupe des Préférences + section légale d'« À propos ». Testé : `test_tmdb` (faux
  serveur local ; `NAUSICAA_NET=1` : une fausse clé refusée par le vrai TMDB), étape TMDB de `bibliotheque`.
- Passer le générique (fonctionnalité `skip_credits`, active par défaut, demande de Tof ; mpv-segment-linking écarté :
  base en ligne, rien de sûr) : `backend/credits.py` (pur, testé `test_credits`). 1) CHAPITRES du fichier (idée du
  script mpv « chapterskip ») : titre « Credits », « Ending », « ED », « Générique », « Abspann »… (`is_credits_title`,
  titre ENTIER), seconde moitié de la vidéo seulement (un « Credits » du début = ouverture) ; un chapitre ordinaire
  après lui (scène après le générique) → on y saute (« Passer le générique ») au lieu de l'épisode suivant ; l'aperçu
  du suivant (« Preview ») compte comme générique. 2) Durée APPRISE par série : « Le générique commence ici » (G,
  clic droit) → secondes avant la fin dans ~/.local/share/nausicaa/credits.json (`CreditsStore`, 5 s à 15 min,
  seconde moitié, vidéos ≥ 5 min) ; clé = `series_key` (dossier ; dossier de saison → la série, `library.season_of`
  + `name_key` : « Toto saison 1 » et « Toto/Season 02 » partagent). Chapitres d'abord. Interface (`window.py`) :
  capsule `credits_revealer` en bas à droite de l'image (`.credits-skip`, au-dessus de la barre flottante en plein
  écran ; couleurs translucides du panneau du plein écran, bouton PLAT icône + texte `credits_content` — demande de
  Tof, le bouton bleu plein tranchait trop), bouton « Épisode suivant » (s'il y a une suivante, pas en « Répéter la vidéo ») + croix « Continuer à
  regarder » ; COMPTE À REBOURS (demande de Tof ; réglage `credits_countdown`, 0 = désactivé ou 5 à 10 s, 10 par
  défaut, Préférences → Lecture) : « Épisode suivant dans N s » + fine barre qui se vide (`credits_bar`,
  `.credits-countdown`), puis épisode suivant tout seul ; seulement pour « Épisode suivant » (pas pour « Passer le
  générique » vers une scène), attend pendant la pause, la croix l'annule (`_start_countdown` / `_stop_countdown`,
  minuteur 100 ms ; testé dans `passer_le_generique`, capture `--countdown[=N]`) ; passé / refusé = une fois par ÉLÉMENT de la file (`_credits_done is _credits_path`, objets Item :
  la même vidéo rouverte repropose). Réglage `credits_auto` (Préférences → Lecture → Générique de fin : proposer /
  passer tout seul). « Oublier le générique de cette série » (clic droit), toasts « Annuler ». PIÈGE vu au test :
  au changement d'élément, mpv a encore l'ANCIEN fichier (position, durée) → rien n'est calculé avant l'événement
  « loaded » du contrôleur (file-loaded) ; sinon le passage automatique partait sur la fin de l'épisode d'avant.
  Testé : `passer_le_generique` d'ui_smoke (`media.long_video` : 320 s en 64 × 36 à 1 image / s, chapitres par
  ffmetadata ; copies sans chapitres par `-map_chapters -1`).
- Caster vers une TV (fonctionnalité `cast`, active par défaut, demande de Tof ; idée de catt, pas dans Ubuntu : rien
  repris) : `backend/cast.py` sur `python3-pychromecast` (9.4 dans noble, Recommends ; importé à l'usage, absent →
  bouton caché, `cast.available`). `MediaServer` = ThreadingHTTPServer 0.0.0.0, port au hasard, sert SEULEMENT les
  fichiers inscrits (`/<jeton>/<nom>`, vidé à chaque élément), Range (206 / 416), CORS (sous-titres) ; adresse vue par
  la TV = `local_ip_for` (UDP connect). Sous-titres posés à côté (`subtitle_beside`) convertis en WebVTT
  (`srt_to_vtt`). PAS de conversion (choix de Tof, « solution 1 ») : `risks` (track-list de mpv, piste choisie,
  pochette ignorée ; vidéo h264 / hevc / vp8 / vp9 / av1, son aac / mp3 / opus / vorbis / flac) → question « La TV
  risque de ne pas lire cette vidéo » / « Caster quand même ». `CastSession` : `wait`, `play_media(current_time=)`,
  position extrapolée (la TV ne l'annonce qu'aux changements), statut par le fil de pychromecast. Contrôleur :
  `start_cast` / `stop_cast` / `cast_name`, mpv GARDE le fichier ouvert en pause (pistes, durée, titre, générique) ;
  `position()` / `duration()` / `playing` / `paused` du contrôleur (fenêtre et MPRIS n'appellent plus
  `player.position()`), toggle / seek / volume (curseur = volume de la TV, 0-100 %) délégués, élément suivant recasté
  (`play_item`), fin annoncée par la TV (IDLE + FINISHED) = fin de vidéo, ERROR = message ; tout appel réseau dans un
  fil. Arrêt : retour sur le PC à la position de la TV. Pas de pause à la réduction pendant la diffusion.
  `ui/cast_ui.py` : `CastButton` (barre de commandes après les pistes ; liste des appareils, relue après 60 s,
  « Rechercher », « Arrêter de caster », classe accent), page « cast » de `PictureArea` (titre + « Lecture sur « X » »).
  PIÈGE vu chez Tof (1er essai) : un Chromecast tiré de `get_chromecasts` retrouve son adresse PAR zeroconf en se
  reliant ; recherche arrêtée → `AssertionError` (zc.loop) dans le fil de pychromecast, « STOP command requested
  but no session is active ». `discover` ne garde que l'adresse (CastInfo de `discovery.discover_chromecasts`),
  `connect` relie par `get_chromecast_from_host` ; pas de réponse (`status` None après `wait`) → erreur claire.
  PIÈGE vu chez Tof (2e essai, TCL 50C711 Google TV) : pychromecast 9.4 envoie la vidéo au PREMIER état où le
  Default Media Receiver apparaît ; la Google TV l'annonce sans le canal `urn:x-cast:com.google.cast.media` →
  UnsupportedNamespace (dans le fil de pychromecast : rien ne remontait). `CastSession.ready_media_app` (avant
  chaque `play_media`) : lance le lecteur, redemande l'état toutes les 1,5 s, et au bout de 3 s ajoute le canal
  nous-mêmes (`_force_media_ns`, GARDÉ à chaque nouvel état par un `new_cast_status` d'instance) ; 20 s sans
  lecteur → erreur. Testé : `GoogleTvNamespaceTest`.
  Arrêt : `quit_app` après `stop` (vu chez Tof : sinon écran sombre avec l'icône du cast). VALIDÉ chez Tof
  (MP4 H.264 + AAC avec pochette mjpeg, image et son). `NAUSICAA_DEBUG=1` : requêtes HTTP de la TV, états, LOAD.
  Freebox Player Pop de Tof : d'abord absente d'`avahi-browse -rt _googlecast._tcp` (ne s'annonçait pas), puis
  apparue d'elle-même ; arrêt (`quit_app`) VALIDÉ chez Tof : la TV revient à son écran d'avant.
  « Ne plus prévenir pour « X » » (case de l'avertissement, demande de Tof : sa Freebox Player Pop lit MKV / HEVC
  10 bits / AC3, sa TCL non — image verte) : réglage `cast_trusted` (uuid annoncé, `CastDevice.key`), PAS appris
  tout seul (la TCL annonçait PLAYING avec une image verte) ; Préférences → Lecture → « Avertissements de format
  pour les TV » / « Réactiver » (visible s'il y en a). Testé dans l'étape `caster` d'ui_smoke.
  Flux en ligne : refusé (fichiers seulement). Testé : `test_cast` (vrai serveur, fausse TV `tests/fake_cast.py` qui
  va chercher le fichier et les sous-titres), étape `caster` d'ui_smoke (AC3 → avertissement). PAS de vraie TV ici :
  essai chez Tof (TCL 50C711, Google TV).
- Menus rendus à la fenêtre (vu chez Tof : après « Piste audio » / « Sous-titres » du clic droit sur l'image, plus
  aucune touche, clic gauche à répéter, jusqu'à un clic droit ; trouvé par Tof : le défaut DISPARAÎT en coupant
  « clic pour la pause »). Le menu est l'ENFANT du widget qui l'ouvre (l'image) : ses clics et sa molette
  remontaient jusqu'aux gestes de l'image (clic = pause, glisser, molette du volume), qui s'emparaient d'une
  séquence que le menu fermé ne terminait jamais. GTK 4.14 ferme aussi le menu PENDANT le relâchement du bouton :
  la fenêtre gardait comme cible du pointeur et comme FOCUS clavier un widget du menu caché (son
  GtkScrolledWindow) — vérifié sous Xvfb : boutons et touches reçus par le popover caché. Remèdes
  (`common.settle_after_menu`, sur `popup_menu`, les menus de la bibliothèque et les MenuButton —
  `settle_menu_button`, leur popover change à chaque set_menu_model) : clics / molette / toucher arrêtés AU MENU
  (EventControllerLegacy en bubble, après les entrées) ; focus retiré d'un widget non affiché (rendu au widget
  d'avant le menu, jamais un widget du menu ; tout de suite, en idle, 250 ms après, et filet `watch_focus` sur
  notify::focus-widget) ; fenêtre insensible puis sensible (cible du pointeur repiquée au mouvement suivant). Et
  l'image ignore clics et glisser pendant que son menu est ouvert et 0,4 s après sa fermeture
  (`_picture_menu_busy`). RESTE, accepté par Tof (« quasi transparent », on n'y touchera plus) : souris immobile
  après le choix → le premier clic peut se perdre, le second marche. Testé : `tests/ui_menu.py` (vrais clics xdotool, openbox, 5 tours par sous-menu ; Espace
  échoue sur l'ancien code). Essayés et écartés : unrealize du menu (plantage), popup + popdown aussitôt, menu
  ouvert au relâchement.
- Taille et couleur des sous-titres (demande de Tof ; Préférences → Général → Sous-titres) : réglages `sub_scale`
  (% : 70, 85, 100, 120, 150, 200) et `sub_color` (blanc, jaune, cyan, vert, gris clair), → `sub-scale` /
  `sub-color` de mpv au démarrage (`_mpv_options`) et EN DIRECT (`Controller._on_setting`), valeurs vérifiées
  (`controller.sub_scale` / `sub_color`). La taille vaut aussi pour les .ass ; la couleur seulement pour les
  sous-titres en texte (srt, vtt, mov_text…) — l'imposer aux .ass demande `sub-ass-override=force`, qui casse leur
  mise en forme (karaoké, positions) : écarté, dit sous la ligne. Testé : `SubtitleStyleTest`, étape
  `preferences_et_raccourcis` d'ui_smoke.
- YouTube et sites de vidéos (« Ouvrir une adresse », Ctrl+U ; demande de Tof : YouTube refusé, « Ce fichier ne
  peut pas être lu ») : mpv lit ces pages par son script intégré ytdl_hook (marche avec la libmpv), que Nausicaa
  coupait (`ytdl=False`). `backend/ytdl.py` : `mpv_options` rallume `ytdl` avec le meilleur yt-dlp, dans l'ordre :
  copie de PHÉMIOS (`$XDG_DATA_HOME/phemios/bin`), copie de NAUSICAA (`$XDG_DATA_HOME/nausicaa/bin`), celui du
  système (Ubuntu 24.04 : 2024.04, souvent cassé par YouTube) — par `script-opts=ytdl_hook-ytdl_path=`,
  `ytdl-format` plafonné à 1080p, `ytdl-raw-options` : `no-playlist` (la file, c'est Nausicaa) et, pour une copie
  tenue à jour SEULEMENT (Phémios, Nausicaa : `up_to_date`), `js-runtimes=deno:…` (moteur JavaScript exigé par
  YouTube : deno de Phémios, puis de Nausicaa, sinon deno / node ≥ 20 / bun ; l'option n'existe que depuis yt-dlp
  2025.11 — l'ancien refuserait de démarrer). Copie de Nausicaa (2e demande de Tof : « sans Phémios, un repli
  bancal ») : `backend/updater.py`, repris de Phémios (binaires officiels de GitHub, SHA-256 vérifié, nom caché +
  fsync + os.replace ; yt-dlp ~3 Mo, deno ~40 Mo à télécharger / ~100 Mo posé, seulement s'il n'y a aucun moteur
  JavaScript). JAMAIS téléchargée toute seule : Préférences → Général → « YouTube et sites de vidéos » (lequel
  sert + version lue dans un fil, bouton Installer / Mettre à jour, caché avec Phémios) ou bouton « Installer
  yt-dlp » du message d'erreur (page web, yt-dlp absent ou du système ; la page est relancée après). Ensuite
  vérifiée chaque semaine (`app._ytdl_weekly`, 30 s après le démarrage, réglage `ytdl_last_check`, NOTRE copie
  seulement). Installée en marche : `Controller.apply_ytdl` → options de mpv changées sans redémarrer
  (`Player.set_option`, `options/…` : vérifié avec la libmpv). Titre annoncé (media-title, après « watch ») →
  `Item.title` (`auto_title`, retenu dans la file : « Reprendre » montre le titre, plus l'adresse). Échec : « Cette
  adresse ne peut pas être lue » / « … a besoin de yt-dlp » / « … du système sans doute trop ancien ». Clic droit de
  l'ACCUEIL : son propre menu (`_welcome_menu` : ouvrir des vidéos / un dossier / une adresse, file), plus « Pause »
  ni les pistes ; « Ouvrir une adresse… » aussi dans celui de l'image. Testé : `test_ytdl` (vrai mpv + yt-dlp du
  système sur une page servie en local, extracteur « generic » ; installateur contre un faux GitHub ; ordre
  Phémios > Nausicaa > système ; branchement en marche ; YouTube refuse le bac à sable), ui_smoke (menus,
  Préférences). Essai YouTube réel : chez Tof (lecture validée).
  Saut dans une vidéo YouTube (vu chez Tof : « on avance, ça se bloque » ; pas reproduit ici avec un serveur lent,
  image et son séparés comme YouTube — reprise en < 1 s) : trois parades. 1) `stream-lavf-o=reconnect=1,
  reconnect_streamed=1,reconnect_delay_max=5` (connexion coupée par le serveur après un saut : ffmpeg se reconnecte)
  + `demuxer-max-back-bytes=100MiB` (revenir en arrière sans recharger). 2) Glisser la barre sur un FLUX : sauts
  « keyframes » pendant le glisser, UN saut exact au relâchement (`Controls._rough`) — avant, un saut exact par
  pixel relançait le réseau à chaque fois. 3) Attente du réseau MONTRÉE : paused-for-cache / cache-buffering-state
  → événement « buffering » → encart « Chargement… 45 % » (`_sync_buffering`, reste affiché tant qu'on attend) ;
  avant, image figée sans rien dire. `NAUSICAA_DEBUG=1` : journal de mpv (niveau info) sur la sortie d'erreur, pour
  diagnostiquer chez Tof. Testé : `BufferingTest` (saut loin dans un flux lent : événement puis reprise).
  Vidéos YouTube refusées (vu chez Tof : « 403 Forbidden » sur le son, certaines vidéos seulement ; Phémios, lui,
  les télécharge). `tools/ytprobe.py URL` (diagnostic, n'affiche aucune adresse complète) l'a montré chez Tof : pour
  ces vidéos, TOUTES les adresses du client par défaut (« TVHTML5 ») répondent 403 — fichier entier ou par morceaux,
  IPv4 ou IPv6, avec ou sans les cookies de Firefox, réglages de Phémios compris ; mweb / android_vr aussi ;
  « web_embedded » donne un flux HLS image + son (format 301) qui passe. → `Controller._yt_retry` : vidéo YouTube
  (`ytdl.is_youtube`) en échec → relancée UNE fois avec `extractor-args=youtube:player_client=web_embedded`
  (`ytdl.FALLBACK_CLIENTS`, `mpv_options(client=)`), sans message ; client retiré dès que le fichier s'ouvre ou
  qu'une autre vidéo part (`_yt_client`). Pas par défaut : web_embedded échoue sur les vidéos à intégration
  interdite. Testé : `FallbackClientTest` (faux yt-dlp : adresse refusée sans ce client, vraie vidéo avec).
- Fenêtre fermée maximisée : rouverte maximisée (`window_maximized`, `maximize()` avant l'affichage, comme
  Odysseus / Calypso) ; taille = `get_default_size()` (celle d'avant la maximisation ; `get_width()` perdait
  ~10 px à chaque ouverture sous openbox), aussi pour `_pip_saved`.
- Temps restant / durée totale (clic sur la durée) : réglage `show_remaining`, retenu (0.1.8).
- Signe ⏸ / ▶ au centre de l'image à la pause et à la reprise (fonctionnalité `play_flash`, active par défaut,
  demande de Tof, comme YouTube) : `osd.PlayFlash` (rond `.nausicaa-osd.play-flash`, couleurs de l'encart du volume,
  fondu 180 ms, effacé après 550 ms, jamais cliquable). Déclenché par le CHANGEMENT d'état (`_flash_state` dans
  `_sync_state`) : clic, Espace, bouton, casque Bluetooth (MPRIS) ; PAS à l'ouverture d'un fichier (1 s après
  l'événement « loaded »), ni à la pause de fin de vidéo (eof-reached), ni en image dans l'image, ni hors de la page
  vidéo. Double-clic (plein écran) : la pause du 1er clic est annulée → signe retiré, rien pendant 0,4 s.
  Testé : `clic_pause_double_clic` d'ui_smoke.
- PIÈGE GTK (capture de Tof, 29/12/2026 : « un carré qui se dessine derrière play ou pause ») : un Gtk.Revealer coupe ce qui
  dépasse de sa boîte, donc l'OMBRE de son contenu, qui restait dans les quatre coins. `overflow=Gtk.Overflow.VISIBLE` sur tout
  Revealer d'un encart à ombre (signe ⏸ / ▶, volume, capsule du plein écran, image dans l'image, générique). Testé sur les pixels :
  `ombre_sans_carre` d'ui_smoke.
- Revenir à l'accueil (demande de Tof : en lecture, rien ne ramenait à la bibliothèque) : bouton ← en tête de
  l'en-tête (`home_button`, visible hors accueil), Alt+Début, clic droit ; `go_home` = image dans l'image / plein
  écran quittés, `c.save()` PUIS `c.stop()` (stop remet la position du lecteur à 0 : la file enregistrée après
  aurait perdu sa position) → l'accueil propose « Reprendre », la bibliothèque sa section « Reprendre ». La file
  reste en mémoire (Espace la relance). Testé : `revenir_a_l_accueil` d'ui_smoke.
- `backend/mpris.py` (repris d'Ithaca, demandé par Tof) : `org.mpris.MediaPlayer2.nausicaa`. Le casque
  Bluetooth passe par là : BlueZ relaie l'AVRCP (double tape = PlayPause, écouteurs retirés = Pause) au
  lecteur MPRIS actif — Ithaca les recevait, Nausicaa 0.1.1 non. Pause / Stop = pause (vidéo gardée),
  Volume 0..1 = 0..100 %, Rate = vitesse de mpv, Fullscreen (racine) lu / changé par l'application.
  Démarré / arrêté en direct (`features` « mpris »), seulement avec un bus de session.
  Validé chez Tof avec son casque Bluetooth (0.1.2).
- Son (validé chez Tof, 0.1.6) : flux nommé « Nausicaa » (`audio_client_name`). Volume de Nausicaa = volume
  logiciel de mpv ; le volume du FLUX côté PipeWire (`ao-volume`, ce que montre pavucontrol) est remis à
  100 % à l'ouverture de la sortie son (`audio-out-params`), puis après 1 s et 2,5 s (PipeWire restaure tard).
  Avant : flux resté à 75 % (invisible), 120 % dans Nausicaa ≈ 75 % dans VLC (dont le curseur EST le volume
  du flux). mpv ne prévient pas des changements d'ao-volume : on le lit nous-mêmes. PIÈGE python-mpv :
  `mpv["nom"]` = OPTION (`options/nom`), `mpv.nom_souligné` = PROPRIÉTÉ — ao-volume n'est qu'une propriété
  (premier essai muet). `Player.set_property` passe par l'attribut. ao-volume est linéaire (75 % du
  mélangeur = 42,19). `NAUSICAA_DEBUG=1` : diagnostic sur la sortie d'erreur.
- Décodage matériel : sans `/proc/driver/nvidia`, `gpu_hwdec_interop=vaapi` — sinon mpv charge aussi
  l'interop CUDA à la création du contexte de rendu et écrit « Cannot load libcuda.so.1 » (vu chez Tof).
- File de lecture à droite ou à gauche (réglage `playlist_side` end / start, Préférences → Apparence ; idée de
  Tof, gauchers / droitiers) : `split.set_sidebar_position`, en direct. Boutons de la fenêtre : libadwaita les
  met tout seul dans l'en-tête du bord droit. `tools/screenshot.py --left`.
- Test « image de la vidéo dessinée » (ui_smoke) : capture de la FENÊTRE, pixels lus dans la zone de la vidéo ;
  capturer le seul Gtk.GLArea revenait parfois vide alors que mpv dessinait (diagnostic : `_renders` > 0).
  Diagnostic affiché s'il échoue encore (`frame_has_colour.why`).
- Fenêtre des raccourcis : F1 d'abord (affiché dans le menu, marche partout), Ctrl+? ensuite. Un utilisateur
  allemand (QWERTZ, « ? » = Maj+ß) : Ctrl+? sans effet ; non reproduit sous X11 (us / de / fr passent, sans
  doute Wayland). Filet : `MainWindow._on_help_key` (contrôleur en capture) regarde le caractère que donne la
  touche sans Ctrl (`display.translate_key`) ; « ? » → fenêtre. `tests/ui_keyboard.py` le vérifie avec et
  sans le raccourci de GTK (`set_accels_for_action` réduit à F1 : le filet seul).
  La fenêtre se cite elle-même (« Raccourcis clavier », 1.0.3) et tient sur UNE page (`max-height` 16) :
  sur deux pages, les boutons « 1 / 2 » de GTK 4.14 écrivent « GtkLabel reported min width -4 » (vu chez Tof).
- « À propos » : remerciements à Ponce De Leon (https://forum.zorin.com/u/Ponce-De-Leon, testeur de Tof, comme Odysseus) et
  TMDB (section « Affiches », plus la mention légale exigée par TMDB).
- `app.py` : instance unique, HANDLES_OPEN + ligne de commande (`--enqueue` = « Ajouter à la file de Nausicaa »
  d'Odysseus, demande de Tof : au bout de la file SANS couper la vidéo en cours — avant, la vidéo ajoutée démarrait
  tout de suite —, rien ne joue → lecture du premier ajouté (`Controller.open_paths(enqueue=)`), fenêtre montrée
  seulement si Nausicaa vient de démarrer ; testé `test_enqueue_keeps_playing_video`), fermer = quitter,
  inhibition IDLE | SUSPEND pendant la lecture.
- Audit de novembre 2026 (3 agents, corrigé, tests dans test_backend / test_mpris) :
  - Lecture : « Répéter la vidéo » ne bouclait qu'une fois (`_ended_path` remis à None quand eof-reached
    repasse à faux) ; ouverture sans rien de lisible → file gardée ; .srt déposé sur la fenêtre = sous-titre
    du film (`_on_drop`), pas une nouvelle file ; `_errors` remis à zéro avec une nouvelle file ; ouvertures
    numérotées (`_open_seq`) : la plus récente gagne, sans attendre les plus anciennes (NAS lent), ajouts
    dans l'ordre ; erreur dans le fil de lecture → `on_done(0)`, jamais muet ; `end-file` d'un fichier
    d'AVANT ignoré (`playlist_entry_id` rendu par loadfile, `Player.entry_id`) ; `shutdown` : mpv arrêté
    même si l'enregistrement échoue.
  - Noms non UTF-8 : python-mpv encode les chaînes en UTF-8 → `player._arg` passe ces noms-là en octets
    (loadfile, sub-add, capture) ; queue.json en `ensure_ascii` (sinon plus jamais enregistrée).
  - Listes : nom commençant par « # » écrit « ./# … » ; décodage ligne par ligne (un nom latin-1 dans un
    .m3u8) ; UTF-16 de Windows reconnu au BOM. Réglages : repeat inconnu → « consecutive », features : vrais
    booléens seulement.
  - Interface : menu principal / clic droit ouverts en plein écran → barres gardées (`_menu_open`) ; barre de
    progression tenue = `Gtk.EventControllerLegacy` (le GestureClick recevait « stopped » aussitôt) ;
    ↑ ↓ Début Fin dans la file (`_on_list_key`, en capture : sinon le volume) ; « _ » doublé dans les noms
    de pistes (Gio.Menu) ; OpenGL indisponible → un seul message (`_gl_failed`).
  - MPRIS : `Seeked` pour tout saut (événement « seeked » du contrôleur, reprise comprise), SetPosition hors
    [0, durée] ignoré, Fullscreen depuis l'image dans l'image par `toggle_fullscreen`, coche de vitesse suivie.
  - Laissé : file de plusieurs milliers d'éléments reconstruite d'un bloc (Gtk.ListBox, ~1,4 s pour 5000).
- Chasse de décembre 2026 (tests `HuntTest`, `test_mixed_folder`, `test_quick_next_sends_last_only`) :
  - Changement de fichier : position, durée, fin et métadonnées encore en file parlent de l'ANCIEN fichier.
    `Player.loading` (de `load` au « file-loaded » du bon numéro d'entrée) les écarte (`_drop_stale`) puis les relit ;
    `_remember_position` ne note rien pendant ce temps. Avant : « Suivant » deux fois → la vidéo du milieu notée vue,
    reprise perdue. Saut demandé pendant l'ouverture : mpv le refuse → retenu (`_seek_on_load`). Diffusion : `CastSession.expect`, un envoi à la fois et seulement le dernier (`_cast_seq`).
  - Générique passé = `Controller.mark_finished` (épisode vu, même avec un générique de plus de 5 %).
  - Durée de générique apprise : clé = série du NOM DE FICHIER (`library.show_of_file`), sinon le dossier.
  - `common.translate` : translate_coordinates rend (x, y) ou (ok, x, y) selon PyGObject — glisser une ligne de la file
    ne marchait pas sur Zorin. Ne jamais dépaqueter son résultat directement.
  - Ctrl+Q : `MainWindow.remember_size`, comme la croix.
- Application par défaut (Préférences → Général, demande de Tof, comme l'interrupteur d'Odysseus) : `defaultapp.py`
  (même module dans Calypso, Nausicaa et Télémaque, seuls `TYPES` changent) — activé : `set_default_app` sur
  chaque type (alias de mimeapps.list compris, lignes de « <bureau>-mimeapps.list » retirées, repris
  d'Odysseus), application d'avant notée par type (`previous_defaults`) ; coupé : elle revient, sinon
  `reset_type_associations` + nos lignes retirées. État = celui du système (`MAIN`). Grisé sans lanceur
  installé (lancé depuis les sources). Testé : `test_defaultapp` (vrais mimeapps.list, processus à part : GIO
  garde les dossiers XDG du premier usage ; lanceur copié avec Exec=true, GIO ignore un Exec introuvable).
  Types : les VIDÉOS du lanceur seulement ; audio et listes de lecture restent à Ithaca (choix de Tof).

## Tests

```sh
python3.12 -m unittest discover -s tests            # moteur (vrai mpv, vo/ao factices)
dbus-run-session -- python3.12 -m unittest discover -s tests   # + MPRIS (vrai client D-Bus)
xvfb-run -a python3.12 tests/ui_keyboard.py         # raccourcis sur vrais claviers us / de / fr (xdotool)
xvfb-run -a -s "-screen 0 1280x800x24" python3.12 tests/ui_menu.py   # menu de l'image, vrais clics (xdotool, openbox)
xvfb-run -a -s "-screen 0 1280x800x24" python3.12 tests/ui_smoke.py   # doit finir par « Aucune erreur. »
LANGUAGE=en … ; LANGUAGE=de …
python3 -m pyflakes nausicaa tests tools
```

ui_smoke lance openbox s'il existe (plein écran et réduction passent par le gestionnaire de fenêtres ;
sans lui, réduction simulée). Vidéos de test : `tests/media.py` (ffmpeg, x264 ultrafast).
Captures : `Gtk.WidgetPaintable` de la FENÊTRE peut rendre une image en retard (barre flottante
absente alors qu'elle est affichée) ; pour une capture fidèle, `import -window root` (ImageMagick)
sous Xvfb + openbox.

## Publication (comme Ithaca)

PPA `ppa:nourpon/nausicaa` (https://launchpad.net/~nourpon/+archive/ubuntu/nausicaa, créé par Tof) :
`tools/ppa.sh` chez Tof. Nouvelle version : version dans `nausicaa/__init__.py`, `debian/nausicaa.1`,
`<release>` de la fiche AppStream, entrée de `debian/changelog` (« X~noble1 », date RÉELLE du jour —
`date -R` —, plus récente que l'entrée d'avant : des dates inventées dans le désordre ont valu à la 1.0.1 un
`latest-debian-changelog-entry-without-new-date` de lintian, sans bloquer Launchpad), commit « Version X »,
push sur main (le workflow `release-deb.yml` publie le .deb dans les Releases), puis Tof lance
`tools/ppa.sh`.

Site de présentation (`site/index.html`, anglais, tons orangés pour se distinguer d'Odysseus (bleu) et
d'Ithaca (violet), même gabarit) : https://tofmicro.pages-perso.free.fr/Nausicaa/, envoyé par FTP à la fin
de `tools/ppa.sh` via `tools/site.sh` (repris d'Ithaca : lftp, ~/.netrc de Tof, `--transfer-all`, jamais de
suppression ; `--essai` montre sans envoyer). Version dans la pastille et l'accroche (« v0.1.1 »,
« Version 0.1.1 ») : à tenir à jour. Captures de `site/img/` en anglais, sombre sauf `light.png` :
`LANGUAGE=en xvfb-run -a -s "-screen 0 1280x800x24" python3.12 tools/screenshot.py site/img/NOM.png [options]`
— dark (`--dark --playlist`), light (`--playlist`), fullscreen (`--dark --fullscreen --volume`, écran réel
1280×800), welcome (`--dark --welcome`), features (`--dark --prefs=features`) ; `icon.svg` = icône couleur.
Vidéos de démonstration : série « Phaeacia » (fractales de Mandelbrot), image arrêtée à 0:09 de l'épisode 2.
Captures du SITE (idée de Tof, plus vivant que des fractales) : `--source=` Big Buck Bunny 1080p
(download.blender.org/demo/movies/BBB/bbb_sunflower_1080p_30fps_normal.mp4.zip, © 2008 Blender Foundation,
CC BY 3.0 : crédit obligatoire, en bas du site et sous la capture principale), découpé en six extraits
(`BBB_CUTS`) — dark / light : brigands (épisode 2) ; fullscreen : écureuil volant (`--episode=6`) ; pip :
papillon (`--episode=3`) ; `--delay=6000` (découpage plus long). Pas le lapin de face, vu partout.
Extraits sans métadonnées (`-map_metadata -1` : sinon le titre du film entier, « Big Buck Bunny, Sunflower
version », remplaçait le nom de l'épisode — fonctionnalité file_titles). Bibliothèque : Reprendre montre un épisode
commencé, un film, et « À suivre : S01E02 » (épisode fini, `demo_history`).
Captures du README (`docs/captures/`, en français comme Odysseus / Ithaca, mêmes extraits, `LANGUAGE=fr`) :
lecture (sombre + file), clair, plein-ecran (`--episode=6`), image-dans-l-image (`--episode=3`, fenêtre
découpée), fonctionnalites (`--prefs=features --size=1000x680`), accueil (`--welcome`). Crédit CC BY en bas
du README.
`site/img/pip.png` : `--dark --pip` (écran réel, commandes au survol) puis la petite fenêtre découpée (zone
non noire de la capture) ; posée sur un faux coin de bureau en CSS (`.desk`, section `#pip`).
Paquet vérifié ici : dpkg-buildpackage, lintian sans remarque, appstreamcli validate (note pédante).
