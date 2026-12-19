#!/usr/bin/env bash
# Verifica che l'app sia pronta per il commit: compilazione + smoke test
# headless (crea la finestra, controlla dock/menubar/filtri, chiude).
set -eo pipefail

cd "$(dirname "$(readlink -f "$0")")"

PY="${PY:-.venv/bin/python}"
[ -x "$PY" ] || PY="python3"

echo "→ 1/2 Compilazione di tutti i moduli Python…"
"$PY" -m py_compile *.py providers/*.py
echo "   OK"

echo "→ 2/2 Smoke test interfaccia (offscreen)…"
QT_QPA_PLATFORM=offscreen "$PY" - <<'EOF'
import sys
sys.path.insert(0, ".")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication, Qt
QCoreApplication.setOrganizationName("DXClusterMap")
QCoreApplication.setApplicationName("DXClusterMap")
app = QApplication(sys.argv)

import main
from version import __version__

w = main.MainWindow()
w.show()

# Controlli essenziali: se qualcuno rompe la UI, qui si vede subito
assert w.dock_spot is not None, "dock Spot mancante"
assert w.dock_detail is not None, "dock Dettaglio mancante"
assert w.menuBar().actions(), "menubar vuota"
assert w.source_combo.count() >= 3, "sorgenti mancanti"
assert w.band_checkboxes, "menu bande vuoto"
assert w.spot_list is not None, "lista spot mancante"
assert w.map is not None, "mappa mancante"
assert w.locator_edit is not None, "dialogo impostazioni mancante"
assert w.adif is not None, "log ADIF mancante"
assert w.adif_path_edit is not None, "campo ADIF mancante"
assert w.sound_cb is not None and w.voice_cb is not None, "opzioni audio mancanti"
assert w.voice_engine_combo is not None, "selettore voce mancante"
assert w.voice_engine_combo.count() == 2, "motori vocali mancanti"
assert w.voice_engine_status is not None, "stato voce mancante"
assert w.voice_engine_status.text(), "stato voce vuoto"

# Impostazioni a schede laterali e menu riorganizzato
assert set(w.settings_pages) == {
    "stazione", "adif", "avvisi", "filtri", "radio", "sorgenti",
    "aggiornamenti"}, "pagine impostazioni mancanti"
assert w.settings_stack.count() == len(w.settings_pages), \
    "schede impostazioni non allineate"
w._show_settings_page("radio")
assert w.settings_stack.currentIndex() == w.settings_pages["radio"], \
    "selezione pagina Radio errata"
assert w.settings_list.currentRow() == w.settings_pages["radio"], \
    "barra laterale non sincronizzata"
assert w.new_spots_action is not None and w.rig_action is not None, \
    "menu Filtri/Radio incompleto"
assert w.new_spots_cb.parent() is not None, "filtro spot nuovi fuori pagina"
# Il toggle del menu deve restare sincronizzato con la casella nelle impostazioni
_prev_new_spots = w.new_spots_cb.isChecked()
w.new_spots_action.setChecked(not _prev_new_spots)
assert w.new_spots_cb.isChecked() is (not _prev_new_spots), \
    "menu Filtri e impostazioni non sincronizzati"
w.new_spots_action.setChecked(_prev_new_spots)
w.alert_sounds.set_voice_engine("piper")
assert w.alert_sounds._engine_name == "piper", "motore Piper non selezionato"
w.alert_sounds.set_voice_engine("system")
assert w.alert_sounds._engine_name == "system", "motore di sistema non ripristinato"

# Parser ADIF e worked-before (file temporaneo)
import os, tempfile
from adif_log import AdifLog, NEW_BAND, NEW_COUNTRY, WORKED
fd, adi = tempfile.mkstemp(suffix=".adi")
os.close(fd)
with open(adi, "wb") as fh:
    fh.write(b"<ADIF_VER:5>3.1.4<EOH>\n"
             b"<CALL:6>IK1XYZ<BAND:3>20m<MODE:3>FT8<COUNTRY:5>Italy<EOR>\n"
             b"<CALL:5>W1ABC<BAND:3>40m<MODE:3>FT8<EOR>\n")
log = AdifLog()
assert log.load(adi), "ADIF non caricato"
assert log.status_for("IK1XYZ", "20m") == WORKED, "worked-before errato"
assert log.status_for("IK1XYZ", "15m") == NEW_BAND, "nuova banda errata"
assert log.status_for("JA1ABC", "20m") == NEW_COUNTRY, "nuovo DXCC errato"
os.unlink(adi)

# Riconoscimento "ti sta chiamando" nelle decodifiche WSJT-X
from wsjtx_listener import WSJTXListener
call, _grid, mine = WSJTXListener._extract_call_and_grid("W1ABC IZ0FIU -10", "IZ0FIU")
assert call == "W1ABC" and mine, "chiamata a noi non riconosciuta"
call, _grid, mine = WSJTXListener._extract_call_and_grid("CQ IK1XYZ JN45", "IZ0FIU")
assert call == "IK1XYZ" and not mine, "CQ scambiato per chiamata"
# Diretto a un'altra stazione: il DX da chiamare è il mittente (2ª parola),
# come nel doppio clic di WSJT-X ('IK1XYZ OD5ZZ -05' -> OD5ZZ, non IK1XYZ)
call, _grid, mine = WSJTXListener._extract_call_and_grid("IK1XYZ OD5ZZ -05", "IZ0FIU")
assert call == "OD5ZZ" and not mine, "DX errato su messaggio diretto ad altri"
call, _grid, mine = WSJTXListener._extract_call_and_grid("CQ DX OD5ZZ JO32", "IZ0FIU")
assert call == "OD5ZZ", "CQ DX non riconosciuto"

# Dialogo passaggi satelliti (con posizione di prova)
w.user_lat, w.user_lng = 41.9, 12.5
w._open_passes_dialog()
assert w.passes_dialog is not None and w.passes_dialog.table is not None, "dialogo passaggi mancante"
w.passes_dialog.close()

# Scheda completa dei dati solari e della propagazione
from solar_provider import SolarData
from solar_dialog import SolarDetailsDialog
sample = SolarData(
    ok=True, sfi=114, a_index=5, k_index=1, sunspots=70, xray="B6.2",
    solarwind="440.4", signal_noise="S0-S1", aurora=1,
    updated=" 03 Dec 2026 1959 GMT",
    band_conditions={"80m-40m Day": "Fair", "80m-40m Night": "Good"})
dlg = SolarDetailsDialog(sample, w)
assert dlg.updated_label.text() == "Ultimo aggiornamento alle 03 Dec 19:59 GMT", "data solare errata"
assert dlg._band_labels[("80m-40m", "Day")].text() == "Fair", "condizioni banda errate"
assert dlg._value_labels["aurora"].text() == "1", "aurora mancante"
dlg.close()

# La scheda si apre cliccando il pannello compatto
from PySide6.QtTest import QTest
w.solar_dashboard._last = sample
QTest.mouseClick(w.solar_dashboard, Qt.LeftButton)
assert w.solar_dashboard._dialog is not None, "scheda solare non creata"
assert w.solar_dashboard._dialog.isVisible(), "scheda solare non aperta"
w.solar_dashboard._dialog.close()

# Il menu satelliti si popola con i TLE in cache (se presente)
from satellite_provider import SatelliteProvider
tles = SatelliteProvider()._parse(
    open(SatelliteProvider.CACHE_FILE, encoding="utf-8").read()
) if __import__("os").path.exists(SatelliteProvider.CACHE_FILE) else []
if tles:
    w._populate_sat_menu(tles)
    assert w.sat_checkboxes, "menu satelliti non popolato"
    assert w.selected_sats, "nessun satellite selezionato di default"
    print(f"   satelliti: {len(w.sat_checkboxes)} in elenco, selezionati {len(w.selected_sats)}")

# Client Hamlib rigctld, provato contro un server finto locale
import socket as _socket
import threading as _threading
from rig_control import RigClient, RigError, hamlib_mode


class _FakeRigctld:
    """Minimo rigctld TCP per verificare il protocollo senza radio."""

    def __init__(self):
        self.sock = _socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.freq = 14_074_000
        self.ptt = 0
        self.modes = []
        self.alive = True
        self.supports_version = True
        self.reject_modes = set()
        _threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while self.alive:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            _threading.Thread(target=self._handle, args=(conn,),
                              daemon=True).start()

    def _handle(self, conn):
        with conn:
            buf = b""
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    return
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    cmd = line.decode("ascii", "replace").strip()
                    if cmd == "v":
                        reply = ("Hamlib finto 4.7.2\n"
                                 if self.supports_version else "RPRT -11\n")
                    elif cmd == "f":
                        reply = f"{self.freq}\n"
                    elif cmd == "t":
                        reply = f"{self.ptt}\n"
                    elif cmd.startswith("F "):
                        self.freq = int(cmd[2:])
                        reply = "RPRT 0\n"
                    elif cmd.startswith("M "):
                        mode = cmd[2:].split()[0]
                        if mode in self.reject_modes:
                            reply = "RPRT -11\n"
                        else:
                            self.modes.append(cmd[2:])
                            reply = "RPRT 0\n"
                    else:
                        reply = "RPRT -1\n"
                    conn.sendall(reply.encode())

    def close(self):
        self.alive = False
        try:
            self.sock.close()
        except OSError:
            pass


srv = _FakeRigctld()
cli = RigClient("127.0.0.1", srv.port, timeout=1.0)
assert cli.get_freq() == 14_074_000, "lettura frequenza rigctld errata"
cli.set_freq(7_074_000)
assert srv.freq == 7_074_000, "scrittura frequenza rigctld errata"
assert cli.get_ptt() is False, "lettura PTT errata"
cli.set_mode("USB")
assert srv.modes and srv.modes[-1].startswith("USB"), "invio modo errato"
assert "Hamlib finto" in cli.test(), "test connessione rigctld errato"
srv.supports_version = False
assert "MHz" in cli.test() and "Hamlib" not in cli.test(), \
    "test troppo severo con versione non disponibile"
srv.supports_version = True
srv.ptt = 1
assert cli.get_ptt() is True, "PTT in trasmissione non rilevato"
srv.close()
_probe = _socket.socket()
_probe.bind(("127.0.0.1", 0))
_free_port = _probe.getsockname()[1]
_probe.close()
try:
    RigClient("127.0.0.1", _free_port, timeout=0.3).get_freq()
    raise AssertionError("connessione a rigctld assente non segnalata")
except RigError:
    pass
assert hamlib_mode("FT8", 14.074) == "PKTUSB", "modo digitale errato"
assert hamlib_mode("CW", 7.0) == "CW", "modo CW errato"
assert hamlib_mode("SSB", 3.7) == "LSB", "modo SSB errato"
assert w.btn_tune is not None, "pulsante sintonizzazione mancante"
assert w.rig_cb is not None and w.rig_test_btn is not None, "impostazioni radio mancanti"

# Sintonizzazione completa dal doppio clic, con server finto
import time as _time
from PySide6.QtCore import QSettings as _QS
_srv = _FakeRigctld()
_qs = _QS()
_prev_rig = {k: _qs.value(k) for k in
             ("rig/enabled", "rig/host", "rig/port", "rig/set_mode")}
_qs.setValue("rig/enabled", True)
_qs.setValue("rig/host", "127.0.0.1")
_qs.setValue("rig/port", _srv.port)
_qs.setValue("rig/set_mode", True)
_srv.reject_modes = {"PKTUSB"}


class _Spot:
    dx_call = "LZ73TRC"
    freq_khz = 14074.0
    mode = "FT8"


def _wait_rig():
    deadline = _time.time() + 5
    while w._rig_busy and _time.time() < deadline:
        app.processEvents()
        _time.sleep(0.02)
    app.processEvents()
    return _time.time() < deadline


w.spot_list.spot_activated.emit(_Spot())
assert _wait_rig(), "sintonizzazione bloccata"
assert _srv.freq == 14_074_000, "frequenza non inviata alla radio"
assert "LZ73TRC" in w.status_rig.text(), "esito sintonizzazione non mostrato"
assert _srv.modes and _srv.modes[-1].startswith("USB"), \
    "fallback USB-D → USB non riuscito"

# In trasmissione non si deve cambiare frequenza
_srv.ptt = 1
_prev_freq = _srv.freq


class _Spot2(_Spot):
    freq_khz = 7074.0


w._tune_radio(_Spot2())
assert _wait_rig(), "blocco PTT bloccato"
assert _srv.freq == _prev_freq, "frequenza cambiata durante la trasmissione"
assert "trasmissione" in w.statusBar().currentMessage(), "blocco PTT non segnalato"
_srv.close()
for _k, _v in _prev_rig.items():
    if _v is None:
        _qs.remove(_k)
    else:
        _qs.setValue(_k, _v)

# Controllo aggiornamenti: confronto versioni e preferenza
from update_check import parse_version, is_newer
assert parse_version("v2.3.1") == (2, 3, 1), "versione release non interpretata"
assert is_newer("v2.3.1", "2.2.0"), "nuova release non rilevata"
assert not is_newer("v2.2.0", "2.2.0"), "stessa release segnalata come nuova"
assert not is_newer("v2.1.9", "2.2.0"), "release vecchia segnalata come nuova"
assert w.updates_cb is not None, "opzione aggiornamenti mancante"
_prev_skip = _qs.value("updates/skipped_version")
_qs.setValue("updates/skipped_version", "9.9.9")
w._on_update_available({"version": "9.9.9", "url": ""})  # nessun popup
if _prev_skip is None:
    _qs.remove("updates/skipped_version")
else:
    _qs.setValue("updates/skipped_version", _prev_skip)

# Cambio sorgente Cluster → WSJT-X: le decodifiche non devono essere
# nascoste dai filtri del cluster e la lista deve separare i due blocchi
# con una riga rossa.
from datetime import datetime as _dt, timedelta as _td, timezone as _tz
from models import Spot as _RealSpot
_now = _dt.now(_tz.utc)
_prev_all = list(w.all_spots)
_prev_src = w.data_source
_prev_switches = list(getattr(w, "_source_switches", []))
_prev_bands = {n: cb.isChecked() for n, cb in w.band_checkboxes.items()}
_prev_continent = w.current_continent
for _cb in w.band_checkboxes.values():
    _cb.blockSignals(True)
    _cb.setChecked(False)
w.band_checkboxes["30m"].setChecked(True)
w.current_continent = "EU"
_old = _RealSpot(spotter="SPOTTER", dx_call="OLD1X", freq_khz=10130.0,
                 mode="CW", comment="vecchio spot cluster",
                 timestamp=_now - _td(minutes=10), source="cluster")
_new = _RealSpot(spotter="WSJT-X", dx_call="NEW1X", freq_khz=14074.0,
                 mode="FT8", comment="CQ NEW1X JO32",
                 timestamp=_now - _td(seconds=5), source="wsjtx")
w.all_spots = [_old]
w._source_switches = [(_now - _td(minutes=1),
                       "— cambio sorgente: Decodifiche WSJT-X —")]
w.data_source = "wsjtx"
w._on_wsjtx_decode(_new)
w._flush_filter_refresh()
assert _new in w._current_filtered_view(), \
    "decodifica WSJT-X nascosta dai filtri del cluster"
assert w.spot_list.rowCount() == 3, "riga separatore sorgente mancante"
assert w.spot_list._separator_rows, "nessuna riga separatore registrata"
_sep_row = w.spot_list._separator_rows[0]
assert "WSJT-X" in (w.spot_list.item(_sep_row, 0).text() or ""), \
    "testo separatore sorgente errato"
assert w.spot_list._spot_at_row(_sep_row) is None, \
    "la riga separatore non deve corrispondere a uno spot"
assert w.spot_list._spot_at_row(_sep_row + 1) is _old, \
    "mappatura righe dopo il separatore errata"
w.all_spots = _prev_all
w._source_switches = _prev_switches
w.data_source = _prev_src
for _n, _v in _prev_bands.items():
    w.band_checkboxes[_n].blockSignals(True)
    w.band_checkboxes[_n].setChecked(_v)
    w.band_checkboxes[_n].blockSignals(False)
w.current_continent = _prev_continent or None
w._apply_filter()

# Pulsante di pulizia elenco: riparte da zero
assert w.btn_clear_spots is not None, "pulsante pulizia elenco mancante"
_src_before_clear = w.data_source
w.data_source = "wsjtx"  # indipendente dalla sorgente salvata nel profilo
from models import Spot as _SpotCls
w.all_spots = [_SpotCls(spotter="S", dx_call="CLEARME", freq_khz=14074.0,
                        mode="FT8", comment="",
                        timestamp=_dt.now(_tz.utc), source="wsjtx")]
w._apply_filter()
assert w.spot_list.rowCount() >= 1, "spot di prova per pulizia mancante"
w.btn_clear_spots.click()
app.processEvents()
assert w.all_spots == [], "elenco non svuotato dal pulsante"
assert w.spot_list.rowCount() == 0, "tabella non svuotata dal pulsante"
assert w._source_switches == [], "separatori non rimossi alla pulizia"
w.data_source = _src_before_clear
w._apply_filter()

# Colonne della lista: trascinabili e ultima a riempimento
from PySide6.QtWidgets import QHeaderView as _HQ
_hdr = w.spot_list.horizontalHeader()
assert _hdr.sectionResizeMode(1) == _HQ.ResizeMode.Interactive, \
    "colonna DX non ridimensionabile"
assert _hdr.sectionResizeMode(7) == _HQ.ResizeMode.Stretch, \
    "ultima colonna non a riempimento"
assert not _hdr.stretchLastSection(), "stretch ultima sezione ancora attivo"

# Push Telegram/ntfy con HTTP finto (nessuna richiesta reale)
import push_notify as _pn


class _FakeResp:
    def __init__(self, payload=None, status=200):
        self._payload = payload or {"ok": True}
        self.status_code = status

    def json(self):
        return self._payload


_push_calls = []


def _fake_post(url, json=None, timeout=None):
    _push_calls.append((url, json))
    return _FakeResp()


def _fake_get(url, timeout=None):
    _push_calls.append((url, None))
    return _FakeResp({"result": [{"message": {"chat": {"id": 424242}}}] })


_orig_post, _orig_get = _pn.requests.post, _pn.requests.get
_pn.requests.post, _pn.requests.get = _fake_post, _fake_get
_prev_push_chat = _qs.value("push/telegram_chat_id")
try:
    _notifier = _pn.PushNotifier(cooldown_s=0)
    _pspot = _RealSpot(spotter="S", dx_call="PUSH1X", freq_khz=14074.0,
                       mode="FT8", comment="CQ <b>ciao</b>",
                       timestamp=_dt.now(_tz.utc), country="Italia",
                       source="wsjtx")
    _title, _body = _pn.alert_text(_pspot, 2)
    assert "+2 altri spot" in _body, "testo push alert errato"
    _err = _notifier._send_telegram("TOKEN", "123", _title, _body)
    assert _err == "", f"invio Telegram errato: {_err}"
    assert "botTOKEN/sendMessage" in _push_calls[-1][0], "URL Telegram errato"
    assert "&lt;b&gt;" in _push_calls[-1][1]["text"], "escaping HTML Telegram mancante"
    _cid, _cerr = _notifier._resolve_chat_id("TOKEN")
    assert _cid == "424242" and _cerr == "", "rilevazione chat_id errata"
    _err = _notifier._send_ntfy("https://ntfy.sh", "mio-topic",
                                _title, _body, 4)
    assert _err == "", f"invio ntfy errato: {_err}"
    assert _push_calls[-1][0] == "https://ntfy.sh/", "URL ntfy errato"
    assert _push_calls[-1][1]["topic"] == "mio-topic", "topic ntfy errato"
    assert _push_calls[-1][1]["priority"] == 4, "priorità ntfy errata"
    _ok, _msg = _notifier.test("telegram", {"telegram_token": "TOKEN",
                                            "telegram_chat_id": "123"})
    assert _ok, f"prova Telegram errata: {_msg}"
    _ok, _msg = _notifier.test("ntfy", {"ntfy_server": "https://ntfy.sh",
                                        "ntfy_topic": "mio-topic"})
    assert _ok, f"prova ntfy errata: {_msg}"
    _off = {"telegram_enabled": False, "ntfy_enabled": False,
            "telegram_token": "", "telegram_chat_id": "",
            "ntfy_topic": "", "ntfy_server": "https://ntfy.sh"}
    assert _notifier.notify(_title, _body, cfg=_off) == {}, \
        "push inviate con canali disabilitati"
    _on = dict(_off, telegram_enabled=True, telegram_token="TOKEN",
               telegram_chat_id="123")
    _slow = _pn.PushNotifier(cooldown_s=60)
    assert _slow.notify(_title, _body, cfg=_on).get("telegram") == "", \
        "prima push Telegram non inviata"
    assert "saltato" in _slow.notify(_title, _body, cfg=_on).get("all", ""), \
        "throttle push non applicato"
finally:
    _pn.requests.post, _pn.requests.get = _orig_post, _orig_get
    if _prev_push_chat is None:
        _qs.remove("push/telegram_chat_id")
    else:
        _qs.setValue("push/telegram_chat_id", _prev_push_chat)
assert w.telegram_cb is not None and w.ntfy_cb is not None, \
    "opzioni push telefono mancanti"
assert w.push_test_btn is not None, "pulsante prova push mancante"

# QSY rapidi: preset e azioni di menu
assert main.QSY_PRESETS["FT8"]["20m"] == 14074.0, "QSY FT8 20m errato"
assert main.QSY_PRESETS["CW"]["40m"] == 7020.0, "QSY CW 40m errato"
_qsy = main.make_qsy_spot("15m", "FT4")
assert _qsy.freq_khz == 21080.0 and _qsy.mode == "FT4", "spot QSY errato"
assert ("20m", "FT8") in w.qsy_actions, "azione QSY di menu mancante"

# Provider xOTA (SOTA/POTA via Spothole v3): parser su payload campioni
from providers.spothole import XotaProvider as _Xota
_xp = _Xota("POTA")
_xs = _xp._to_spot({
    "dx_call": "W2BY", "de_call": "W2AEW", "freq": 14045000.0,
    "mode": "CW", "comment": "539 in NJ",
    "time_iso": "2026-12-13T16:48:27+00:00", "time": 1797180507.0,
    "dx_latitude": 36.0441, "dx_longitude": -85.5947,
    "dx_country": "United States of America", "de_continent": "NA",
    "activity_refs": [{"id": "US-2934", "name": "Burgess Falls State Park"}],
})
assert _xs is not None and _xs.source == "pota", "fonte POTA errata"
_xs.timestamp = _dt.now(_tz.utc)  # campione fresco (niente filtro "solo nuovi")
assert _xs.freq_khz == 14045.0 and _xs.lat == 36.0441, "spot POTA errato"
assert "US-2934" in _xs.comment, "riferimento parco assente nel commento"
assert _xs.timestamp.year == 2026, "timestamp xOTA errato"

# Filtro continente: non deve nascondere gli spot SOTA/POTA
_prev_src2 = w.data_source
_prev_bands2 = {n: cb.isChecked() for n, cb in w.band_checkboxes.items()}
for _cb in w.band_checkboxes.values():
    _cb.blockSignals(True)
    _cb.setChecked(True)
    _cb.blockSignals(False)
w.data_source = "pota"
w.current_continent = "EU"
_prev_mode_x = w.current_mode
w.current_mode = None  # il profilo può avere un filtro modo salvato
w.all_spots = [_xs]
assert _xs in w._current_filtered_view(), \
    "spot POTA nascosto dal filtro continente"
w.all_spots = _prev_all
w.data_source = _prev_src
w.current_continent = _prev_continent or None
w.current_mode = _prev_mode_x
for _n, _v in _prev_bands2.items():
    w.band_checkboxes[_n].blockSignals(True)
    w.band_checkboxes[_n].setChecked(_v)
    w.band_checkboxes[_n].blockSignals(False)
w._apply_filter()

# Avviso AOS: una sola notifica entro i 10 minuti dal passaggio
from satellite_passes import SatellitePass as _SatPass
_prev_aos = _qs.value("satellites/aos_alerts")
_qs.setValue("satellites/aos_alerts", True)
_fake_pass = _SatPass(
    satellite="ISS (ZARYA)", aos=_dt.now(_tz.utc) + _td(minutes=5),
    los=_dt.now(_tz.utc) + _td(minutes=15),
    max_time=_dt.now(_tz.utc) + _td(minutes=10), max_elevation=42.0,
    aos_azimuth=270.0, los_azimuth=80.0, max_azimuth=10.0)
w._next_passes_soon = lambda: [_fake_pass]
_plays = []
_prev_play = w.alert_sounds.play
w.alert_sounds.play = lambda kind="alert": _plays.append(kind)
_prev_push_async = w.push_notifier.notify_async
w.push_notifier.notify_async = lambda *a, **k: _plays.append("push")
try:
    w._check_satellite_aos()
    assert len(_plays) == 2, "avviso AOS (suono+push) non emesso"
    w._check_satellite_aos()
    assert len(_plays) == 2, "avviso AOS ripetuto"
finally:
    w.alert_sounds.play = _prev_play
    w.push_notifier.notify_async = _prev_push_async
    del w._next_passes_soon
    if _prev_aos is None:
        _qs.remove("satellites/aos_alerts")
    else:
        _qs.setValue("satellites/aos_alerts", _prev_aos)
assert w.aos_action is not None, "azione AOS mancante nel menu Satelliti"

# Reply WSJT-X: parsing decodifica con campi grezzi e datagramma Reply
import struct as _struct
from wsjtx_listener import (WSJTXListener as _WL,
                            _QtDataStreamReader as _Reader,
                            build_reply_datagram as _build_reply)


def _qs(text):
    raw = text.encode("utf-8")
    return _struct.pack(">I", len(raw)) + raw


_decode = bytearray()
_decode += _struct.pack(">III", 0xADBCCBDA, 3, 2)
_decode += _qs("WSJT-X")
_decode += _struct.pack(">B", 1)                      # new
_decode += _struct.pack(">I", 3723000)                # time ms
_decode += _struct.pack(">i", -12)                    # snr
_decode += _struct.pack(">d", 0.3)                    # dt
_decode += _struct.pack(">I", 625)                    # df
_decode += _qs("~")                                   # mode FT8 via tx_mode
_decode += _qs("CQ PD7BB JO32")
_decode += _struct.pack(">B", 1)                      # low confidence
_decode += _struct.pack(">B", 0)                      # off air

_listener = _WL(port=0, my_call="IZ0FIU")
_listener.dial_hz = 14_074_000
_listener.tx_mode = "FT8"
_listener.de_call = "IZ0FIU"
_got = []
_listener.decode_received.connect(_got.append)
_listener._parse(bytes(_decode))
assert len(_got) == 1, "decodifica di prova non analizzata"
_rspot = _got[0]
assert _rspot.can_reply, "campi grezzi Reply incompleti"
assert _rspot.wsjtx_message == "CQ PD7BB JO32", "messaggio grezzo errato"
assert _rspot.wsjtx_df == 625 and _rspot.wsjtx_snr == -12, "df/snr errati"
assert _rspot.wsjtx_low_confidence is True, "low-confidence non catturato"
assert _rspot.mode == "FT8", "modo risolto errato"

_reply_bytes = _build_reply(_rspot)
_rr = _Reader(_reply_bytes)
assert _rr.u32() == 0xADBCCBDA and _rr.u32() == 3 and _rr.u32() == 4, \
    "intestazione Reply errata"
assert _rr.string() == "WSJT-X", "id Reply errato"
assert _rr.u32() == 3723000, "time Reply errato"
assert _rr.i32() == -12, "snr Reply errato"
assert abs(_rr.f64() - 0.3) < 1e-9, "dt Reply errato"
assert _rr.u32() == 625, "df Reply errato"
assert _rr.string() == "~", "modo Reply errato (deve essere quello grezzo)"
assert _rr.string() == "CQ PD7BB JO32", "messaggio Reply errato"
assert _rr.bool_() is True, "low-confidence Reply errato"
assert _rr.remaining() == 1 and _rr._take(1)[0] == 0, "modifiers Reply errati"


class _FakeUdp:
    def __init__(self):
        self.sent = []

    def writeDatagram(self, data, addr, port):
        self.sent.append((bytes(data), port))
        return len(data)


_fake_udp = _FakeUdp()
_listener._reply_socket = _fake_udp
_listener._peer_port = 54321
assert _listener.send_reply(_rspot) is True, "invio Reply fallito"
assert _fake_udp.sent and _fake_udp.sent[0][1] == 54321, \
    "Reply non diretto alla porta effimera di WSJT-X"
_cluster_spot = _RealSpot(spotter="S", dx_call="OLD1X", freq_khz=10130.0,
                          mode="CW", comment="",
                          timestamp=_dt.now(_tz.utc), source="cluster")
assert _listener.send_reply(_cluster_spot) is False, \
    "Reply accettato per spot non WSJT-X"
_listener.stop()

assert w.btn_reply is not None, "pulsante Reply mancante"
assert w.rig_reply_cb is not None, "opzione Reply nelle impostazioni mancante"
_prev_listener = w.wsjtx_listener
w.wsjtx_listener = _listener
try:
    assert w._reply_wsjtx(_cluster_spot) is False, \
        "Reply da dettaglio accettato per spot cluster"
    assert w._reply_wsjtx(_rspot) is True, "Reply da dettaglio fallito"
finally:
    w.wsjtx_listener = _prev_listener

# Ponte UDP sempre attivo: il listener inoltra i datagrammi (anche a fine
# QSO) ai destinatari configurati, e in modalità Cluster li ascolta senza
# mostrarli. Isolato su porte effimere, nessun traffico reale.
from PySide6.QtNetwork import QUdpSocket as _QUdp, QHostAddress as _QHAddr
_recv = _QUdp()
_recv.bind(_QHAddr("127.0.0.1"), 0)
_recv_port = _recv.localPort()
_relay_listener = _WL(port=0, relay_targets=[("127.0.0.1", _recv_port)])
_logged = (_struct.pack(">III", 0xADBCCBDA, 3, 12) + _qs("WSJT-X")
           + _qs("<call:7>IZ0FIU<eor>"))
_sender = _QUdp()
_sender.writeDatagram(_logged, _QHAddr("127.0.0.1"),
                      _relay_listener.socket.localPort())
_deadline = _time.time() + 4
while _time.time() < _deadline and not _recv.hasPendingDatagrams():
    app.processEvents()
    _time.sleep(0.02)
assert _recv.hasPendingDatagrams(), "datagramma non inoltrato dal ponte"
_got_bytes = bytes(_recv.receiveDatagram().data())
assert _got_bytes == _logged, "datagramma inoltrato diverso dall'originale"
_relay_listener.stop()
_recv.close()
_sender.close()

_prev_ds = w.data_source
_prev_label = w.source_status_label.text()
_starts = []
_orig_start = w._start_wsjtx_listener
_orig_refresh = w.refresh
w._start_wsjtx_listener = lambda: _starts.append(1)
w.refresh = lambda: None
try:
    w._activate_source("cluster")
    assert len(_starts) == 1, "listener non avviato in modalità Cluster"
    w._activate_source("pota")
    assert len(_starts) == 2, "listener non avviato in modalità POTA"
finally:
    w._start_wsjtx_listener = _orig_start
    w.refresh = _orig_refresh
w.data_source = "cluster"
_before_spots = list(w.all_spots)
w._on_wsjtx_decode(_rspot)
assert list(w.all_spots) == _before_spots, \
    "decodifica mostrata fuori dalla vista WSJT-X"
w.source_status_label.setText(_prev_label)
w._on_wsjtx_status({"dial_hz": 14_074_000, "dx_call": "TEST1X"})
assert w.source_status_label.text() == _prev_label, \
    "etichetta sorgente sovrascritta fuori dalla vista WSJT-X"
w.data_source = _prev_ds
w._apply_filter()

# Ponte autonomo udp_bridge.py come processo separato: inoltra i datagrammi
# WSJT-X a WavelogGate e alla vista, e i Reply alla porta effimera WSJT-X.
import socket as _sock
import subprocess as _subprocess


def _free_port():
    _s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
    _s.bind(("127.0.0.1", 0))
    _p = _s.getsockname()[1]
    _s.close()
    return _p


_p_listen, _p_wlg, _p_disp, _p_ctrl = (_free_port(), _free_port(),
                                      _free_port(), _free_port())
_rx_wlg = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
_rx_wlg.bind(("127.0.0.1", _p_wlg))
_rx_wlg.settimeout(3)
_rx_disp = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
_rx_disp.bind(("127.0.0.1", _p_disp))
_rx_disp.settimeout(3)
_tx = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
_tx.bind(("127.0.0.1", 0))
_tx.settimeout(3)
_bridge = _subprocess.Popen(
    [sys.executable, "udp_bridge.py", "--listen", str(_p_listen),
     "--waveloggate", f"127.0.0.1:{_p_wlg}", "--display",
     f"127.0.0.1:{_p_disp}", "--control", str(_p_ctrl)],
    stdout=_subprocess.PIPE, stderr=_subprocess.STDOUT, text=True)
try:
    _time.sleep(0.7)
    assert _bridge.poll() is None, "udp_bridge non avviato"
    _tx.sendto(_logged, ("127.0.0.1", _p_listen))
    assert _rx_wlg.recvfrom(65536)[0] == _logged, \
        "ponte: WavelogGate non ha ricevuto il datagramma"
    assert _rx_disp.recvfrom(65536)[0] == _logged, \
        "ponte: copia vista non ricevuta"
    _tx.sendto(_reply_bytes, ("127.0.0.1", _p_ctrl))
    assert _tx.recvfrom(65536)[0] == _reply_bytes, \
        "ponte: Reply non rimandato al mittente WSJT-X"
finally:
    _bridge.terminate()
    try:
        _bridge.wait(timeout=5)
    except Exception:
        _bridge.kill()
    _rx_wlg.close(); _rx_disp.close(); _tx.close()

# Socket vista nel listener: copia dal ponte accettata senza aggiornare
# il peer WSJT-X; il Reply va allora alla porta di controllo del ponte.
_disp_port = _free_port()
_listener2 = _WL(port=0, my_call="IZ0FIU", display_port=_disp_port,
                 bridge_port=2241)
_listener2.dial_hz = 14_074_000
_listener2.tx_mode = "FT8"
_listener2.de_call = "IZ0FIU"
_got2 = []
_listener2.decode_received.connect(_got2.append)
_sender2 = _QUdp()
_sender2.writeDatagram(bytes(_decode), _QHAddr("127.0.0.1"), _disp_port)
_deadline = _time.time() + 4
while _time.time() < _deadline and not _got2:
    app.processEvents()
    _time.sleep(0.02)
assert _got2 and _got2[0].can_reply, "copia vista dal ponte non analizzata"
assert _listener2._via_bridge is True, "via_bridge non impostato"
assert _listener2._peer_port == 0, "peer aggiornato dalla copia vista"
_fake_udp2 = _FakeUdp()
_listener2._reply_socket = _fake_udp2
assert _listener2.send_reply(_got2[0]) is True, "Reply via ponte fallito"
assert _fake_udp2.sent and _fake_udp2.sent[0][1] == 2241, \
    "Reply non diretto alla porta di controllo del ponte"
_listener2.stop()
_sender2.close()

# Installazione guidata del ponte autonomo (Linux, HOME temporanea)
import os
import shutil
import tempfile as _tempfile
from pathlib import Path
import bridge_install as _bi

_tmp_home = _tempfile.mkdtemp(prefix="dxcm_home_")
_prev_home_env = os.environ.get("HOME")
_prev_xdg = os.environ.pop("XDG_DATA_HOME", None)
os.environ["HOME"] = _tmp_home
_systemctl_calls = []
_orig_sub_run = _bi.subprocess.run


class _FakeCompleted:
    returncode = 0
    stdout = ""
    stderr = ""


def _fake_run(cmd, **kw):
    _systemctl_calls.append(cmd)
    return _FakeCompleted()


_bi.subprocess.run = _fake_run
try:
    _ok_i, _msg_i = _bi.install_linux()
    assert _ok_i, f"installazione ponte (Linux) fallita: {_msg_i}"
    _copied = Path(_tmp_home) / ".local/share/DXClusterMap/udp_bridge.py"
    assert _copied.is_file(), "udp_bridge.py non copiato in posizione stabile"
    _unit = Path(_tmp_home) / ".config/systemd/user/dxcm-bridge.service"
    _auto = Path(_tmp_home) / ".config/autostart/dxcm-bridge.desktop"
    if shutil.which("systemctl"):
        assert _unit.is_file(), "unit systemd del ponte non creata"
        assert str(_copied) in _unit.read_text(encoding="utf-8"), \
            "ExecStart del ponte errato"
        assert _systemctl_calls and _systemctl_calls[0][1:] == \
            ["--user", "daemon-reload"], "daemon-reload non chiamato"
    else:
        assert _auto.is_file(), "autostart del ponte non creato"
finally:
    _bi.subprocess.run = _orig_sub_run
    if _prev_home_env is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = _prev_home_env
    if _prev_xdg is not None:
        os.environ["XDG_DATA_HOME"] = _prev_xdg
assert w.bridge_install_btn is not None, "pulsante ponte autonomo mancante"

print(f"   versione {__version__} — interfaccia OK")
EOF

echo
echo "✓ Tutti i controlli superati: puoi committare."
