import logging
import os

from version import __version__

log = logging.getLogger(__name__)
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QIcon, QPalette, QColor, QDesktopServices, QFont, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QSplitter, QStatusBar, QSystemTrayIcon, QVBoxLayout,
    QWidget, QStackedWidget, QPushButton, QFormLayout, QToolButton, QWidgetAction,
    QSlider, QDialog, QTextEdit, QSpinBox, QDialogButtonBox, QScrollArea, QFrame,
    QDockWidget, QMessageBox, QFileDialog, QListWidget, QListWidgetItem
)

from adif_log import (AdifLog, NEW_BAND, NEW_CALL, NEW_COUNTRY, WORKED,
                      default_adif_path)
from alerts_audio import AlertSounds
from geo import (maidenhead_to_latlon, haversine_km, initial_bearing,
                 maidenhead_square_center, sunrise_sunset)
from map_view import MapView, valid_call
from models import BANDS, Spot, parse_alert_entries, spot_matches_alert
from providers.spothole import SpotholeProvider, XotaProvider
from satellite_passes import find_passes
from satellite_passes_dialog import SatellitePassesDialog
from solar_dashboard import SolarDashboard
from satellite_provider import SatelliteProvider, SatelliteTLE
from spot_list import SpotList
from wsjtx_listener import WSJTXListener
from psk_provider import PSKReporterProvider
from push_notify import PushNotifier, alert_text, calling_text
from rig_control import RigClient, RigError, hamlib_mode
from update_check import UpdateChecker


class _RigResult(QObject):
    """Ponte thread→GUI per l'esito della sintonizzazione."""
    done = Signal(object)


class _PushResult(QObject):
    """Ponte thread→GUI per l'esito della prova push."""
    done = Signal(object)


class _BridgeResult(QObject):
    """Ponte thread→GUI per l'esito dell'installazione del ponte autonomo."""
    done = Signal(object)


def _asset_path(name: str) -> str:
    """Percorso di una risorsa, sia in sviluppo sia nel pacchetto PyInstaller."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


APP_ICON = _asset_path("icon.png")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

CONTINENTS = [
    ("Tutti", None), ("Europa", "EU"), ("Nord America", "NA"),
    ("Sud America", "SA"), ("Asia", "AS"), ("Africa", "AF"),
    ("Oceania", "OC"), ("Antartide", "AN"),
]

# QSY rapidi per banda (frequenze di dial più usate, kHz).
# I modi digitali vengono inviati alla radio come USB-D (PKTUSB).
QSY_PRESETS = {
    "FT8": {"160m": 1842.0, "80m": 3573.0, "60m": 5357.0, "40m": 7074.0,
            "30m": 10136.0, "20m": 14074.0, "17m": 18100.0, "15m": 21074.0,
            "12m": 24915.0, "10m": 28074.0, "6m": 50280.0},
    "FT4": {"160m": 1847.5, "80m": 3575.0, "60m": 5357.5, "40m": 7047.5,
            "30m": 10140.0, "20m": 14080.0, "17m": 18104.0, "15m": 21080.0,
            "12m": 24919.0, "10m": 28080.0, "6m": 50318.0},
    "CW": {"160m": 1830.0, "80m": 3530.0, "40m": 7020.0, "30m": 10118.0,
           "20m": 14020.0, "17m": 18086.0, "15m": 21025.0, "12m": 24895.0,
           "10m": 28040.0, "6m": 50100.0},
}


def make_qsy_spot(band: str, mode: str):
    """Spot sintetico per un QSY rapido (riusa il percorso di sintonia)."""
    return Spot(
        spotter="", dx_call=f"{band} {mode}",
        freq_khz=QSY_PRESETS[mode][band], mode=mode,
        comment="QSY rapido", timestamp=datetime.now(timezone.utc),
        source="qsy")

class MainWindow(QMainWindow):
    REFRESH_MS = 60_000
    ALERT_CHECK_MS = 10_000
    SOLAR_REFRESH_MS = 30 * 60 * 1000
    SATELLITE_REFRESH_MS = 6 * 60 * 60 * 1000
    SPOT_TTL_SECONDS = 30 * 60
    MAX_SPOTS_IN_MEMORY = 1000

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"DX Cluster Map v{__version__}")
        self.resize(1400, 850)

        # --- Stato ---
        self.provider = SpotholeProvider()
        self.sota_provider = XotaProvider("SOTA")
        self.pota_provider = XotaProvider("POTA")
        self.sat_provider = SatelliteProvider()
        self.all_spots = []
        self.current_mode = None
        self.current_continent = None
        self._map_ready = False   # True quando la pagina Leaflet è pronta
        self.last_refresh_ts = None
        self._notified_ids = set()
        self.current_spot_detail = None
        self.distance_unit = "km"

        # Log ADIF per worked-before e avvisi sonori/vocali
        self.adif = AdifLog()
        self.adif_path = (QSettings().value("log/adif_path", "", type=str)
                          or default_adif_path())
        self.alert_sounds = AlertSounds(self)
        self.passes_dialog = None

        # Controllo radio via rigctld (condiviso con WSJT-X/WavelogGate)
        self.rig_bridge = _RigResult(self)
        self.rig_bridge.done.connect(self._on_rig_result)
        self._rig_busy = False

        # Controllo nuove release (solo avviso, nessun download automatico)
        self.update_checker = UpdateChecker(__version__, self)
        self.update_checker.update_available.connect(
            self._on_update_available)

        # Notifiche push sul telefono (Telegram/ntfy) per gli alert
        self.push_notifier = PushNotifier()
        self.push_bridge = _PushResult(self)
        self.push_bridge.done.connect(self._on_push_test_result)
        self.bridge_bridge = _BridgeResult(self)
        self.bridge_bridge.done.connect(self._on_bridge_install_result)

        # Sorgente dati: "cluster" (Spothole), "wsjtx" (UDP locale) o "pskr"
        self.data_source = "cluster"
        # Momenti dei cambi sorgente: diventano righe rosse di separazione
        # nella lista spot (sopra il blocco nuovo, sotto quello precedente).
        self._source_switches = []
        # Aggiornamento lista differito durante i burst di decodifiche WSJT-X
        self._filter_refresh_pending = False
        self.wsjtx_listener = None
        self.wsjtx_last_status = {}
        self.pskr_provider = PSKReporterProvider(
            QSettings().value("user/pskr_receiver", "IZ0FIU", type=str))
        self.pskr_timer = QTimer(self)
        self.pskr_timer.setInterval(10 * 60 * 1000)  # ~1 query ogni 10 min (limite PSKR)
        self.pskr_timer.timeout.connect(self._on_pskr_timer)
        self._pskr_backoff_min = 0  # minuti extra prima del prossimo polling
        
        # Stato satelliti
        self.all_tles = []
        self.sat_checkboxes = {}
        self.selected_sats = set()
        self._aos_notified = set()

        # Stato locator
        self.user_lat = None
        self.user_lng = None
        self._last_applied_locator = ""
        self.locator_status_label = QLabel("")
        self.locator_status_label.setStyleSheet("color: #888; font-size: 11px;")

        # --- Banner di errore ---
        self.error_banner = QLabel()
        self.error_banner.setStyleSheet(
            "background-color: #dc3545; color: white; padding: 8px; "
            "font-weight: bold; border-radius: 4px;"
        )
        self.error_banner.setAlignment(Qt.AlignCenter)
        self.error_banner.hide()

        # --- Tray Icon ---
        self.tray_icon = QSystemTrayIcon(QIcon(APP_ICON), self)
        self.tray_icon.setToolTip("DX Cluster Map")
        self.tray_menu = QMenu()
        exit_action = QAction("Esci", self)
        exit_action.triggered.connect(QApplication.instance().quit)
        self.tray_menu.addAction(exit_action)
        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.show()

        # --- Mappa ---
        self.map = MapView()

        # --- Dock: Spot (sinistro) e Dettaglio (destro) ---
        self.dock_spot = QDockWidget("Spot", self)
        self.dock_spot.setObjectName("dockSpot")
        self.dock_spot.setFeatures(
            QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetClosable)
        self.page_list = self._build_list_page()
        self.dock_spot.setWidget(self.page_list)
        self.addDockWidget(Qt.LeftDockWidgetArea, self.dock_spot)

        self.dock_detail = QDockWidget("Dettaglio stazione", self)
        self.dock_detail.setObjectName("dockDetail")
        self.dock_detail.setFeatures(
            QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetClosable)
        self.page_detail = self._build_detail_page()
        self.dock_detail.setWidget(self.page_detail)
        self.addDockWidget(Qt.RightDockWidgetArea, self.dock_detail)
        self.dock_detail.hide()

        # --- Layout principale: banner errori + barra filtri + mappa ---
        main_widget = QWidget()
        main_layout = QVBoxLayout(main_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        main_layout.addWidget(self.error_banner)
        main_layout.addWidget(self._build_filter_bar())
        main_layout.addWidget(self.map, 1)

        self.setCentralWidget(main_widget)
        self._build_menus()
        self.setStatusBar(QStatusBar())
        self._build_statusbar()

        # --- Ripristino impostazioni e Connessioni ---
        self._restore_settings()
        self._connect_signals()

        # --- Timer ---
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(self.REFRESH_MS)

        self.second_timer = QTimer(self)
        self.second_timer.timeout.connect(self._update_status)
        self.second_timer.start(1000)

        self.alert_timer = QTimer(self)
        self.alert_timer.timeout.connect(self._check_alerts)
        self.alert_timer.start(self.ALERT_CHECK_MS)

        # Ricarica automatica del log ADIF quando il file cambia (WSJT-X lo
        # aggiorna a ogni QSO registrato).
        self.adif_timer = QTimer(self)
        self.adif_timer.timeout.connect(self._check_adif_changed)
        self.adif_timer.start(60_000)

        self.solar_timer = QTimer(self)
        self.solar_timer.timeout.connect(self._update_solar)
        self.solar_timer.start(self.SOLAR_REFRESH_MS)
        QTimer.singleShot(1000, self._update_solar)

        self.sat_timer = QTimer(self)
        self.sat_timer.timeout.connect(self._update_satellites)
        self.sat_timer.start(self.SATELLITE_REFRESH_MS)
        QTimer.singleShot(2000, self._update_satellites)

        # Avvisi di passaggio satellite (AOS) ogni minuto
        self.aos_timer = QTimer(self)
        self.aos_timer.timeout.connect(self._check_satellite_aos)
        self.aos_timer.start(60_000)
        QTimer.singleShot(20_000, self._check_satellite_aos)

        self.map.loadFinished.connect(self._on_map_loaded)

    # ---------- Costruzione UI ----------
    def _build_list_page(self):
        """Contenuto del dock Spot: dashboard solare + lista spot."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)

        self.solar_dashboard = SolarDashboard()
        layout.addWidget(self.solar_dashboard)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addStretch(1)
        self.btn_clear_spots = QPushButton("🧹 Pulisci elenco")
        self.btn_clear_spots.setToolTip(
            "Svuota l'elenco degli spot ricevuti e la mappa.\n"
            "In modalità WSJT-X l'elenco riparte dalle nuove decodifiche;\n"
            "nel Cluster dal prossimo aggiornamento (60 s).")
        self.btn_clear_spots.clicked.connect(self._clear_spot_list)
        actions.addWidget(self.btn_clear_spots)
        layout.addLayout(actions)

        self.spot_list = SpotList()
        layout.addWidget(self.spot_list, 1)
        return page

    def _clear_spot_list(self):
        """Pulisce elenco e mappa: si riparte da zero con le nuove ricezioni."""
        self.all_spots = []
        self._source_switches = []
        self._notified_ids.clear()
        self.current_spot_detail = None
        self._apply_filter()
        self.statusBar().showMessage(
            "Elenco ripulito: in attesa di nuove ricezioni", 4000)
        log.info("Elenco spot ripulito manualmente")

    def _labeled_field(self, text, widget):
        """Campo con etichetta sopra il controllo: la barra si spiega da sola."""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(1)
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        v.addWidget(label)
        v.addWidget(widget)
        return box

    def _build_filter_bar(self):
        """Barra di filtri rapida sopra la mappa, con etichette esplicite."""
        bar = QWidget()
        bar.setObjectName("filterBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(8, 4, 8, 6)
        h.setSpacing(8)

        # Sorgente dati (41): Cluster, WSJT-X o PSK Reporter
        self.source_combo = QComboBox()
        self.source_combo.addItem("Cluster (Spothole)", userData="cluster")
        self.source_combo.addItem("WSJT-X (UDP locale)", userData="wsjtx")
        self.source_combo.addItem("PSK Reporter (ricezioni)", userData="pskr")
        self.source_combo.addItem("SOTA (attivazioni)", userData="sota")
        self.source_combo.addItem("POTA (attivazioni)", userData="pota")
        self.source_combo.setMinimumWidth(170)
        self.source_combo.setToolTip(
            "Cluster: dati Spothole — WSJT-X: decodifiche via UDP locale — "
            "PSK Reporter: le tue ricezioni caricate da WSJT-X (richiede la spunta "
            "\"Abilita rilevamento PSK Reporter\" in WSJT-X) — "
            "SOTA/POTA: attivazioni via Spothole (doppio clic per sintonizzare)"
        )
        h.addWidget(self._labeled_field("Modalità operativa", self.source_combo))

        # Filtro Bande
        self.band_btn = QToolButton()
        self.band_btn.setText("Tutte")
        self.band_btn.setPopupMode(QToolButton.InstantPopup)
        self.band_btn.setToolTip("Bande da mostrare sulla mappa")
        self.band_menu = QMenu(self.band_btn)

        action_all = self.band_menu.addAction("Seleziona tutte")
        action_all.triggered.connect(self._select_all_bands)
        action_none = self.band_menu.addAction("Deseleziona tutte")
        action_none.triggered.connect(self._select_no_bands)
        self.band_menu.addSeparator()

        widget_cb = QWidget()
        layout_cb = QVBoxLayout(widget_cb)
        layout_cb.setContentsMargins(5, 5, 5, 5)
        layout_cb.setSpacing(2)

        self.band_checkboxes = {}
        for name, _low, _high in BANDS:
            cb = QCheckBox(name)
            cb.setChecked(True)
            cb.stateChanged.connect(self._on_band_selection_changed)
            layout_cb.addWidget(cb)
            self.band_checkboxes[name] = cb

        widget_action = QWidgetAction(self.band_menu)
        widget_action.setDefaultWidget(widget_cb)
        self.band_menu.addAction(widget_action)
        self.band_btn.setMenu(self.band_menu)
        h.addWidget(self._labeled_field("Bande", self.band_btn))

        # Menu Satelliti (inizialmente vuoto, si popola dopo il fetch)
        self.sat_btn = QToolButton()
        self.sat_btn.setText("Nessuno")
        self.sat_btn.setPopupMode(QToolButton.InstantPopup)
        self.sat_btn.setToolTip("Satelliti da mostrare sulla mappa")
        self.sat_menu = QMenu(self.sat_btn)
        self.sat_btn.setMenu(self.sat_menu)
        h.addWidget(self._labeled_field("Satelliti", self.sat_btn))

        # Filtro Modo
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Tutti", userData=None)
        self.mode_combo.addItem("CW", userData="CW")
        self.mode_combo.addItem("Fonia", userData="PHONE")
        self.mode_combo.addItem("Digitale", userData="DIGITAL")
        self.mode_combo.setMinimumWidth(110)
        h.addWidget(self._labeled_field("Modi", self.mode_combo))

        # Filtro Continente
        self.cont_combo = QComboBox()
        for label, code in CONTINENTS:
            self.cont_combo.addItem(label, userData=code)
        self.cont_combo.setMinimumWidth(130)
        h.addWidget(self._labeled_field("Spot da", self.cont_combo))

        # Target locator (16): analisi della rotta
        self.target_edit = QLineEdit()
        self.target_edit.setPlaceholderText("es. KM04")
        self.target_edit.setMaxLength(6)
        self.target_edit.setFixedWidth(110)
        self.target_edit.setToolTip("Locator di destinazione per l'analisi della rotta")
        self.target_info = QLabel("")
        self.target_info.setStyleSheet("color: #888; font-size: 11px;")
        self.target_info.setWordWrap(False)
        tgt_box = QWidget()
        tgt_h = QHBoxLayout(tgt_box)
        tgt_h.setContentsMargins(0, 0, 0, 0)
        tgt_h.setSpacing(6)
        tgt_h.addWidget(self.target_edit)
        tgt_h.addWidget(self.target_info)
        h.addWidget(self._labeled_field("Rotta verso", tgt_box))

        # Alert
        self.alert_edit = QLineEdit()
        self.alert_edit.setPlaceholderText("nominativi, separati da virgola")
        self.alert_edit.setFixedWidth(190)
        self.alert_edit.setToolTip("Evidenzia ed avvisa per questi nominativi (Ctrl+F)")
        h.addWidget(self._labeled_field("Avvisi", self.alert_edit))

        h.addStretch(1)
        self.source_status_label = QLabel("")
        self.source_status_label.setStyleSheet("color: #888; font-size: 11px;")
        h.addWidget(self.source_status_label)
        self._build_settings_dialog()
        return bar

    def _build_settings_dialog(self):
        """Dialogo ⚙ Impostazioni: sezioni a schede laterali."""
        self.settings_dialog = QDialog(self)
        self.settings_dialog.setWindowTitle("Impostazioni")
        self.settings_dialog.resize(780, 580)

        outer = QVBoxLayout(self.settings_dialog)
        body = QHBoxLayout()
        outer.addLayout(body, 1)

        self.settings_list = QListWidget()
        self.settings_list.setFixedWidth(170)
        self.settings_list.setUniformItemSizes(True)
        body.addWidget(self.settings_list)

        self.settings_stack = QStackedWidget()
        body.addWidget(self.settings_stack, 1)

        self.settings_pages = {}
        self._settings_page_keys = []
        self.settings_list.currentRowChanged.connect(
            self._on_settings_page_changed)

        # --- Stazione ---
        form = self._settings_page("stazione", "Stazione")
        self.locator_edit = QLineEdit()
        self.locator_edit.setPlaceholderText("es. JN45")
        self.locator_edit.setMaxLength(6)
        form.addRow("Locator:", self.locator_edit)
        form.addRow(self.locator_status_label)

        self.callsign_edit = QLineEdit()
        self.callsign_edit.setMaxLength(16)
        self.callsign_edit.setPlaceholderText("es. IZ0FIU")
        self.callsign_edit.setToolTip(
            "Il tuo nominativo: serve a riconoscere le stazioni che ti chiamano "
            "e a personalizzare gli avvisi vocali")
        form.addRow("Nominativo:", self.callsign_edit)

        self.unit_combo = QComboBox()
        self.unit_combo.addItem("km", userData="km")
        self.unit_combo.addItem("miglia", userData="mi")
        form.addRow("Unità distanza:", self.unit_combo)
        form.addRow(self._settings_hint(
            "Il nominativo e il locator servono per distanze, rotta e avvisi."))

        # --- Log ADIF ---
        form = self._settings_page("adif", "Log ADIF")
        adif_row = QWidget()
        adif_layout = QHBoxLayout(adif_row)
        adif_layout.setContentsMargins(0, 0, 0, 0)
        self.adif_path_edit = QLineEdit()
        self.adif_path_edit.setPlaceholderText(
            "es. ~/.local/share/WSJT-X/wsjtx_log.adi")
        self.adif_path_edit.setToolTip(
            "Log ADIF di WSJT-X: gli spot già a log vengono marcati B4 e i "
            "nuovi DXCC/bande sono evidenziati")
        adif_layout.addWidget(self.adif_path_edit, 1)
        self.adif_browse_btn = QPushButton("Sfoglia…")
        self.adif_browse_btn.clicked.connect(self._browse_adif)
        adif_layout.addWidget(self.adif_browse_btn)
        form.addRow("File ADIF:", adif_row)

        self.adif_status_label = QLabel("")
        self.adif_status_label.setStyleSheet("color: #8d9099; font-size: 11px;")
        self.adif_status_label.setWordWrap(True)
        form.addRow(self.adif_status_label)
        form.addRow(self._settings_hint(
            "Gli spot già a log vengono marcati B4; i nuovi DXCC o bande "
            "sono evidenziati."))

        # --- Avvisi ---
        form = self._settings_page("avvisi", "Avvisi")
        self.sound_cb = QCheckBox("Segnale sonoro")
        self.voice_cb = QCheckBox("Voce (sintesi vocale)")
        form.addRow(self.sound_cb)
        form.addRow(self.voice_cb)

        self.voice_engine_combo = QComboBox()
        self.voice_engine_combo.addItem("Sistema (voce del sistema)",
                                        userData="system")
        piper_label = "Piper — Serena (naturale)"
        if not AlertSounds.piper_available():
            piper_label += " — non disponibile"
        self.voice_engine_combo.addItem(piper_label, userData="piper")
        self.voice_engine_combo.setToolTip(
            "Voce neurale Serena: più naturale e comprensibile.\n"
            "Funziona offline; se non è inclusa nel pacchetto viene usata\n"
            "la voce di sistema.")
        self.voice_engine_combo.currentIndexChanged.connect(
            self._on_voice_engine_changed)
        form.addRow("Tipo di voce:", self.voice_engine_combo)

        self.voice_engine_status = QLabel("")
        self.voice_engine_status.setStyleSheet(
            "color: #8d9099; font-size: 11px;")
        self.voice_engine_status.setWordWrap(True)
        form.addRow(self.voice_engine_status)
        self._update_voice_engine_status()

        audio_row = QWidget()
        audio_layout = QHBoxLayout(audio_row)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.addWidget(QLabel("Volume:"))
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(70)
        self.volume_slider.setToolTip("Volume degli avvisi sonori")
        audio_layout.addWidget(self.volume_slider, 1)
        self.audio_test_btn = QPushButton("Prova")
        self.audio_test_btn.clicked.connect(self._test_audio)
        audio_layout.addWidget(self.audio_test_btn)
        form.addRow(audio_row)
        form.addRow(self._settings_hint(
            "Gli alert per nominativo si impostano nella barra sopra la mappa "
            "o da Filtri → Modifica alert."))

        form.addRow(QLabel("Avvisi sul telefono (push)"))
        self.telegram_cb = QCheckBox("Telegram")
        self.telegram_cb.setToolTip(
            "Invia gli alert come messaggi di un bot Telegram.\n"
            "Apri @BotFather, crea un bot con /newbot e incolla qui il token;\n"
            "poi avvia la chat col bot (tasto Avvia). Il chat ID viene\n"
            "rilevato automaticamente alla prima Prova.")
        form.addRow(self.telegram_cb)

        tg_row = QWidget()
        tg_layout = QHBoxLayout(tg_row)
        tg_layout.setContentsMargins(0, 0, 0, 0)
        self.telegram_token_edit = QLineEdit()
        self.telegram_token_edit.setPlaceholderText("token del bot")
        self.telegram_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        tg_layout.addWidget(QLabel("Token:"))
        tg_layout.addWidget(self.telegram_token_edit, 1)
        tg_layout.addWidget(QLabel("Chat ID:"))
        self.telegram_chat_edit = QLineEdit()
        self.telegram_chat_edit.setPlaceholderText("(auto)")
        self.telegram_chat_edit.setMaximumWidth(110)
        tg_layout.addWidget(self.telegram_chat_edit)
        form.addRow(tg_row)

        self.ntfy_cb = QCheckBox("ntfy")
        self.ntfy_cb.setToolTip(
            "Invia gli alert come notifiche dell'app ntfy.\n"
            "Installa ntfy sul telefono e abbonati a un topic lungo e\n"
            "casuale (es. dxcm-9f3ka82xz): quel nome è la tua chiave.")
        form.addRow(self.ntfy_cb)

        ntfy_row = QWidget()
        ntfy_layout = QHBoxLayout(ntfy_row)
        ntfy_layout.setContentsMargins(0, 0, 0, 0)
        ntfy_layout.addWidget(QLabel("Topic:"))
        self.ntfy_topic_edit = QLineEdit()
        self.ntfy_topic_edit.setPlaceholderText("es. dxcm-9f3ka82xz")
        ntfy_layout.addWidget(self.ntfy_topic_edit, 1)
        ntfy_layout.addWidget(QLabel("Server:"))
        self.ntfy_server_edit = QLineEdit("https://ntfy.sh")
        self.ntfy_server_edit.setMaximumWidth(150)
        ntfy_layout.addWidget(self.ntfy_server_edit)
        form.addRow(ntfy_row)

        push_row = QWidget()
        push_layout = QHBoxLayout(push_row)
        push_layout.setContentsMargins(0, 0, 0, 0)
        push_layout.addStretch(1)
        self.push_test_btn = QPushButton("Prova push")
        self.push_test_btn.clicked.connect(self._test_push)
        push_layout.addWidget(self.push_test_btn)
        form.addRow(push_row)

        self.push_status_label = QLabel(
            "Le push partono solo con un canale abilitato e salvato (OK).")
        self.push_status_label.setStyleSheet(
            "color: #8d9099; font-size: 11px;")
        self.push_status_label.setWordWrap(True)
        form.addRow(self.push_status_label)
        form.addRow(self._settings_hint(
            "Il PC deve restare acceso con l'app aperta: la notifica arriva "
            "sul telefono in pochi secondi, ovunque ti trovi."))

        # --- Filtri ---
        form = self._settings_page("filtri", "Filtri")
        self.new_spots_cb = QCheckBox("Mostra solo gli spot nuovi")
        self.new_spots_cb.setToolTip(
            "Nasconde gli spot più vecchi del limite indicato qui sotto.")
        form.addRow(self.new_spots_cb)

        age_widget = QWidget()
        ah = QHBoxLayout(age_widget)
        ah.setContentsMargins(0, 0, 0, 0)
        ah.addWidget(QLabel("Età massima:"))
        self.age_slider = QSlider(Qt.Horizontal)
        self.age_slider.setRange(1, 30)
        self.age_slider.setValue(5)
        self.age_slider.setToolTip("Età massima degli spot \"nuovi\" (minuti)")
        ah.addWidget(self.age_slider, 1)
        self.age_label = QLabel("5m")
        ah.addWidget(self.age_label)
        form.addRow(age_widget)

        alert_row = QWidget()
        alert_layout = QHBoxLayout(alert_row)
        alert_layout.setContentsMargins(0, 0, 0, 0)
        self.alert_settings_btn = QPushButton("🔔 Modifica alert…")
        self.alert_settings_btn.clicked.connect(self._focus_alert_edit)
        alert_layout.addWidget(self.alert_settings_btn)
        alert_layout.addStretch(1)
        form.addRow("Alert:", alert_row)
        form.addRow(self._settings_hint(
            "Banda, modo e continente si scelgono nella barra dei filtri "
            "sopra la mappa. Queste modifiche si applicano subito, anche "
            "senza premere OK."))

        # --- Radio ---
        form = self._settings_page("radio", "Radio (Hamlib)")
        self.rig_cb = QCheckBox(
            "Sintonizza la radio con doppio clic sugli spot")
        self.rig_cb.setToolTip(
            "Usa un rigctld già in ascolto (lo stesso di WSJT-X e WavelogGate).\n"
            "Il doppio clic invia solo la frequenza; la radio non viene "
            "sintonizzata se è in trasmissione.")
        form.addRow(self.rig_cb)

        rig_row = QWidget()
        rig_layout = QHBoxLayout(rig_row)
        rig_layout.setContentsMargins(0, 0, 0, 0)
        rig_layout.addWidget(QLabel("Server:"))
        self.rig_host_edit = QLineEdit("127.0.0.1")
        self.rig_host_edit.setMaximumWidth(150)
        rig_layout.addWidget(self.rig_host_edit)
        rig_layout.addWidget(QLabel("Porta:"))
        self.rig_port_spin = QSpinBox()
        self.rig_port_spin.setRange(1024, 65535)
        self.rig_port_spin.setValue(4532)
        self.rig_port_spin.setMaximumWidth(90)
        rig_layout.addWidget(self.rig_port_spin)
        self.rig_test_btn = QPushButton("Prova")
        self.rig_test_btn.clicked.connect(self._test_rig)
        rig_layout.addWidget(self.rig_test_btn)
        rig_layout.addStretch(1)
        form.addRow("rigctld:", rig_row)

        self.rig_mode_cb = QCheckBox(
            "Imposta anche il modo (USB-D/CW/FM…), non solo la frequenza")
        self.rig_mode_cb.setToolTip(
            "Con WSJT-X è preferibile lasciarlo disattivato: il modo Data/Pkt "
            "viene gestito dal programma digitale. I modi digitali usano USB-D.")
        form.addRow(self.rig_mode_cb)

        self.rig_reply_cb = QCheckBox(
            "Al doppio clic su una decodifica WSJT-X, invia anche il Reply")
        self.rig_reply_cb.setToolTip(
            "In modalità WSJT-X il doppio clic sintonizza la radio e invia "
            "a WSJT-X il Reply per quella stazione (come doppio clic nella "
            "sua finestra Band Activity).")
        form.addRow(self.rig_reply_cb)

        self.rig_status_label = QLabel("")
        self.rig_status_label.setStyleSheet("color: #8d9099; font-size: 11px;")
        self.rig_status_label.setWordWrap(True)
        form.addRow(self.rig_status_label)
        form.addRow(self._settings_hint(
            "Il doppio clic invia la frequenza; la radio non viene "
            "sintonizzata mentre trasmette."))

        # --- Sorgenti ---
        form = self._settings_page("sorgenti", "Sorgenti")
        self.pskr_edit = QLineEdit()
        self.pskr_edit.setMaxLength(16)
        self.pskr_edit.setText(QSettings().value(
            "user/pskr_receiver", "IZ0FIU", type=str))
        self.pskr_edit.setToolTip(
            "Nominativo ricevitore per la sorgente \"PSK Reporter\":\n"
            "le ricezioni caricate da WSJT-X con questa spunta attiva")
        form.addRow("Nominativo PSK Reporter:", self.pskr_edit)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(QSettings().value(
            "source/wsjtx_port", 2237, type=int))
        self.port_spin.setToolTip(
            "Porta UDP su cui l'app riceve le decodifiche di WSJT-X\n"
            "(Settings > Reporting > UDP Server di WSJT-X)"
        )
        form.addRow("Porta UDP WSJT-X:", self.port_spin)

        self.relay_edit = QLineEdit()
        self.relay_edit.setPlaceholderText("127.0.0.1:2238")
        self.relay_edit.setToolTip(
            "Inoltra a questi destinatari ogni datagramma ricevuto da WSJT-X,\n"
            "inalterato (host:porta, separati da virgola).\n"
            "Serve quando WSJT-X invia all'app ma un altro programma\n"
            "(es. WavelogGate) deve continuare a ricevere gli stessi dati:\n"
            "quel programma va però spostato su una porta diversa."
        )
        self.relay_edit.setText(QSettings().value(
            "source/relay_targets", "", type=str))
        form.addRow("Inoltra a:", self.relay_edit)

        bridge_row = QWidget()
        bridge_layout = QHBoxLayout(bridge_row)
        bridge_layout.setContentsMargins(0, 0, 0, 0)
        bridge_layout.addWidget(QLabel("Ponte autonomo:"))
        self.bridge_install_btn = QPushButton("Installa ponte autonomo…")
        self.bridge_install_btn.setToolTip(
            "Installa un piccolo ponte UDP indipendente da questa app "
            "(servizio di sistema su Linux, avvio automatico su Windows):\n"
            "il fine QSO di WSJT-X arriva a WavelogGate anche con "
            "DX Cluster Map chiusa.")
        self.bridge_install_btn.clicked.connect(self._install_bridge)
        bridge_layout.addWidget(self.bridge_install_btn)
        bridge_layout.addStretch(1)
        form.addRow(bridge_row)

        self.bridge_status_label = QLabel(
            "Il ponte autonomo inoltra anche a DX Cluster Map chiusa.")
        self.bridge_status_label.setStyleSheet(
            "color: #8d9099; font-size: 11px;")
        self.bridge_status_label.setWordWrap(True)
        form.addRow(self.bridge_status_label)

        # --- Aggiornamenti ---
        form = self._settings_page("aggiornamenti", "Aggiornamenti")
        self.updates_cb = QCheckBox(
            "Controlla le nuove versioni all'avvio")
        self.updates_cb.setToolTip(
            "Una richiesta a GitHub all'avvio; se c'è una nuova release "
            "compare un avviso con il link per scaricarla.")
        form.addRow(self.updates_cb)

        version_label = QLabel(f"Versione installata: v{__version__}")
        version_label.setStyleSheet("color: #8d9099; font-size: 11px;")
        form.addRow(version_label)
        form.addRow(self._settings_hint(
            "Il controllo non scarica nulla: apre solo la pagina della "
            "release nel browser. Puoi silenziarlo per una singola versione."))

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._apply_settings)
        btns.rejected.connect(self._cancel_settings)
        outer.addWidget(btns)

        self._show_settings_page(
            QSettings().value("ui/settings_page", "stazione", type=str))

    # ---------- Pagine delle Impostazioni ----------
    def _settings_page(self, key, title):
        """Crea una pagina del dialogo e la registra nella barra laterale."""
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(16, 14, 16, 14)
        form.setSpacing(9)
        heading = QLabel(title)
        heading.setStyleSheet("font-size: 15px; font-weight: bold;")
        form.addRow(heading)
        self.settings_list.addItem(QListWidgetItem(title))
        self.settings_stack.addWidget(page)
        self.settings_pages[key] = self.settings_stack.count() - 1
        self._settings_page_keys.append(key)
        return form

    @staticmethod
    def _settings_hint(text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color: #8d9099; font-size: 11px;")
        return label

    def _on_settings_page_changed(self, index):
        if not (0 <= index < self.settings_stack.count()):
            return
        self.settings_stack.setCurrentIndex(index)
        if index < len(self._settings_page_keys):
            QSettings().setValue(
                "ui/settings_page", self._settings_page_keys[index])

    def _show_settings_page(self, key):
        index = self.settings_pages.get(key, 0)
        self.settings_list.blockSignals(True)
        self.settings_list.setCurrentRow(index)
        self.settings_list.blockSignals(False)
        self.settings_stack.setCurrentIndex(index)
        QSettings().setValue("ui/settings_page", key)

    def _build_menus(self):
        mb = self.menuBar()

        # File
        m_file = mb.addMenu("&File")
        act_stats = QAction("📊 Statistiche", self)
        act_stats.triggered.connect(self._show_statistics)
        m_file.addAction(act_stats)
        act_reload_adif = QAction("🔄 Ricarica log ADIF", self)
        act_reload_adif.setShortcut(QKeySequence("F9"))
        act_reload_adif.triggered.connect(lambda: self._load_adif(notify=True))
        m_file.addAction(act_reload_adif)
        m_file.addSeparator()
        act_quit = QAction("Esci", self)
        act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        act_quit.triggered.connect(QApplication.instance().quit)
        m_file.addAction(act_quit)

        # Vista
        m_view = mb.addMenu("&Vista")
        self.theme_cb = QCheckBox("Tema scuro")
        self.legend_cb = QCheckBox("Legenda sulla mappa")
        self.heat_cb = QCheckBox("Heatmap")
        self.heat_cb.setToolTip("Densità di spot per quadrato griglia (26)")
        self.grayline_cb = QCheckBox("Grayline")
        self.grayline_cb.setChecked(True)
        for cb in (self.theme_cb, self.legend_cb, self.heat_cb, self.grayline_cb):
            self._add_menu_widget(m_view, cb)
        m_view.addSeparator()
        act_fullmap = QAction("Solo mappa (F11)", self)
        act_fullmap.triggered.connect(self._toggle_full_map)
        m_view.addAction(act_fullmap)

        # Filtri (solo filtri: le preferenze stanno in Impostazioni)
        m_filters = mb.addMenu("&Filtri")
        self.new_spots_action = QAction("Solo spot nuovi", self)
        self.new_spots_action.setCheckable(True)
        self.new_spots_action.toggled.connect(
            self._on_new_spots_action_toggled)
        m_filters.addAction(self.new_spots_action)
        self.age_action = QAction("Età massima: 5 min…", self)
        self.age_action.triggered.connect(
            lambda: self._open_settings_page("filtri"))
        m_filters.addAction(self.age_action)
        m_filters.addSeparator()
        act_alerts = QAction("🔔 Modifica alert… (Ctrl+F)", self)
        act_alerts.triggered.connect(self._focus_alert_edit)
        m_filters.addAction(act_alerts)
        m_filters.addSeparator()
        act_all_filters = QAction("Tutti i filtri…", self)
        act_all_filters.triggered.connect(
            lambda: self._open_settings_page("filtri"))
        m_filters.addAction(act_all_filters)

        # Radio
        m_radio = mb.addMenu("&Radio")
        self.rig_action = QAction("Sintonizza con doppio clic", self)
        self.rig_action.setCheckable(True)
        self.rig_action.toggled.connect(self._on_rig_action_toggled)
        m_radio.addAction(self.rig_action)
        act_tune = QAction("📻 Sintonizza spot selezionato", self)
        act_tune.triggered.connect(self._tune_current_spot)
        m_radio.addAction(act_tune)
        m_qsy = m_radio.addMenu("QSY rapidi")
        self.qsy_actions = {}
        for qmode in ("FT8", "FT4", "CW"):
            sub = m_qsy.addMenu(qmode)
            for band_name, _low, _high in BANDS:
                if band_name not in QSY_PRESETS[qmode]:
                    continue
                freq = QSY_PRESETS[qmode][band_name]
                act = sub.addAction(f"{band_name} — {freq:.1f} kHz")
                act.triggered.connect(
                    lambda _c=False, b=band_name, m=qmode:
                    self._quick_qsy(b, m))
                self.qsy_actions[(band_name, qmode)] = act
        m_radio.addSeparator()
        act_rig_test = QAction("Prova connessione…", self)
        act_rig_test.triggered.connect(self._open_rig_test)
        m_radio.addAction(act_rig_test)
        act_rig_settings = QAction("Impostazioni radio…", self)
        act_rig_settings.triggered.connect(
            lambda: self._open_settings_page("radio"))
        m_radio.addAction(act_rig_settings)

        # Satelliti
        m_sat = mb.addMenu("🛰 &Satelliti")
        act_sat_all = QAction("Seleziona tutti", self)
        act_sat_all.triggered.connect(self._select_all_sats)
        act_sat_none = QAction("Deseleziona tutti", self)
        act_sat_none.triggered.connect(self._select_no_sats)
        m_sat.addAction(act_sat_all)
        m_sat.addAction(act_sat_none)
        m_sat.addSeparator()
        act_sat_pick = QAction("Cerca e seleziona…", self)
        act_sat_pick.triggered.connect(self._open_sat_menu)
        m_sat.addAction(act_sat_pick)
        m_sat.addSeparator()
        act_sat_passes = QAction("📈 Passaggi e polar plot…", self)
        act_sat_passes.setShortcut(QKeySequence("F10"))
        act_sat_passes.triggered.connect(self._open_passes_dialog)
        m_sat.addAction(act_sat_passes)
        m_sat.addSeparator()
        self.aos_action = QAction("🔔 Avvisi di passaggio (AOS)", self)
        self.aos_action.setCheckable(True)
        self.aos_action.setChecked(True)
        self.aos_action.setToolTip(
            "Avvisa 10 minuti prima dell'AOS dei satelliti selezionati\n"
            "(suono/voce, notifica di sistema e push se attive)")
        self.aos_action.toggled.connect(self._on_aos_action_toggled)
        m_sat.addAction(self.aos_action)

        # Impostazioni
        m_settings = mb.addMenu("&Impostazioni")
        settings_pages = [
            ("Stazione…", "stazione"),
            ("Log ADIF…", "adif"),
            ("Avvisi…", "avvisi"),
            ("Filtri…", "filtri"),
            ("Radio…", "radio"),
            ("Sorgenti…", "sorgenti"),
            ("Aggiornamenti…", "aggiornamenti"),
        ]
        for label, key in settings_pages:
            act = QAction(label, self)
            act.triggered.connect(
                lambda _checked=False, k=key: self._open_settings_page(k))
            m_settings.addAction(act)
        m_settings.addSeparator()
        act_settings = QAction("⚙ Apri impostazioni…", self)
        act_settings.triggered.connect(self._open_settings)
        m_settings.addAction(act_settings)

        # Aiuto
        m_help = mb.addMenu("&Aiuto")
        act_about = QAction("Informazioni", self)
        act_about.triggered.connect(self._show_about)
        m_help.addAction(act_about)

    def _add_menu_widget(self, menu, widget):
        """Inserisce un widget (checkbox, slider…) dentro un menu."""
        action = QWidgetAction(menu)
        action.setDefaultWidget(widget)
        menu.addAction(action)

    def _open_sat_menu(self):
        self.sat_btn.showMenu()

    def _build_statusbar(self):
        self.status_adif = QLabel("Log ADIF: —")
        self.status_adif.setStyleSheet("color: #8d9099;")
        self.status_adif.setToolTip("QSO caricati dal log ADIF per il worked-before")
        self.statusBar().addPermanentWidget(self.status_adif)
        self.status_rig = QLabel("")
        self.status_rig.setStyleSheet("color: #8d9099;")
        self.status_rig.setToolTip(
            "Stato della radio Hamlib (impostabile in Impostazioni → Radio)")
        self.statusBar().addPermanentWidget(self.status_rig)
        self.status_relay = QLabel("")
        self.status_relay.setStyleSheet("color: #888;")
        self.statusBar().addPermanentWidget(self.status_relay)
        self.status_utc = QLabel("")
        self.status_utc.setStyleSheet("color: #4fc3f7; font-weight: bold;")
        self.statusBar().addPermanentWidget(self.status_utc)
        relay = QSettings().value("source/relay_targets", "", type=str)
        if relay:
            self.status_relay.setText(f"Ponte → {relay}")

    def _show_about(self):
        QMessageBox.about(
            self, "Informazioni",
            f"<b>DX Cluster Map</b> v{__version__}<br>"
            "Spot radioamatoriali su mappa.<br>"
            "Sorgenti: Spothole, WSJT-X (UDP), PSK Reporter.<br>"
            "Satelliti: elementi orbitali CelesTrak (aggiornati ogni 6 h).<br>"
            "<small>IZ0FIU — <a href='https://github.com/IZ0FIU/dxcluster-map'>"
            "github.com/IZ0FIU/dxcluster-map</a></small>")

    def _on_update_available(self, info):
        """Avvisa di una nuova release con il link alla pagina di download."""
        version = info.get("version", "")
        if not version:
            return
        if QSettings().value("updates/skipped_version", "", type=str) == version:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Nuova versione disponibile")
        box.setIcon(QMessageBox.Information)
        box.setTextFormat(Qt.RichText)
        box.setText(f"<b>DX Cluster Map v{version}</b> è disponibile.")
        box.setInformativeText(
            f"Stai usando la v{__version__}. Vuoi aprire la pagina di download?")
        open_btn = box.addButton("Apri la pagina di download",
                                 QMessageBox.AcceptRole)
        box.addButton("Più tardi", QMessageBox.RejectRole)
        skip_btn = box.addButton("Non avvisare per questa versione",
                                 QMessageBox.DestructiveRole)
        box.setDefaultButton(open_btn)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl(
                info.get("url")
                or "https://github.com/IZ0FIU/dxcluster-map/releases/latest"))
        elif box.clickedButton() is skip_btn:
            QSettings().setValue("updates/skipped_version", version)

    def _build_detail_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)

        self.lbl_dx_call = QLabel("—")
        font = QFont()
        font.setPointSize(18)
        font.setBold(True)
        font.setFamily("Monospace")
        self.lbl_dx_call.setFont(font)
        form.addRow("Stazione DX:", self.lbl_dx_call)

        self.lbl_country = QLabel("—")
        form.addRow("Nazione:", self.lbl_country)

        self.lbl_freq = QLabel("—")
        form.addRow("Frequenza:", self.lbl_freq)

        self.lbl_mode = QLabel("—")
        form.addRow("Modo:", self.lbl_mode)

        self.lbl_log = QLabel("—")
        self.lbl_log.setStyleSheet("font-weight: bold;")
        form.addRow("Log ADIF:", self.lbl_log)

        self.lbl_spotter = QLabel("—")
        form.addRow("Spotter:", self.lbl_spotter)

        self.lbl_time = QLabel("—")
        form.addRow("Ora (UTC):", self.lbl_time)

        self.lbl_distance = QLabel("—")
        self.lbl_distance.setStyleSheet("color: #0a5; font-weight: bold;")
        form.addRow("Distanza:", self.lbl_distance)

        self.lbl_comment = QLabel("—")
        self.lbl_comment.setWordWrap(True)
        form.addRow("Commento:", self.lbl_comment)

        layout.addLayout(form)
        layout.addSpacing(20)

        self.btn_qrz = QPushButton("Cerca su QRZ.com")
        self.btn_qrz.setStyleSheet(
            "padding: 8px; background-color: #ffb02e; color: #111; "
            "font-weight: bold; border: none; border-radius: 6px;")
        self.btn_qrz.clicked.connect(self._open_qrz)
        layout.addWidget(self.btn_qrz)

        # Condivisione spot (23)
        self.btn_copy = QPushButton("📋 Copia info spot")
        self.btn_copy.setToolTip("Copia le informazioni dello spot negli appunti (23)")
        self.btn_copy.clicked.connect(self._copy_spot_info)
        layout.addWidget(self.btn_copy)

        self.btn_tune = QPushButton("📻 Sintonizza radio")
        self.btn_tune.setToolTip(
            "Sintonizza la radio sulla frequenza di questo spot (Hamlib)\n"
            "Il doppio clic sulla lista fa la stessa cosa.")
        self.btn_tune.clicked.connect(self._tune_current_spot)
        layout.addWidget(self.btn_tune)

        self.btn_reply = QPushButton("📨 Rispondi via WSJT-X")
        self.btn_reply.setToolTip(
            "Solo per decodifiche WSJT-X: invia a WSJT-X il Reply per questa "
            "stazione (come doppio clic nella sua finestra).\n"
            "La trasmissione resta comandata da Enable Tx di WSJT-X.")
        self.btn_reply.clicked.connect(self._reply_current_spot)
        layout.addWidget(self.btn_reply)

        layout.addStretch(1)
        return page



    # ---------- Logica Filtro Bande ----------
    def _get_selected_bands(self):
        return [name for name, cb in self.band_checkboxes.items() if cb.isChecked()]

    def _select_all_bands(self):
        for cb in self.band_checkboxes.values():
            cb.setChecked(True)

    def _select_no_bands(self):
        for cb in self.band_checkboxes.values():
            cb.setChecked(False)

    def _on_band_selection_changed(self):
        selected = self._get_selected_bands()
        
        if len(selected) == len(BANDS):
            self.band_btn.setText("Tutte")
        elif len(selected) == 0:
            self.band_btn.setText("Nessuna")
        elif len(selected) <= 2:
            self.band_btn.setText(", ".join(selected))
        else:
            self.band_btn.setText(f"{len(selected)} bande")
        
        QSettings().setValue("filters/bands", selected)
        QSettings().remove("filters/band")
        self._apply_filter()

    # ---------- Logica Satelliti ----------
    def _populate_sat_menu(self, tles):
        self.sat_menu.clear()
        self.sat_checkboxes.clear()

        saved_sats = QSettings().value("filters/satellites", ["ISS (ZARYA)", "SO-50"], type=list)
        # QSettings può restituire una stringa singola ("ISS (ZARYA)") invece
        # di una lista: normalizziamo, altrimenti nessuna spunta viene salvata.
        if isinstance(saved_sats, str):
            saved_sats = [saved_sats]
        saved_sats = {str(x) for x in (saved_sats or [])}
        if not saved_sats:
            # Chiave @Invalid() (lista vuota salvata in passato): QSettings
            # restituisce [] ignorando il default → usa ISS come default.
            saved_sats = {"ISS (ZARYA)"}
            QSettings().setValue("filters/satellites", sorted(saved_sats))

        # Ordine alfabetico per facilitare la ricerca
        tles = sorted(tles, key=lambda t: t.name.lower())

        action_all = self.sat_menu.addAction("Seleziona tutti")
        action_all.triggered.connect(self._select_all_sats)
        action_none = self.sat_menu.addAction("Deseleziona tutte")
        action_none.triggered.connect(self._select_no_sats)
        self.sat_menu.addSeparator()

        # Campo di ricerca per nome
        self.sat_filter_edit = QLineEdit()
        self.sat_filter_edit.setPlaceholderText("cerca satellite…")
        self.sat_filter_edit.setClearButtonEnabled(True)
        filter_action = QWidgetAction(self.sat_menu)
        filter_action.setDefaultWidget(self.sat_filter_edit)
        self.sat_menu.addAction(filter_action)

        # Elenco scorrevole dei satelliti
        container = QWidget()
        v = QVBoxLayout(container)
        v.setContentsMargins(5, 5, 5, 5)
        v.setSpacing(2)
        self.sat_checkboxes = {}
        for tle in tles:
            cb = QCheckBox(tle.name)
            cb.blockSignals(True)   # evita 96 chiamate a update durante il popolamento
            cb.setChecked(tle.name in saved_sats)
            cb.blockSignals(False)
            cb.stateChanged.connect(self._on_sat_selection_changed)
            v.addWidget(cb)
            self.sat_checkboxes[tle.name] = cb
        v.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(container)
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(420)
        scroll.setFrameShape(QFrame.NoFrame)

        self.sat_filter_edit.textChanged.connect(self._filter_sat_menu)

        widget_action = QWidgetAction(self.sat_menu)
        widget_action.setDefaultWidget(scroll)
        self.sat_menu.addAction(widget_action)

        self._on_sat_selection_changed()

    def _filter_sat_menu(self, text):
        """Nasconde i satelliti che non corrispondono al testo cercato."""
        text = text.strip().lower()
        for name, cb in self.sat_checkboxes.items():
            cb.setVisible(text in name.lower())

    def _get_selected_sats(self):
        return {name for name, cb in self.sat_checkboxes.items() if cb.isChecked()}

    def _select_all_sats(self):
        for cb in self.sat_checkboxes.values():
            cb.setChecked(True)

    def _select_no_sats(self):
        for cb in self.sat_checkboxes.values():
            cb.setChecked(False)

    def _on_sat_selection_changed(self):
        selected = self._get_selected_sats()
        self.selected_sats = selected
        
        if len(selected) == 0:
            self.sat_btn.setText("Nessuno")
        elif len(selected) == len(self.sat_checkboxes) and len(selected) > 0:
            self.sat_btn.setText("Tutti")
        elif len(selected) <= 2:
            self.sat_btn.setText(", ".join(selected))
        else:
            self.sat_btn.setText(f"{len(selected)} satelliti")
            
        # Non salvare liste vuote: QSettings le scrive come @Invalid() e alla
        # lettura successiva restituisce None/[] ignorando il default.
        if selected:
            QSettings().setValue("filters/satellites", sorted(selected))
        self.map.update_satellites(self.all_tles, self.selected_sats)

    def _update_satellites(self):
        tles = self.sat_provider.fetch_tles()
        if tles:
            self.all_tles = tles
            if not self.sat_checkboxes:
                self._populate_sat_menu(tles)
            elif getattr(self, "_map_ready", False):
                # Aggiorna la mappa solo se la pagina è pronta, altrimenti
                # la chiamata JS andrebbe persa (la ripeterà _on_map_loaded)
                self.map.update_satellites(self.all_tles, self.selected_sats)

    # ---------- Avvisi di passaggio satellite (AOS) ----------
    AOS_LEAD_MIN = 10

    def _on_aos_action_toggled(self, checked):
        QSettings().setValue("satellites/aos_alerts", checked)

    def _next_passes_soon(self):
        """Prossimo passaggio di ciascun satellite selezionato (entro ~1 h)."""
        if self.user_lat is None or self.user_lng is None:
            return []
        selected = self._get_selected_sats()
        if not selected:
            return []
        now = datetime.now(timezone.utc)
        passes = []
        for tle in self.all_tles:
            if tle.name not in selected:
                continue
            try:
                found = find_passes(tle, self.user_lat, self.user_lng,
                                    start=now, hours=1.2, max_passes=1)
            except Exception:  # noqa: BLE001
                continue
            passes.extend(found)
        return passes

    def _check_satellite_aos(self):
        """Avvisa una sola volta, AOS_LEAD_MIN minuti prima di un passaggio."""
        if not QSettings().value("satellites/aos_alerts", True, type=bool):
            return
        now = datetime.now(timezone.utc)
        for sat_pass in self._next_passes_soon():
            key = (sat_pass.satellite, sat_pass.aos.isoformat())
            if key in self._aos_notified:
                continue
            mins = (sat_pass.aos - now).total_seconds() / 60.0
            if not (0 <= mins <= self.AOS_LEAD_MIN):
                continue
            self._aos_notified.add(key)
            if len(self._aos_notified) > 1000:
                self._aos_notified.clear()
                self._aos_notified.add(key)
            mins_int = max(1, round(mins))
            body = (f"AOS {sat_pass.aos:%H:%M} UTC · elev. max "
                    f"{sat_pass.max_elevation:.0f}° · az. {sat_pass.aos_azimuth:.0f}°")
            title = f"🛰 {sat_pass.satellite} tra {mins_int} min"
            if self._sound_enabled():
                self.alert_sounds.play("alert")
            if self._voice_enabled():
                self.alert_sounds.speak(
                    f"Passaggio {sat_pass.satellite} tra {mins_int} minuti")
            self.tray_icon.showMessage(
                "🛰 Passaggio satellite",
                f"{sat_pass.satellite} tra {mins_int} minuti — {body}",
                QSystemTrayIcon.MessageIcon.Information, 8000)
            self.push_notifier.notify_async(title, body, priority=4)
            log.info("Avviso AOS: %s", title)

    # ---------- Logica Master-Detail ----------
    def _show_spot_details(self, spot):
        self.current_spot_detail = spot
        if hasattr(self, "btn_reply"):
            self.btn_reply.setEnabled(getattr(spot, "can_reply", False))
        self.lbl_dx_call.setText(spot.dx_call)
        self.lbl_country.setText(spot.country or "Sconosciuta")
        self.lbl_freq.setText(f"{spot.freq_khz:.1f} kHz ({spot.band})")
        self.lbl_mode.setText(spot.mode)

        status = self.adif.status_for(
            spot.dx_call, spot.band, getattr(spot, "country", None))
        log_labels = {
            NEW_COUNTRY: ("NUOVO — entità mai lavorata", "#ffb02e"),
            NEW_BAND: ("NUOVA BANDA", "#5fd38d"),
            NEW_CALL: ("nuovo nominativo", "#6aa9ff"),
            WORKED: ("già a log (B4)", "#777a82"),
        }
        log_text, log_color = log_labels.get(status, ("—", "#8d9099"))
        self.lbl_log.setText(log_text)
        self.lbl_log.setStyleSheet(f"color: {log_color}; font-weight: bold;")
        spotter_text = spot.spotter or "—"
        spotter_country = getattr(spot, "spotter_country", None)
        if spotter_country:
            flag = getattr(spot, "spotter_flag", None) or ""
            spotter_text = f"{flag} {spotter_text}\n{spotter_country}".strip()
        self.lbl_spotter.setText(spotter_text)
        self.lbl_time.setText(spot.timestamp.strftime("%H:%M UTC"))
        
        if self.user_lat is not None and spot.has_coords:
            dist = haversine_km(self.user_lat, self.user_lng, spot.lat, spot.lng)
            az = initial_bearing(self.user_lat, self.user_lng, spot.lat, spot.lng)
            
            if self.distance_unit == "mi":
                dist = dist * 0.621371
                unit_str = "mi"
            else:
                unit_str = "km"
                
            self.lbl_distance.setText(f"{dist:.0f} {unit_str} — az {az:.0f}°")
        else:
            self.lbl_distance.setText("Locator non impostato")

        self.lbl_comment.setTextFormat(Qt.PlainText)
        self.lbl_comment.setText((spot.comment or "Nessun commento")[:200])
        self.dock_detail.show()
        self.dock_detail.raise_()

    def _back_to_list(self):
        self.dock_detail.hide()
        self.dock_spot.show()
        self.dock_spot.raise_()

    def _open_qrz(self):
        if not self.current_spot_detail:
            return
        call = (self.current_spot_detail.dx_call or "").strip().upper()
        # Sicurezza (3): i nominativi arrivano da una API esterna; apriamo QRZ
        # solo se il nominativo è plausibile, per non costruire URL arbitrari.
        if valid_call(call):
            QDesktopServices.openUrl(QUrl(f"https://www.qrz.com/db/{call}"))
        else:
            self.statusBar().showMessage(f"Nominativo non valido, link QRZ bloccato: {call!r}", 5000)

    # ---------- Ripristino e Connessioni ----------
    def _restore_settings(self):
        settings = QSettings()
        
        old_band = settings.value("filters/band", "", type=str)
        saved_bands = settings.value("filters/bands", None)
        
        if saved_bands is not None:
            if isinstance(saved_bands, str):
                saved_bands = [saved_bands]
        elif old_band:
            saved_bands = [old_band]
        else:
            saved_bands = [name for name, _, _ in BANDS]
            
        for name, cb in self.band_checkboxes.items():
            cb.blockSignals(True)
            cb.setChecked(name in saved_bands)
            cb.blockSignals(False)
        self._on_band_selection_changed()
            
        saved_mode = settings.value("filters/mode", "", type=str)
        if saved_mode:
            idx = self.mode_combo.findData(saved_mode)
            if idx >= 0: self.mode_combo.setCurrentIndex(idx)
            self.current_mode = saved_mode
            
        saved_continent = settings.value("filters/continent", "", type=str)
        if saved_continent:
            idx = self.cont_combo.findData(saved_continent)
            if idx >= 0: self.cont_combo.setCurrentIndex(idx)
            self.current_continent = saved_continent
            
        saved_locator = settings.value("user/locator", "", type=str)
        if saved_locator:
            self.locator_edit.setText(saved_locator)
            self._last_applied_locator = saved_locator.upper()
            try:
                self.user_lat, self.user_lng = maidenhead_to_latlon(saved_locator)
                self.locator_status_label.setText(f"Locator: {saved_locator.upper()}")
            except ValueError: pass
            
        saved_alerts = settings.value("alerts/list", "", type=str)
        if saved_alerts:
            self.alert_edit.setText(saved_alerts)

        saved_call = settings.value("user/callsign", "", type=str)
        self.callsign_edit.setText(saved_call)

        saved_adif = settings.value("log/adif_path", "", type=str)
        if saved_adif:
            self.adif_path = saved_adif
        self.adif_path_edit.setText(self.adif_path)

        sound_on = settings.value("alerts/sound_enabled", True, type=bool)
        voice_on = settings.value("alerts/voice_enabled", True, type=bool)
        volume = settings.value("alerts/volume", 70, type=int)
        self.sound_cb.setChecked(sound_on)
        self.voice_cb.setChecked(voice_on)
        self.volume_slider.setValue(max(0, min(100, volume)))
        self.alert_sounds.set_volume(max(0, min(100, volume)) / 100.0)
        default_engine = ("piper" if AlertSounds.piper_available()
                          else "system")
        saved_engine = settings.value(
            "alerts/voice_engine", default_engine, type=str)
        idx = self.voice_engine_combo.findData(saved_engine)
        if idx < 0:
            idx = self.voice_engine_combo.findData("system")
        self.voice_engine_combo.blockSignals(True)
        self.voice_engine_combo.setCurrentIndex(idx)
        self.voice_engine_combo.blockSignals(False)
        self.alert_sounds.set_voice_engine(
            self.voice_engine_combo.currentData() or "system")
        self._update_voice_engine_status()

        rig_enabled = settings.value("rig/enabled", False, type=bool)
        self.rig_cb.setChecked(rig_enabled)
        if hasattr(self, "rig_action"):
            self.rig_action.blockSignals(True)
            self.rig_action.setChecked(rig_enabled)
            self.rig_action.blockSignals(False)
        self.rig_host_edit.setText(
            settings.value("rig/host", "127.0.0.1", type=str))
        self.rig_port_spin.setValue(
            settings.value("rig/port", 4532, type=int))
        self.rig_mode_cb.setChecked(
            settings.value("rig/set_mode", False, type=bool))
        self.rig_reply_cb.setChecked(
            settings.value("rig/reply_wsjtx", True, type=bool))
        self.updates_cb.setChecked(
            settings.value("updates/check", True, type=bool))
        self.telegram_cb.setChecked(
            settings.value("push/telegram_enabled", False, type=bool))
        self.telegram_token_edit.setText(
            settings.value("push/telegram_token", "", type=str))
        self.telegram_chat_edit.setText(
            settings.value("push/telegram_chat_id", "", type=str))
        self.ntfy_cb.setChecked(
            settings.value("push/ntfy_enabled", False, type=bool))
        self.ntfy_topic_edit.setText(
            settings.value("push/ntfy_topic", "", type=str))
        self.ntfy_server_edit.setText(
            settings.value("push/ntfy_server", "https://ntfy.sh", type=str))

        saved_theme = settings.value("ui/dark_theme", False, type=bool)
        self.theme_cb.setChecked(saved_theme)
        self._apply_theme(saved_theme)

        saved_new_spots = settings.value("filters/new_spots", False, type=bool)
        self.new_spots_cb.setChecked(saved_new_spots)
        if hasattr(self, "new_spots_action"):
            self.new_spots_action.blockSignals(True)
            self.new_spots_action.setChecked(saved_new_spots)
            self.new_spots_action.blockSignals(False)

        saved_minutes = settings.value("filters/new_minutes", 5, type=int)
        self.age_slider.blockSignals(True)
        self.age_slider.setValue(max(1, min(30, saved_minutes)))
        self.age_slider.blockSignals(False)
        self.age_label.setText(f"{self.age_slider.value()}m")
        if hasattr(self, "age_action"):
            self.age_action.setText(
                f"Età massima: {self.age_slider.value()} min…")

        saved_legend = settings.value("ui/map_legend", False, type=bool)
        self.legend_cb.setChecked(saved_legend)

        saved_heat = settings.value("ui/heatmap", False, type=bool)
        self.heat_cb.setChecked(saved_heat)

        if hasattr(self, "aos_action"):
            self.aos_action.blockSignals(True)
            self.aos_action.setChecked(
                settings.value("satellites/aos_alerts", True, type=bool))
            self.aos_action.blockSignals(False)

        # Geometria finestra e dock (14)
        geo = settings.value("ui/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        state = settings.value("ui/dock_state")
        if state is not None:
            self.restoreState(state)
        
        saved_unit = settings.value("ui/distance_unit", "km", type=str)
        idx = self.unit_combo.findData(saved_unit)
        if idx >= 0: self.unit_combo.setCurrentIndex(idx)
        self.distance_unit = saved_unit
        self.map.set_distance_unit(self.distance_unit)

        # Sorgente dati salvata (41): cluster o wsjtx
        saved_source = settings.value("source/data_source", "cluster", type=str)
        idx = self.source_combo.findData(saved_source)
        if idx >= 0: self.source_combo.setCurrentIndex(idx)
        self.data_source = self.source_combo.currentData() or "cluster"
        self._activate_source(self.data_source)

        # Log ADIF per worked-before (se configurato o trovato automaticamente)
        self._load_adif()

    def _connect_signals(self):
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.cont_combo.currentIndexChanged.connect(self._on_continent_changed)
        self.locator_edit.editingFinished.connect(self._on_locator_changed)
        self.alert_edit.editingFinished.connect(self._on_alerts_changed)
        self.grayline_cb.toggled.connect(self.map.toggle_grayline)
        self.theme_cb.toggled.connect(self._on_theme_toggled)
        self.new_spots_cb.toggled.connect(self._on_new_spots_toggled)
        self.age_slider.valueChanged.connect(self._on_age_changed)
        self.legend_cb.toggled.connect(self._on_legend_toggled)
        self.heat_cb.toggled.connect(self._on_heat_toggled)
        self.target_edit.editingFinished.connect(self._on_target_changed)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self.port_spin.valueChanged.connect(self._on_wsjtx_port_changed)
        self.spot_list.spot_selected.connect(self._on_spot_selected)
        self.spot_list.spot_activated.connect(self._on_spot_activated)
        self.sound_cb.toggled.connect(self._on_sound_toggled)
        self.voice_cb.toggled.connect(self._on_voice_toggled)
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        self.adif_path_edit.editingFinished.connect(self._on_adif_path_changed)

        # --- Scorciatoie (15) ---
        QShortcut(QKeySequence("F5"), self, activated=self.refresh)
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_alert_edit)
        QShortcut(QKeySequence("F11"), self, activated=self._toggle_full_map)

    # ---------- Eventi ----------
    def _update_solar(self):
        self.solar_dashboard.refresh()

    def _show_error(self, message):
        self.error_banner.setText(f"⚠️ {message}")
        self.error_banner.show()

    def _hide_error(self):
        self.error_banner.hide()

    def _on_theme_toggled(self, checked):
        QSettings().setValue("ui/dark_theme", checked)
        self._apply_theme(checked)
        
    def _on_unit_changed(self, _index):
        self.distance_unit = self.unit_combo.currentData()
        QSettings().setValue("ui/distance_unit", self.distance_unit)
        self.map.set_distance_unit(self.distance_unit)
        if self.current_spot_detail:
            self._show_spot_details(self.current_spot_detail)

    def _on_new_spots_toggled(self, checked):
        QSettings().setValue("filters/new_spots", checked)
        if hasattr(self, "new_spots_action"):
            self.new_spots_action.blockSignals(True)
            self.new_spots_action.setChecked(checked)
            self.new_spots_action.blockSignals(False)
        self._apply_filter()

    def _on_new_spots_action_toggled(self, checked):
        self.new_spots_cb.blockSignals(True)
        self.new_spots_cb.setChecked(checked)
        self.new_spots_cb.blockSignals(False)
        self._on_new_spots_toggled(checked)

    def _on_age_changed(self, value):
        self.age_label.setText(f"{value}m")
        if hasattr(self, "age_action"):
            self.age_action.setText(f"Età massima: {value} min…")
        QSettings().setValue("filters/new_minutes", value)
        self._apply_filter()

    # --- Mappa a schermo intero (8): nasconde i dock ---
    def _toggle_full_map(self):
        docks_visible = self.dock_spot.isVisible() or self.dock_detail.isVisible()
        if docks_visible:
            self.dock_spot.hide()
            self.dock_detail.hide()
        else:
            self.dock_spot.show()
        self.map.setFocus()

    def _on_escape(self):
        if self.dock_detail.isVisible():
            self._back_to_list()
        elif not (self.dock_spot.isVisible() or self.dock_detail.isVisible()):
            self._toggle_full_map()

    def _focus_alert_edit(self):
        self.dock_spot.show()
        self.alert_edit.setFocus()
        self.alert_edit.selectAll()

    # ---------- Copia info spot (23) ----------
    def _copy_spot_info(self):
        s = self.current_spot_detail
        if not s:
            return
        lines = [
            f"DX: {s.dx_call} — {s.freq_khz:.1f} kHz ({s.band}, {s.mode})",
            f"Spotter: {s.spotter}",
            f"Ora: {s.timestamp:%d/%m/%Y %H:%M} UTC",
        ]
        if s.country:
            lines.append(f"Nazione: {s.country}")
        if self.user_lat is not None and s.has_coords:
            dist = haversine_km(self.user_lat, self.user_lng, s.lat, s.lng)
            az = initial_bearing(self.user_lat, self.user_lng, s.lat, s.lng)
            if self.distance_unit == "mi":
                dist *= 0.621371
            lines.append(f"Distanza: {dist:.0f} — az {az:.0f}°")
        if s.comment:
            lines.append(f"Commento: {s.comment[:120]}")
        if valid_call((s.dx_call or "").strip().upper()):
            lines.append(f"QRZ: https://www.qrz.com/db/{s.dx_call.strip().upper()}")
        QApplication.clipboard().setText("\n".join(lines))
        self.statusBar().showMessage("Informazioni spot copiate negli appunti", 3000)

    # ---------- Statistiche (19) ----------
    def _show_statistics(self):
        from collections import Counter

        cutoff = datetime.now(timezone.utc) - timedelta(minutes=self.SPOT_TTL_SECONDS)
        spots = [s for s in self.all_spots if s.timestamp >= cutoff]

        by_band = Counter(s.band for s in spots)
        by_spotter = Counter(s.spotter.upper() for s in spots if s.spotter)
        by_country = Counter(s.country for s in spots if s.country)
        by_mode = Counter(s.mode_category for s in spots)

        lines = [f"Spot in memoria (ultimi {self.SPOT_TTL_SECONDS // 60} minuti): {len(spots)}", ""]

        lines.append("— Per banda —")
        for band, n in sorted(by_band.items(), key=lambda kv: -kv[1]):
            lines.append(f"  {band}: {n}")
        lines.append("")
        lines.append("— Per modo —")
        for mode, n in sorted(by_mode.items(), key=lambda kv: -kv[1]):
            lines.append(f"  {mode}: {n}")
        lines.append("")
        lines.append("— Top 5 spotter —")
        for name, n in by_spotter.most_common(5):
            lines.append(f"  {name}: {n} spot")
        lines.append("")
        lines.append("— Top 5 nazioni DX —")
        for name, n in by_country.most_common(5):
            lines.append(f"  {name}: {n} spot")

        if self.adif.loaded:
            lines.append("")
            lines.append("— Log ADIF (worked-before) —")
            lines.append(f"  {self.adif.total_qsos} QSO nel log")
            lines.append(f"  {len(self.adif.worked_countries)} entità DXCC lavorate")
            lines.append(f"  {len(self.adif.worked_calls)} nominativi diversi")
            if self.adif.path:
                lines.append(f"  File: {self.adif.path}")

        dlg = QDialog(self)
        dlg.setWindowTitle("Statistiche sessione")
        lay = QVBoxLayout(dlg)
        text = QTextEdit()
        text.setPlainText("\n".join(lines))
        text.setReadOnly(True)
        lay.addWidget(text)
        dlg.resize(360, 480)
        dlg.show()

    def _on_legend_toggled(self, checked):
        QSettings().setValue("ui/map_legend", checked)
        self.map.toggle_legend(checked)

    def _on_heat_toggled(self, checked):
        QSettings().setValue("ui/heatmap", checked)
        self.map.toggle_heat(checked)
        self._apply_filter()

    def _update_heat(self, filtered):
        """Heatmap per quadrato griglia (26): un punto per centro del quadrato
        4 caratteri di ogni spot. Peso minimo 0.5: sotto 0.2 il layer non
        visualizza quasi nulla, quindi partiamo da una base visibile."""
        counts = {}
        for s in filtered:
            if not s.has_coords:
                continue
            key = maidenhead_square_center(s.lat, s.lng)
            counts[key] = counts.get(key, 0) + 1
        points = [[c[0], c[1], min(0.5 + 0.1 * v, 1.0)] for c, v in counts.items()]
        self.map.update_heat(points)

    def _apply_theme(self, is_dark):
        app = QApplication.instance()
        if is_dark:
            palette = QPalette()
            palette.setColor(QPalette.Window, QColor(53, 53, 53))
            palette.setColor(QPalette.WindowText, Qt.white)
            palette.setColor(QPalette.Base, QColor(25, 25, 25))
            palette.setColor(QPalette.AlternateBase, QColor(53, 53, 53))
            palette.setColor(QPalette.ToolTipBase, Qt.black)
            palette.setColor(QPalette.ToolTipText, Qt.white)
            palette.setColor(QPalette.Text, Qt.white)
            palette.setColor(QPalette.Button, QColor(53, 53, 53))
            palette.setColor(QPalette.ButtonText, Qt.white)
            palette.setColor(QPalette.BrightText, Qt.red)
            palette.setColor(QPalette.Link, QColor(42, 130, 218))
            palette.setColor(QPalette.Highlight, QColor(42, 130, 218))
            palette.setColor(QPalette.HighlightedText, Qt.black)
            app.setPalette(palette)
            # Tema scuro "dashboard": antracite + accento ambra (9)
            app.setStyleSheet("""
                QMainWindow, QDialog, QWidget { color: #e8e8ea; background: #1e1f24; }
                QLineEdit, QComboBox QAbstractItemView {
                    background: #26272d; color: #e8e8ea;
                    border: 1px solid #45474d; border-radius: 6px; padding: 3px 6px;
                    selection-background-color: #ffb02e; selection-color: #111;
                }
                QComboBox { background: #2b2d33; color: #e8e8ea;
                            border: 1px solid #45474d; border-radius: 6px; padding: 3px 8px; }
                QComboBox::drop-down { border: none; width: 20px; }
                QComboBox QAbstractItemView {
                    background: #26272d; border: 1px solid #45474d;
                    selection-background-color: #ffb02e; selection-color: #111;
                }
                QTableWidget {
                    background: #26272d; alternate-background-color: #2b2d33;
                    color: #d6d7db; gridline-color: #2e3036; border: none;
                }
                QTableWidget::item:selected { background: rgba(255,176,46,0.20); color: #fff; }
                QHeaderView::section {
                    background: #232529; color: #9a9ca3; border: none;
                    padding: 4px 6px; font-size: 10px; letter-spacing: 0.5px;
                }
                QMenu { background: #26272d; color: #e8e8ea; border: 1px solid #45474d; }
                QMenu::item:selected { background: #ffb02e; color: #111; }
                QMenu::separator { height: 1px; background: #3a3c42; margin: 3px 6px; }
                QMenuBar { background: #20222a; color: #c9cace; }
                QMenuBar::item:selected { background: #33363f; border-radius: 4px; }
                QStatusBar { background: #191b20; color: #9a9ca3; }
                QDockWidget { color: #9a9ca3; font-size: 11px; }
                QDockWidget::title {
                    background: #2b2d33; padding: 5px 10px;
                    border-bottom: 1px solid #34363c; text-transform: uppercase;
                }
                QToolButton {
                    background: #2b2d33; color: #e8e8ea; border: 1px solid #45474d;
                    border-radius: 6px; padding: 4px 10px;
                }
                QToolButton:hover { border-color: #ffb02e; }
                QPushButton {
                    background: #2b2d33; color: #e8e8ea; border: 1px solid #45474d;
                    border-radius: 6px; padding: 5px 12px;
                }
                QPushButton:hover { border-color: #ffb02e; }
                QScrollBar:vertical, QScrollBar:horizontal {
                    background: #232529; width: 10px; height: 10px; border: none;
                }
                QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
                    background: #45474d; border-radius: 5px; min-height: 20px; min-width: 20px;
                }
                QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
                QCheckBox { color: #c9cace; spacing: 6px; }
                #fieldLabel { color: #8d9099; font-size: 10px; margin-left: 2px; }
                QToolTip { background: #26272d; color: #eee; border: 1px solid #45474d; }
                #filterBar { background: #232529; border-bottom: 1px solid #34363c; }
            """)
        else:
            app.setPalette(app.style().standardPalette())
            app.setStyleSheet("")
        if hasattr(self, 'map'):
            self.map.set_theme(is_dark)

    def showEvent(self, event):
        super().showEvent(event)
        if self.windowHandle():
            self.windowHandle().screenChanged.connect(self._on_screen_changed)
        if self.screen():
            self.screen().geometryChanged.connect(self._update_layout_orientation)
            QTimer.singleShot(100, self._update_layout_orientation)

    def closeEvent(self, event):
        # Salvataggio geometria + stato dock (14) e stop del listener WSJT-X
        settings = QSettings()
        settings.setValue("ui/geometry", self.saveGeometry())
        settings.setValue("ui/dock_state", self.saveState())
        if self.wsjtx_listener is not None:
            self.wsjtx_listener.stop()
        super().closeEvent(event)

    def _on_screen_changed(self, screen):
        self._update_layout_orientation()
        try:
            self.screen().geometryChanged.disconnect(self._update_layout_orientation)
        except (TypeError, RuntimeError): pass
        self.screen().geometryChanged.connect(self._update_layout_orientation)

    def _update_layout_orientation(self):
        """In verticale (schermo ruotato) sposta il dock spot sotto la mappa."""
        screen = self.screen()
        if not screen: return
        geo = screen.geometry()
        is_portrait = geo.height() > geo.width()
        if is_portrait:
            self.addDockWidget(Qt.BottomDockWidgetArea, self.dock_spot)
        else:
            self.addDockWidget(Qt.LeftDockWidgetArea, self.dock_spot)

    def _on_map_loaded(self, ok):
        if not ok: return
        self._map_ready = True
        self.map.toggle_grayline(self.grayline_cb.isChecked())
        self.map.set_user_location(self.user_lat, self.user_lng)
        self.map.set_theme(self.theme_cb.isChecked())
        self.map.set_distance_unit(self.distance_unit)
        self.map.toggle_legend(self.legend_cb.isChecked())
        self.map.toggle_heat(self.heat_cb.isChecked())
        # I satelliti scaricati PRIMA del caricamento della pagina andavano
        # persi (la chiamata JS finiva su una pagina non pronta): ripetiamola.
        if self.all_tles:
            self.map.update_satellites(self.all_tles, self.selected_sats)
        self.refresh()

    def _on_mode_changed(self, _index):
        self.current_mode = self.mode_combo.currentData()
        QSettings().setValue("filters/mode", self.current_mode or "")
        self._apply_filter()

    def _on_continent_changed(self, _index):
        self.current_continent = self.cont_combo.currentData()
        QSettings().setValue("filters/continent", self.current_continent or "")
        self._apply_filter()

    def _on_locator_changed(self):
        text = self.locator_edit.text().strip().upper()
        if text == self._last_applied_locator: return
        self._last_applied_locator = text
        settings = QSettings()
        if not text:
            self.user_lat = self.user_lng = None
            self.locator_status_label.setText("")
            settings.remove("user/locator")
        else:
            try:
                self.user_lat, self.user_lng = maidenhead_to_latlon(text)
                self.locator_status_label.setText(f"Locator: {text}")
                settings.setValue("user/locator", text)
            except ValueError as e:
                self.user_lat = self.user_lng = None
                self.locator_status_label.setText(f"⚠ {e}")
                settings.remove("user/locator")
        self.map.set_user_location(self.user_lat, self.user_lng)
        self._apply_filter()

    def _on_alerts_changed(self):
        text = self.alert_edit.text().strip()
        QSettings().setValue("alerts/list", text)
        self._apply_filter()

    # ---------- Log ADIF / worked-before ----------
    def _load_adif(self, notify: bool = False):
        """(Ri)carica il log ADIF e aggiorna lista, dettaglio e stato."""
        path = (self.adif_path_edit.text().strip() or self.adif_path
                or default_adif_path())
        self.adif_path = path
        if path:
            QSettings().setValue("log/adif_path", path)
            self.adif_path_edit.setText(path)

        ok = self.adif.load(path)
        if ok:
            self.adif_status_label.setText(self.adif.summary())
            self.status_adif.setText(f"Log ADIF: {self.adif.total_qsos} QSO")
            self.status_adif.setToolTip(self.adif.summary())
        else:
            if not path:
                msg = ("Nessun log ADIF configurato: indica il file wsjtx_log.adi "
                       "per attivare B4 e i badge NUOVO/BANDA.")
            else:
                msg = f"⚠ {self.adif.error}"
            self.adif_status_label.setText(msg)
            self.status_adif.setText("Log ADIF: —")
            self.status_adif.setToolTip(msg)

        self.spot_list.set_adif_log(self.adif)
        self._apply_filter()
        if self.current_spot_detail:
            self._show_spot_details(self.current_spot_detail)

        if notify:
            if ok:
                self.statusBar().showMessage(
                    f"Log ADIF ricaricato: {self.adif.total_qsos} QSO", 4000)
            else:
                self.statusBar().showMessage(
                    f"Log ADIF non caricato: {self.adif.error}", 6000)

    def _check_adif_changed(self):
        """Ricarica il log se WSJT-X lo ha aggiornato (mtime cambiato)."""
        path = self.adif_path_edit.text().strip()
        if not path or not os.path.isfile(path):
            return
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return
        if self.adif.mtime is None or mtime > self.adif.mtime + 1e-6:
            self._load_adif()
            if self.adif.loaded:
                self.statusBar().showMessage(
                    f"Log ADIF aggiornato: {self.adif.total_qsos} QSO", 3000)

    def _on_adif_path_changed(self):
        text = self.adif_path_edit.text().strip()
        if text == self.adif_path and self.adif.loaded:
            return
        self.adif_path = text
        QSettings().setValue("log/adif_path", text)
        self._load_adif(notify=True)

    def _browse_adif(self):
        start = (self.adif_path_edit.text().strip()
                 or os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(
            self, "Scegli il log ADIF di WSJT-X", start,
            "Log ADIF (*.adi *.adif);;Tutti i file (*)")
        if path:
            self.adif_path_edit.setText(path)
            self._on_adif_path_changed()

    # ---------- Avvisi sonori e vocali ----------
    def _my_callsign(self) -> str:
        """Nominativo dell'operatore (impostazione dedicata o ricevitore PSKR)."""
        return (QSettings().value("user/callsign", "", type=str).strip().upper()
                or QSettings().value("user/pskr_receiver", "", type=str).strip().upper())

    def _sound_enabled(self) -> bool:
        return QSettings().value("alerts/sound_enabled", True, type=bool)

    def _voice_enabled(self) -> bool:
        return QSettings().value("alerts/voice_enabled", True, type=bool)

    @staticmethod
    def _band_spoken(band: str) -> str:
        band = (band or "").strip()
        return f"{band[:-1]} metri" if band.endswith("m") else band

    def _on_sound_toggled(self, checked):
        QSettings().setValue("alerts/sound_enabled", checked)
        if hasattr(self, "sound_action"):
            self.sound_action.blockSignals(True)
            self.sound_action.setChecked(checked)
            self.sound_action.blockSignals(False)

    def _on_voice_toggled(self, checked):
        QSettings().setValue("alerts/voice_enabled", checked)
        if hasattr(self, "voice_action"):
            self.voice_action.blockSignals(True)
            self.voice_action.setChecked(checked)
            self.voice_action.blockSignals(False)

    def _on_voice_engine_changed(self, _index=None):
        engine = self.voice_engine_combo.currentData() or "system"
        QSettings().setValue("alerts/voice_engine", engine)
        self.alert_sounds.set_voice_engine(engine)
        self._update_voice_engine_status()

    def _update_voice_engine_status(self):
        """Spiega se la voce scelta è davvero disponibile in questa esecuzione."""
        if not hasattr(self, "voice_engine_status"):
            return
        engine = self.voice_engine_combo.currentData() or "system"
        if engine == "piper":
            if AlertSounds.piper_available():
                self.voice_engine_status.setText(
                    "✓ Voce neurale Serena pronta, sintetizzata offline.")
                self.voice_engine_status.setStyleSheet(
                    "color: #2e9e8b; font-size: 11px;")
            else:
                self.voice_engine_status.setText(
                    "Piper non disponibile in questa esecuzione: verrà usata "
                    "la voce di sistema. È inclusa nei pacchetti AppImage e "
                    "Windows.")
                self.voice_engine_status.setStyleSheet(
                    "color: #d9a441; font-size: 11px;")
        else:
            self.voice_engine_status.setText(
                "Usa la voce del sistema operativo (nessun download).")
            self.voice_engine_status.setStyleSheet(
                "color: #8d9099; font-size: 11px;")

    def _on_sound_action_toggled(self, checked):
        QSettings().setValue("alerts/sound_enabled", checked)
        if hasattr(self, "sound_cb"):
            self.sound_cb.blockSignals(True)
            self.sound_cb.setChecked(checked)
            self.sound_cb.blockSignals(False)

    def _on_voice_action_toggled(self, checked):
        QSettings().setValue("alerts/voice_enabled", checked)
        if hasattr(self, "voice_cb"):
            self.voice_cb.blockSignals(True)
            self.voice_cb.setChecked(checked)
            self.voice_cb.blockSignals(False)

    def _on_volume_changed(self, value):
        QSettings().setValue("alerts/volume", value)
        self.alert_sounds.set_volume(value / 100.0)

    def _test_audio(self):
        engine = self.voice_engine_combo.currentData() or "system"
        if not self.voice_cb.isChecked():
            message = "Prova: solo segnale sonoro (voce disattivata)"
        elif engine == "piper" and AlertSounds.piper_available():
            message = "Prova voce: Piper Serena"
        elif engine == "piper":
            message = "Piper non disponibile: prova con la voce di sistema"
        else:
            message = "Prova voce: sintesi del sistema"
        self.statusBar().showMessage(message, 5000)
        self.alert_sounds.test(self.voice_cb.isChecked())

    # ---------- Push sul telefono (Telegram/ntfy) ----------
    def _test_push(self):
        channels = []
        if self.telegram_cb.isChecked():
            channels.append("telegram")
        if self.ntfy_cb.isChecked():
            channels.append("ntfy")
        if not channels:
            self.push_status_label.setText(
                "✗ Abilita almeno un canale (Telegram o ntfy) e riprova.")
            self.push_status_label.setStyleSheet(
                "color: #d9a441; font-size: 11px;")
            return
        cfg = {
            "telegram_token": self.telegram_token_edit.text().strip(),
            "telegram_chat_id": self.telegram_chat_edit.text().strip(),
            "ntfy_topic": self.ntfy_topic_edit.text().strip(),
            "ntfy_server": self.ntfy_server_edit.text().strip()
                           or "https://ntfy.sh",
        }
        self.push_test_btn.setEnabled(False)
        self.push_status_label.setText("Invio di prova in corso…")
        self.push_status_label.setStyleSheet(
            "color: #8d9099; font-size: 11px;")
        threading.Thread(target=self._push_test_worker,
                         args=(channels, cfg), daemon=True).start()

    def _push_test_worker(self, channels, cfg):
        messages = []
        for channel in channels:
            ok, msg = self.push_notifier.test(channel, cfg)
            messages.append(msg)
            if channel == "telegram" and ok and not cfg["telegram_chat_id"]:
                # chat_id appena rilevato: riflettilo nel campo
                from PySide6.QtCore import QSettings as _QSettings
                found = _QSettings().value("push/telegram_chat_id", "",
                                           type=str)
                if found:
                    self.push_bridge.done.emit(
                        {"channel": "chatid", "ok": True, "message": found})
        self.push_bridge.done.emit(
            {"channel": "result", "ok": True, "message": " | ".join(messages)})

    # ---------- Installazione ponte autonomo (Impostazioni → Sorgenti) ----------
    def _install_bridge(self):
        self.bridge_install_btn.setEnabled(False)
        self.bridge_status_label.setText("Installazione del ponte in corso…")
        self.bridge_status_label.setStyleSheet(
            "color: #8d9099; font-size: 11px;")
        threading.Thread(target=self._bridge_install_worker,
                         daemon=True).start()

    def _bridge_install_worker(self):
        try:
            from bridge_install import install_bridge
            ok, msg = install_bridge()
        except Exception as exc:  # noqa: BLE001
            ok, msg = False, f"errore di installazione: {exc}"
        self.bridge_bridge.done.emit({"ok": ok, "message": msg})

    def _on_bridge_install_result(self, result):
        self.bridge_install_btn.setEnabled(True)
        msg = result.get("message", "")
        ok = bool(result.get("ok"))
        self.bridge_status_label.setText(msg)
        self.bridge_status_label.setStyleSheet(
            "color: #2e9e8b; font-size: 11px;" if ok
            else "color: #d9534f; font-size: 11px;")
        self.statusBar().showMessage(msg, 8000)
        if ok:
            log.info("Ponte autonomo installato: %s", msg)

    def _on_push_test_result(self, result):
        if result.get("channel") == "chatid":
            self.telegram_chat_edit.setText(result.get("message", ""))
            return
        self.push_test_btn.setEnabled(True)
        msg = result.get("message", "")
        ok = msg.startswith("✓") or ("✗" not in msg)
        self.push_status_label.setText(msg if msg else "Invio non riuscito")
        self.push_status_label.setStyleSheet(
            "color: #2e9e8b; font-size: 11px;" if ok and "✗" not in msg
            else "color: #d9534f; font-size: 11px;")
        self.statusBar().showMessage(msg, 6000)

    def _notify_alert(self, spot, others: int = 0):
        """Suono e voce per uno spot che corrisponde agli avvisi."""
        if self._sound_enabled():
            status = self.adif.status_for(
                spot.dx_call, spot.band, getattr(spot, "country", None))
            self.alert_sounds.play("new_country" if status == NEW_COUNTRY else "alert")
        if self._voice_enabled():
            text = (f"Nominativo {spot.dx_call}, banda "
                    f"{self._band_spoken(spot.band)}, {spot.mode}")
            if others:
                text += f", e altri {others} spot"
            self.alert_sounds.speak(text)
        _title, _body = alert_text(spot, others)
        self.push_notifier.notify_async(_title, _body, priority=4)

    def _notify_calling(self, spot):
        """Qualcuno ci sta chiamando (decodifica WSJT-X col nostro nominativo)."""
        if self._sound_enabled():
            self.alert_sounds.play("calling")
        if self._voice_enabled():
            self.alert_sounds.speak(f"{spot.dx_call} ti sta chiamando")
        self.tray_icon.showMessage(
            "📞 Ti sta chiamando",
            f"{spot.dx_call} — {spot.freq_khz:.1f} kHz ({spot.band}, {spot.mode})",
            QSystemTrayIcon.MessageIcon.Information, 6000)
        _title, _body = calling_text(spot)
        self.push_notifier.notify_async(_title, _body, priority=5)

    def _open_passes_dialog(self):
        if self.passes_dialog is None:
            self.passes_dialog = SatellitePassesDialog(self)
        self.passes_dialog.show()
        self.passes_dialog.raise_()
        self.passes_dialog.activateWindow()

    # ---------- Target locator (16) ----------
    def _on_target_changed(self):
        text = self.target_edit.text().strip().upper()
        settings = QSettings()
        if not text:
            self.target_info.setText("")
            settings.remove("user/target_locator")
            self.map.clear_route()
            return
        try:
            t_lat, t_lng = maidenhead_to_latlon(text)
        except ValueError as e:
            self.target_info.setText(f"⚠ {e}")
            return
        settings.setValue("user/target_locator", text)

        parts = [f"Target {text}"]
        if self.user_lat is not None:
            dist = haversine_km(self.user_lat, self.user_lng, t_lat, t_lng)
            az = initial_bearing(self.user_lat, self.user_lng, t_lat, t_lng)
            if self.distance_unit == "mi":
                dist *= 0.621371; unit = "mi"
            else:
                unit = "km"
            parts.append(f"distanza {dist:.0f} {unit}, az {az:.0f}°")

        rise, set_ = sunrise_sunset(t_lat, t_lng)
        if rise is None and set_ is None:
            parts.append("sole sempre su/giù (zona polare)")
        else:
            if rise is not None and set_ is not None:
                now = datetime.now(timezone.utc)
                is_day = rise <= now <= set_ if rise < set_ else (now >= rise or now <= set_)
                tag = "☀ giorno" if is_day else "🌙 notte"
                parts.append(f"alba {rise:%H:%M}, tramonto {set_:%H:%M} UTC ({tag})")

        self.target_info.setText(" — ".join(parts))
        self.map.show_route(t_lat, t_lng)

    def _on_spot_selected(self, spot):
        self.map.focus_on(spot.id)
        self._show_spot_details(spot)

    # ---------- Radio (Hamlib rigctld) ----------
    def _on_rig_action_toggled(self, checked):
        QSettings().setValue("rig/enabled", checked)
        if hasattr(self, "rig_cb"):
            self.rig_cb.blockSignals(True)
            self.rig_cb.setChecked(checked)
            self.rig_cb.blockSignals(False)

    def _on_spot_activated(self, spot):
        """Doppio clic sullo spot: sintonizza la radio (+ Reply WSJT-X)."""
        self._tune_radio(spot)
        if QSettings().value("rig/reply_wsjtx", True, type=bool):
            self._reply_wsjtx(spot, quiet=True)

    def _reply_current_spot(self):
        if self.current_spot_detail is None:
            self.statusBar().showMessage("Seleziona prima uno spot", 3000)
            return
        self._reply_wsjtx(self.current_spot_detail)

    def _reply_wsjtx(self, spot, quiet=False):
        """Invia a WSJT-X il Reply per una sua decodifica (doppio clic lì)."""
        if spot is None or not getattr(spot, "can_reply", False):
            if not quiet:
                self.statusBar().showMessage(
                    "Reply disponibile solo per decodifiche WSJT-X recenti",
                    5000)
            return False
        listener = getattr(self, "wsjtx_listener", None)
        if listener is None:
            if not quiet:
                self.statusBar().showMessage(
                    "WSJT-X non in ascolto: passa alla sorgente WSJT-X", 5000)
            return False
        ok = listener.send_reply(spot)
        if ok:
            self.statusBar().showMessage(
                f"📨 Reply WSJT-X → {spot.dx_call} "
                f"({spot.freq_khz:.1f} kHz, {spot.mode})", 6000)
            log.info("Reply WSJT-X inviato a %s", spot.dx_call)
        elif not quiet:
            self.statusBar().showMessage("Invio Reply a WSJT-X fallito", 5000)
        return ok

    def _tune_current_spot(self):
        if self.current_spot_detail is None:
            self.statusBar().showMessage("Seleziona prima uno spot", 3000)
            return
        self._tune_radio(self.current_spot_detail)

    def _quick_qsy(self, band, mode):
        """Sintonia rapida su banda/modo preimpostati (menu Radio → QSY)."""
        self._tune_radio(make_qsy_spot(band, mode))

    @staticmethod
    def _rig_settings():
        s = QSettings()
        return (
            s.value("rig/enabled", False, type=bool),
            s.value("rig/host", "127.0.0.1", type=str) or "127.0.0.1",
            s.value("rig/port", 4532, type=int),
            s.value("rig/set_mode", False, type=bool),
        )

    def _tune_radio(self, spot):
        enabled, host, port, set_mode = self._rig_settings()
        if not enabled:
            self.statusBar().showMessage(
                "Sintonizzazione radio disattivata (Impostazioni → Radio)",
                5000)
            return
        if self._rig_busy:
            self.statusBar().showMessage("Radio già in sintonizzazione…", 3000)
            return
        self._rig_busy = True
        self.status_rig.setText("📻 sintonizzo…")
        threading.Thread(
            target=self._rig_tune_worker,
            args=(spot, host, port, set_mode), daemon=True).start()

    def _rig_tune_worker(self, spot, host, port, set_mode):
        freq_hz = int(round(float(spot.freq_khz) * 1000))
        try:
            client = RigClient(host, port)
            if client.get_ptt():
                self.rig_bridge.done.emit({
                    "ok": False, "spot": spot,
                    "message": (f"{spot.dx_call}: radio in trasmissione, "
                                "sintonizzazione annullata")})
                return
            client.set_freq(freq_hz)
            mode = None
            if set_mode:
                mode = hamlib_mode(spot.mode, freq_hz / 1_000_000)
                if mode:
                    try:
                        client.set_mode(mode)
                    except RigError:
                        # Alcuni rig non hanno PKTUSB (USB-D): ripiega su USB
                        if mode == "PKTUSB":
                            client.set_mode("USB")
                            mode = "USB"
                        else:
                            raise
            current = client.get_freq()
            self.rig_bridge.done.emit({
                "ok": True, "spot": spot, "freq": current, "mode": mode})
        except RigError as exc:
            self.rig_bridge.done.emit({
                "ok": False, "spot": spot, "message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self.rig_bridge.done.emit({
                "ok": False, "spot": spot,
                "message": f"errore radio: {exc}"})

    def _on_rig_result(self, result):
        if result.get("test"):
            self.rig_test_btn.setEnabled(True)
            if result.get("ok"):
                self.rig_status_label.setText("✓ " + result["message"])
                self.rig_status_label.setStyleSheet(
                    "color: #2e9e8b; font-size: 11px;")
            else:
                self.rig_status_label.setText("✗ " + result["message"])
                self.rig_status_label.setStyleSheet(
                    "color: #d9534f; font-size: 11px;")
            return

        self._rig_busy = False
        spot = result.get("spot")
        call = getattr(spot, "dx_call", "spot")
        if result.get("ok"):
            freq_mhz = result.get("freq", 0) / 1_000_000
            mode = result.get("mode")
            text = f"📻 {call} → {freq_mhz:.5f} MHz"
            if mode:
                text += f" {mode}"
            self.status_rig.setText(text)
            self.statusBar().showMessage(text + " — radio sintonizzata", 6000)
            log.info("Radio sintonizzata: %s", text)
        else:
            msg = result.get("message", "errore radio")
            self.status_rig.setText("📻 errore")
            self.statusBar().showMessage(msg, 8000)
            log.warning("Radio: %s", msg)

    def _test_rig(self):
        host = self.rig_host_edit.text().strip() or "127.0.0.1"
        port = self.rig_port_spin.value()
        self.rig_test_btn.setEnabled(False)
        self.rig_status_label.setText("Connessione a rigctld…")
        self.rig_status_label.setStyleSheet("color: #8d9099; font-size: 11px;")
        threading.Thread(target=self._rig_test_worker,
                         args=(host, port), daemon=True).start()

    def _rig_test_worker(self, host, port):
        try:
            info = RigClient(host, port).test()
            self.rig_bridge.done.emit(
                {"test": True, "ok": True, "message": info})
        except Exception as exc:  # noqa: BLE001
            self.rig_bridge.done.emit(
                {"test": True, "ok": False, "message": str(exc)})

    # ---------- Dati e Alert ----------
    def _get_alert_entries(self) -> list:
        """Voci alert estese: prefissi, '*' e filtro @banda (20)."""
        return parse_alert_entries(self.alert_edit.text())

    def _check_alerts(self):
        alert_entries = self._get_alert_entries()
        if not alert_entries: return
        new_alerts = []
        for s in self.all_spots:
            if spot_matches_alert(s, alert_entries) and s.id not in self._notified_ids:
                new_alerts.append(s)
                self._notified_ids.add(s.id)
        if new_alerts:
            first = new_alerts[0]
            msg = f"{first.dx_call} su {first.freq_khz:.1f} kHz ({first.band}, {first.mode})"
            if len(new_alerts) > 1: msg += f" e altri {len(new_alerts)-1} spot"
            self.tray_icon.showMessage("🚨 DX Alert!", msg, QSystemTrayIcon.MessageIcon.Information, 5000)
            self._notify_alert(first, len(new_alerts) - 1)

    # ---------- Sorgente dati: Cluster o WSJT-X (41) ----------
    def _on_source_changed(self, _index):
        source = self.source_combo.currentData() or "cluster"
        QSettings().setValue("source/data_source", source)
        self._activate_source(source)

    def _activate_source(self, source):
        previous = getattr(self, "data_source", source)
        if previous != source:
            labels = {
                "cluster": "Cluster",
                "wsjtx": "Decodifiche WSJT-X",
                "pskr": "PSK Reporter",
                "sota": "SOTA",
                "pota": "POTA",
            }
            self._source_switches.append((
                datetime.now(timezone.utc),
                f"— cambio sorgente: {labels.get(source, source)} —"))
            self._source_switches = self._source_switches[-5:]
        self.data_source = source
        # Ferma il timer della sorgente precedente
        if hasattr(self, "timer"):
            self.timer.stop()
        self._stop_wsjtx_listener()
        # Il listener UDP resta comunque attivo in ogni modalità: serve al
        # ponte verso WavelogGate (fine QSO incluso). Le decodifiche sono
        # solo mostrate quando la sorgente visualizzata è WSJT-X.
        self._start_wsjtx_listener()
        if self.data_source == "wsjtx":
            self.source_status_label.setText(
                f"WSJT-X in ascolto su UDP :{self.port_spin.value()} — in attesa di decodifiche…"
            )
            self._prune_spots()
            self._apply_filter()
        elif self.data_source == "pskr":
            self.pskr_provider.receiver_callsign = QSettings().value(
                "user/pskr_receiver", "IZ0FIU", type=str)
            self.source_status_label.setText(
                f"PSK Reporter: ricezioni di {self.pskr_provider.receiver_callsign} "
                "(aggiornamento ogni 10 minuti)…"
            )
            self._on_pskr_timer()
            self.pskr_timer.start()
        elif self.data_source in ("sota", "pota"):
            label = "SOTA" if self.data_source == "sota" else "POTA"
            self.source_status_label.setText(
                f"{label}: attivazioni in ascolto (aggiornamento ogni minuto)…"
            )
            if hasattr(self, "timer"):
                self.timer.start(self.REFRESH_MS)
                self.refresh()
        else:  # cluster
            self.source_status_label.setText("")
            if hasattr(self, "timer"):
                self.timer.start(self.REFRESH_MS)
                self.refresh()

    def _on_pskr_timer(self):
        spots, error = self.pskr_provider.fetch(minutes=30)
        if error:
            if "rate limit" in error.lower():
                # Backoff progressivo: +10 min per ogni 429 (max 40 min).
                # Il timer regolare resta fermo: scheduliamo la ripresa
                # manualmente per allungare l'intervallo.
                self._pskr_backoff_min = min(40, max(10, self._pskr_backoff_min + 10))
                self.pskr_timer.stop()
                QTimer.singleShot(self._pskr_backoff_min * 60 * 1000, self._pskr_resume)
                self.source_status_label.setStyleSheet("color: #e3a008; font-size: 11px;")
                self.source_status_label.setText(
                    f"⚠ PSK Reporter: rate limit (429) — riprovo tra {self._pskr_backoff_min} minuti")
                return
            self.source_status_label.setStyleSheet("color: #dc3545; font-size: 11px;")
            self.source_status_label.setText(f"⚠ PSK Reporter: {error}")
            return
        # Successo: azzera il backoff
        self._pskr_backoff_min = 0
        self.source_status_label.setStyleSheet("color: #888; font-size: 11px;")
        if spots:
            self._prune_spots()
            known = {s.id for s in self.all_spots}
            fresh = [s for s in spots if s.id not in known]
            self.all_spots.extend(fresh)
            if len(self.all_spots) > self.MAX_SPOTS_IN_MEMORY:
                self.all_spots.sort(key=lambda s: s.timestamp, reverse=True)
                self.all_spots = self.all_spots[: self.MAX_SPOTS_IN_MEMORY]
            self.last_refresh_ts = time.monotonic()
            self.source_status_label.setText(
                f"PSK Reporter: {len(self.all_spots)} ricezioni di "
                f"{self.pskr_provider.receiver_callsign} (aggiorno ogni 10 minuti)"
            )
            self._apply_filter()
        else:
            self.source_status_label.setText(
                f"PSK Reporter: nessuna ricezione negli ultimi 30 minuti "
                f"(controlla la spunta \"Abilita rilevamento PSK Reporter\" in WSJT-X "
                f"e l'attività della banda)"
            )

    def _pskr_resume(self):
        """Riprende il polling regolare dopo un backoff (429)."""
        if self.data_source == "pskr":
            self.pskr_timer.start()
            self._on_pskr_timer()

    @staticmethod
    def _parse_relay_targets(text: str):
        """"127.0.0.1:2238, 10.0.0.5:2237" -> [(host, porta), ...]"""
        targets = []
        for part in (text or "").replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            host, _sep, port = part.rpartition(":")
            if not host or not port.isdigit():
                continue
            targets.append((host.strip(), int(port)))
        return targets

    def _on_relay_changed(self):
        QSettings().setValue("source/relay_targets", self.relay_edit.text().strip())
        # Riavvia il listener per applicare i nuovi destinatari (il ponte è
        # attivo in ogni modalità di visualizzazione)
        self._stop_wsjtx_listener()
        self._start_wsjtx_listener()
        if self.data_source == "wsjtx":
            self.source_status_label.setText(
                f"WSJT-X in ascolto su UDP :{self.port_spin.value()} — in attesa di decodifiche…"
            )

    # ---------- Dialogo Impostazioni ----------
    def _open_settings(self):
        self._show_settings_page(QSettings().value(
            "ui/settings_page", "stazione", type=str))
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _open_settings_page(self, page):
        """Apre il dialogo direttamente sulla sezione richiesta."""
        self._show_settings_page(page)
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _open_rig_test(self):
        self._open_settings_page("radio")
        QTimer.singleShot(50, self._test_rig)

    def _apply_settings(self):
        """OK: applica e salva stazione, log ADIF, avvisi e sorgenti."""
        self._on_locator_changed()
        self._on_relay_changed()
        self._on_wsjtx_port_changed(self.port_spin.value())
        self._on_unit_changed(self.unit_combo.currentIndex())

        call = self.callsign_edit.text().strip().upper()
        QSettings().setValue("user/callsign", call)
        QSettings().setValue("alerts/sound_enabled", self.sound_cb.isChecked())
        QSettings().setValue("alerts/voice_enabled", self.voice_cb.isChecked())
        QSettings().setValue("alerts/volume", self.volume_slider.value())
        QSettings().setValue("alerts/voice_engine",
                             self.voice_engine_combo.currentData() or "system")
        self.alert_sounds.set_voice_engine(
            self.voice_engine_combo.currentData() or "system")
        self.alert_sounds.set_volume(self.volume_slider.value() / 100.0)

        QSettings().setValue("rig/enabled", self.rig_cb.isChecked())
        QSettings().setValue("rig/host", self.rig_host_edit.text().strip()
                             or "127.0.0.1")
        QSettings().setValue("rig/port", self.rig_port_spin.value())
        QSettings().setValue("rig/set_mode", self.rig_mode_cb.isChecked())
        QSettings().setValue("rig/reply_wsjtx", self.rig_reply_cb.isChecked())
        if hasattr(self, "rig_action"):
            self.rig_action.blockSignals(True)
            self.rig_action.setChecked(self.rig_cb.isChecked())
            self.rig_action.blockSignals(False)
        QSettings().setValue("updates/check", self.updates_cb.isChecked())
        QSettings().setValue("push/telegram_enabled",
                             self.telegram_cb.isChecked())
        QSettings().setValue("push/telegram_token",
                             self.telegram_token_edit.text().strip())
        QSettings().setValue("push/telegram_chat_id",
                             self.telegram_chat_edit.text().strip())
        QSettings().setValue("push/ntfy_enabled", self.ntfy_cb.isChecked())
        QSettings().setValue("push/ntfy_topic",
                             self.ntfy_topic_edit.text().strip())
        QSettings().setValue("push/ntfy_server",
                             self.ntfy_server_edit.text().strip()
                             or "https://ntfy.sh")

        new_adif = self.adif_path_edit.text().strip()
        if new_adif != self.adif_path:
            self.adif_path = new_adif
            QSettings().setValue("log/adif_path", new_adif)
            self._load_adif(notify=True)

        pskr = self.pskr_edit.text().strip().upper()
        QSettings().setValue("user/pskr_receiver", pskr)
        self.pskr_provider.receiver_callsign = pskr
        if self.wsjtx_listener is not None:
            self.wsjtx_listener.my_call = self._my_callsign()
        if self.data_source == "pskr":
            self._on_pskr_timer()   # aggiorna subito con il nuovo nominativo
        self.settings_dialog.accept()

    def _cancel_settings(self):
        """Annulla: ripristina i valori salvati nei campi."""
        s = QSettings()
        self.locator_edit.setText(s.value("user/locator", "", type=str))
        self.callsign_edit.setText(s.value("user/callsign", "", type=str))
        self.pskr_edit.setText(s.value("user/pskr_receiver", "IZ0FIU", type=str))
        self.relay_edit.setText(s.value("source/relay_targets", "", type=str))
        self.port_spin.setValue(s.value("source/wsjtx_port", 2237, type=int))
        self.adif_path_edit.setText(s.value("log/adif_path", "", type=str))
        for widget in (self.sound_cb, self.voice_cb, self.volume_slider):
            widget.blockSignals(True)
        self.sound_cb.setChecked(s.value("alerts/sound_enabled", True, type=bool))
        self.voice_cb.setChecked(s.value("alerts/voice_enabled", True, type=bool))
        self.volume_slider.setValue(s.value("alerts/volume", 70, type=int))
        engine_idx = self.voice_engine_combo.findData(
            s.value("alerts/voice_engine", "system", type=str))
        if engine_idx < 0:
            engine_idx = self.voice_engine_combo.findData("system")
        self.voice_engine_combo.blockSignals(True)
        self.voice_engine_combo.setCurrentIndex(engine_idx)
        self.voice_engine_combo.blockSignals(False)
        self._update_voice_engine_status()
        for widget in (self.sound_cb, self.voice_cb, self.volume_slider):
            widget.blockSignals(False)
        self.rig_cb.setChecked(s.value("rig/enabled", False, type=bool))
        if hasattr(self, "rig_action"):
            self.rig_action.blockSignals(True)
            self.rig_action.setChecked(self.rig_cb.isChecked())
            self.rig_action.blockSignals(False)
        self.rig_host_edit.setText(s.value("rig/host", "127.0.0.1", type=str))
        self.rig_port_spin.setValue(s.value("rig/port", 4532, type=int))
        self.rig_mode_cb.setChecked(s.value("rig/set_mode", False, type=bool))
        self.rig_reply_cb.setChecked(
            s.value("rig/reply_wsjtx", True, type=bool))
        self.rig_status_label.setText("")
        self.updates_cb.setChecked(s.value("updates/check", True, type=bool))
        self.telegram_cb.setChecked(
            s.value("push/telegram_enabled", False, type=bool))
        self.telegram_token_edit.setText(
            s.value("push/telegram_token", "", type=str))
        self.telegram_chat_edit.setText(
            s.value("push/telegram_chat_id", "", type=str))
        self.ntfy_cb.setChecked(
            s.value("push/ntfy_enabled", False, type=bool))
        self.ntfy_topic_edit.setText(
            s.value("push/ntfy_topic", "", type=str))
        self.ntfy_server_edit.setText(
            s.value("push/ntfy_server", "https://ntfy.sh", type=str))
        self.push_status_label.setText(
            "Le push partono solo con un canale abilitato e salvato (OK).")
        idx = self.unit_combo.findData(s.value("ui/distance_unit", "km", type=str))
        if idx >= 0:
            self.unit_combo.setCurrentIndex(idx)
        self.settings_dialog.reject()

    def _start_wsjtx_listener(self):
        port = self.port_spin.value()
        targets = self._parse_relay_targets(self.relay_edit.text())
        settings = QSettings()
        self.wsjtx_listener = WSJTXListener(
            port, relay_targets=targets, my_call=self._my_callsign(),
            display_port=settings.value("source/wsjtx_display_port", 2240,
                                        type=int),
            bridge_port=settings.value("source/wsjtx_bridge_port", 2241,
                                       type=int))
        if targets:
            log.info("Ponte UDP: inoltro verso %s", ", ".join(f"{h}:{p}" for h, p in targets))
        self.wsjtx_listener.decode_received.connect(self._on_wsjtx_decode)
        self.wsjtx_listener.status_received.connect(self._on_wsjtx_status)
        self.wsjtx_listener.listening_changed.connect(
            self._on_wsjtx_listening, Qt.QueuedConnection)

    def _stop_wsjtx_listener(self):
        if self.wsjtx_listener is not None:
            try:
                self.wsjtx_listener.decode_received.disconnect()
                self.wsjtx_listener.status_received.disconnect()
                self.wsjtx_listener.listening_changed.disconnect()
            except (TypeError, RuntimeError):
                pass
            self.wsjtx_listener.stop()
            self.wsjtx_listener.deleteLater()
            self.wsjtx_listener = None

    def _on_wsjtx_port_changed(self, value):
        QSettings().setValue("source/wsjtx_port", value)
        # Riavvia il listener (sempre attivo, anche fuori dalla vista WSJT-X)
        self._stop_wsjtx_listener()
        self._start_wsjtx_listener()
        if self.data_source == "wsjtx":
            self.source_status_label.setText(
                f"WSJT-X in ascolto su UDP :{value} — in attesa di decodifiche…"
            )

    def _on_wsjtx_listening(self, ok, err=""):
        if ok:
            if self.data_source == "wsjtx":
                self.source_status_label.setStyleSheet("color: #888; font-size: 11px;")
                self.source_status_label.setText(
                    f"WSJT-X in ascolto su UDP :{self.port_spin.value()} — in attesa di decodifiche…"
                )
            return
        log.warning("Listener UDP non avviato: %s", err)
        if self.data_source == "wsjtx":
            self.source_status_label.setStyleSheet("color: #dc3545; font-size: 11px; font-weight: bold;")
            self.source_status_label.setText(
                f"❌ Porta UDP {self.port_spin.value()} occupata da un altro programma "
                f"({err}). Chiudi l'altro programma oppure cambia porta qui e in WSJT-X "
                f"(Settings > Reporting > UDP Server)."
            )
        else:
            # Fuori dalla vista WSJT-X l'errore riguarda il ponte (log QSO)
            self.statusBar().showMessage(
                f"❌ Ponte UDP non attivo: porta {self.port_spin.value()} occupata ({err})",
                8000)

    # ---------- Aggiornamento differito della lista (burst WSJT-X) ----------
    def _schedule_filter_refresh(self):
        """Accoda un solo aggiornamento lista entro 600 ms (vedi sopra)."""
        if getattr(self, "_filter_refresh_pending", False):
            return
        self._filter_refresh_pending = True
        QTimer.singleShot(600, self._flush_filter_refresh)

    def _flush_filter_refresh(self):
        self._filter_refresh_pending = False
        self._prune_spots()
        self._apply_filter()

    def _on_wsjtx_decode(self, spot):
        """Nuova decodifica FT8/FT4/JT... via UDP (41).

        Fuori dalla vista WSJT-X la decodifica è ignorata ai fini della
        lista: il listener resta attivo solo per inoltrare i datagrammi
        (ponte verso WavelogGate), fine QSO incluso."""
        if getattr(self, "data_source", "cluster") != "wsjtx":
            return
        self._prune_spots()
        if len(self.all_spots) >= self.MAX_SPOTS_IN_MEMORY:
            self.all_spots.sort(key=lambda s: s.timestamp, reverse=True)
            self.all_spots = self.all_spots[: self.MAX_SPOTS_IN_MEMORY - 1]
        self.all_spots.append(spot)
        self.last_refresh_ts = time.monotonic()
        # A fine periodo FT8 arrivano decine di decodifiche insieme:
        # ricostruire tabella e mappa per ciascuna rende l'interfaccia
        # a scatti (anche trascinando le colonne). Aggiorna a raffica chiusa.
        self._schedule_filter_refresh()

        # "Ti sta chiamando": avviso immediato, distinto dall'alert normale
        if getattr(spot, "calling_me", False):
            self._notified_ids.add(spot.id)  # evita il doppio avviso da _check_alerts
            self._notify_calling(spot)

    def _on_wsjtx_status(self, info):
        self.wsjtx_last_status = info
        if getattr(self, "data_source", "cluster") != "wsjtx":
            return  # etichetta riservata alla vista WSJT-X
        dial = info.get("dial_hz")
        parts = [f"WSJT-X in ascolto su UDP :{self.port_spin.value()}"]
        if dial:
            parts.append(f"dial {dial / 1000:.1f} kHz")
        if info.get("de_call"):
            parts.append(f"DE {info['de_call']}")
        if info.get("dx_call"):
            parts.append(f"DX {info['dx_call']}")
        if info.get("de_grid"):
            parts.append(f"griglia {info['de_grid']}")
        parts.append(f"{info.get('decodes', 0)} decodifiche")
        parts.append(f"{info.get('datagrams', 0)} datagrammi")
        if self.wsjtx_listener and self.wsjtx_listener.relay_targets:
            parts.append(f"{self.wsjtx_listener.forwarded_count} inoltrati → "
                         + ", ".join(f"{h}:{p}" for h, p in self.wsjtx_listener.relay_targets))
        self.source_status_label.setText(" — ".join(parts))

    def _prune_spots(self):
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self.SPOT_TTL_SECONDS)
        kept = [s for s in self.all_spots if s.timestamp >= cutoff]
        if len(kept) > self.MAX_SPOTS_IN_MEMORY:
            kept.sort(key=lambda s: s.timestamp, reverse=True)
            kept = kept[: self.MAX_SPOTS_IN_MEMORY]
        self.all_spots = kept

    def refresh(self):
        # In modalità WSJT-X/PSKR la rete cluster non viene interrogata (41).
        if self.data_source == "wsjtx":
            self._prune_spots()
            self._apply_filter()
            return
        if self.data_source == "pskr":
            self._on_pskr_timer()
            return
        if self.data_source in ("sota", "pota"):
            provider = (self.sota_provider if self.data_source == "sota"
                        else self.pota_provider)
            try:
                new_spots = provider.fetch_spots(limit=500)
                self._hide_error()
            except Exception as e:
                logging.error("Errore fetch %s: %s", self.data_source, e)
                self._show_error(
                    "Errore di rete: impossibile aggiornare gli spot. "
                    "Riprovo tra 60 secondi.")
                return
            by_id = {s.id: s for s in self.all_spots}
            for s in new_spots:
                by_id[s.id] = s
            cutoff = (datetime.now(timezone.utc)
                      - timedelta(seconds=self.SPOT_TTL_SECONDS))
            kept = [s for s in by_id.values() if s.timestamp >= cutoff]
            if len(kept) > self.MAX_SPOTS_IN_MEMORY:
                kept.sort(key=lambda s: s.timestamp, reverse=True)
                kept = kept[:self.MAX_SPOTS_IN_MEMORY]
            self.all_spots = kept
            self.last_refresh_ts = time.monotonic()
            self._apply_filter()
            return
        selected_bands = self._get_selected_bands()
        extra = {}
        
        if len(selected_bands) == 0:
            self.all_spots = []
            self._apply_filter()
            return
        elif len(selected_bands) == 1:
            extra["band"] = selected_bands[0]
            limit = 300
        else:
            limit = 500
            
        self.provider.extra_params = extra
        
        try:
            new_spots = self.provider.fetch_spots(limit=limit)
            self._hide_error()
        except Exception as e:
            logging.error(f"Errore fetch spot: {e}")
            self._show_error("Errore di rete: impossibile aggiornare gli spot. Riprovo tra 60 secondi.")
            return

        by_id = {s.id: s for s in self.all_spots}
        for s in new_spots: by_id[s.id] = s
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self.SPOT_TTL_SECONDS)
        kept = [s for s in by_id.values() if s.timestamp >= cutoff]
        if len(kept) > self.MAX_SPOTS_IN_MEMORY:
            kept.sort(key=lambda s: s.timestamp, reverse=True)
            kept = kept[:self.MAX_SPOTS_IN_MEMORY]
        self.all_spots = kept
        self.last_refresh_ts = time.monotonic()
        self._apply_filter()

    def _apply_filter(self):
        filtered = self._current_filtered_view()
        filtered = sorted(filtered, key=lambda s: s.timestamp, reverse=True)
        alert_entries = self._get_alert_entries()
        self.spot_list.set_alerts(alert_entries)
        self.map.update_spots(filtered)
        self.spot_list.set_spots(
            filtered,
            separators=list(getattr(self, "_source_switches", [])))
        self._update_heat(filtered)
        self._update_status()

    def _current_filtered_view(self):
        filtered = self.all_spots

        if self.data_source == "wsjtx":
            # Le decodifiche locali non vanno filtrate con bande/modo/
            # continente pensati per il cluster: arrivano su una sola banda
            # (quella della radio) e non hanno il continente dello spotter.
            # Con i filtri del cluster restavano tutte nascoste.
            filtered = list(filtered)
        else:
            selected_bands = self._get_selected_bands()

            if len(selected_bands) < len(BANDS):
                filtered = [s for s in filtered if s.band in selected_bands]

            if self.current_mode:
                filtered = [s for s in filtered if s.mode_category == self.current_mode]
            # Il continente qui è quello dello spotter: per SOTA/POTA non ha
            # senso (conta l'attivatore), come per le decodifiche WSJT-X.
            if self.current_continent and self.data_source not in ("sota", "pota"):
                filtered = [s for s in filtered if s.spotter_continent == self.current_continent]

        if self.new_spots_cb.isChecked():
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=self.age_slider.value())
            filtered = [s for s in filtered if s.timestamp >= cutoff]

        return filtered

    def _update_status(self):
        filtered = self._current_filtered_view()
        with_coords = sum(1 for s in filtered if s.has_coords)
        
        selected_bands = self._get_selected_bands()
        if len(selected_bands) == len(BANDS):
            band_str = "tutte le bande"
        elif len(selected_bands) == 0:
            band_str = "nessuna banda"
        else:
            band_str = ", ".join(selected_bands)

        parts = [band_str]
        if self.data_source == "wsjtx":
            parts = ["decodifiche WSJT-X"]
        elif self.data_source in ("sota", "pota"):
            parts = ["attivazioni SOTA" if self.data_source == "sota"
                     else "attivazioni POTA"]
            if self.current_mode: parts.append(self.current_mode)
        elif self.current_mode: parts.append(self.current_mode)
        if self.data_source not in ("wsjtx", "sota", "pota") and self.current_continent: parts.append(f"spotter {self.current_continent}")
        if self.new_spots_cb.isChecked(): parts.append(f"solo nuovi ({self.age_slider.value()}m)")
        label = " / ".join(parts)
        
        age = f"{int(time.monotonic() - self.last_refresh_ts)}s fa" if self.last_refresh_ts else "—"
        self.statusBar().showMessage(
            f"{len(filtered)} spot ({with_coords} sulla mappa) — {label} — aggiornato {age}"
        )
        # Orologio UTC (0): sempre visibile nella barra di stato
        self.status_utc.setText(f"{datetime.now(timezone.utc):%H:%M} UTC")

def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if "--smoke-test" in sys.argv:
        # Test automatico del pacchetto (usato da check.sh e da GitHub Actions):
        # costruisce la finestra e chiude dopo qualche secondo senza UI.
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            # Senza display il plugin offscreen non deve tentare GLX (su alcune
            # build fallisce con "Could not initialize GLX").
            os.environ.pop("DISPLAY", None)
            os.environ.pop("WAYLAND_DISPLAY", None)
        os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
        os.environ.setdefault(
            "QTWEBENGINE_CHROMIUM_FLAGS",
            "--disable-gpu --no-sandbox --in-process-gpu")
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(APP_ICON))
    app.setOrganizationName("DXClusterMap")
    app.setApplicationName("DXClusterMap")
    if sys.platform.startswith("linux"):
        # associa la finestra al file .desktop (icona corretta in Wayland/GNOME)
        app.setDesktopFileName("io.github.iz0fiu.DXClusterMap")
    app.setQuitOnLastWindowClosed(False)

    win = MainWindow()
    win.show()

    # Controllo nuove release dopo l'avvio (saltato nei test automatici)
    if ("--smoke-test" not in sys.argv
            and QSettings().value("updates/check", True, type=bool)):
        QTimer.singleShot(2500, win.update_checker.start)

    if "--smoke-test" in sys.argv:
        def _smoke_ok():
            # Se la voce neurale è inclusa nel pacchetto, verifica anche che
            # il modello si carichi e produca un WAV (senza riprodurlo).
            try:
                import piper_voice
                if piper_voice.available():
                    import tempfile
                    voice_wav = os.path.join(
                        tempfile.gettempdir(), "dxcm_voice_smoke.wav")
                    if not piper_voice.get_engine().synthesize(
                            "Prova della voce", voice_wav):
                        print("SMOKE VOCE FALLITA", flush=True)
                        app.exit(1)
                        return
                    os.unlink(voice_wav)
                    print("SMOKE VOCE OK", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"SMOKE VOCE FALLITA: {exc}", flush=True)
                app.exit(1)
                return
            print("SMOKE OK", flush=True)
            app.quit()
        QTimer.singleShot(8000, _smoke_ok)
        sys.exit(app.exec())

    timer = QTimer()
    timer.start(200)
    timer.timeout.connect(lambda: None)

    sys.exit(app.exec())

if __name__ == "__main__":
    main()
