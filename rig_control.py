"""Controllo radio via Hamlib ``rigctld`` (protocollo TCP testuale).

Non usa i binding Hamlib: parla direttamente il protocollo di ``rigctld``,
così l'app resta leggera e può condividere la radio con WSJT-X, WavelogGate
o altri programmi già collegati allo stesso demone.

Ogni operazione apre una connessione breve e la chiude: non si resta
connessi e non si "prenota" la radio.
"""
from __future__ import annotations

import logging
import socket
from typing import Optional

log = logging.getLogger(__name__)


class RigError(Exception):
    """Errore di comunicazione o risposta negativa da rigctld."""


# Modi Hamlib usati per gli spot. I modi digitali vanno in PKTUSB (USB-D):
# è la modalità dati che serve a FT8/FT4; se il rig non la supporta il
# chiamante ripiega su USB.
def hamlib_mode(spot_mode: str, freq_mhz: float) -> Optional[str]:
    mode = (spot_mode or "").strip().upper()
    digital = {"FT8", "FT4", "FT2", "JS8", "JT65", "JT9", "Q65", "MFSK",
               "MSK144", "FSK441", "PI4", "PSK", "PSK31", "PSK63", "OLIVIA",
               "DOMINO", "THOR", "CONTESTIA"}
    if mode in digital or mode.startswith("PSK"):
        return "PKTUSB"
    if mode.startswith("CW"):
        return "CW"
    if mode in {"SSB", "USB", "LSB", "PHONE"}:
        return "LSB" if freq_mhz < 10.0 else "USB"
    if mode.startswith("FM"):
        return "FM"
    if mode.startswith("AM"):
        return "AM"
    if mode.startswith("RTTY"):
        return "RTTY"
    return None


class RigClient:
    """Client minimale per il protocollo di rigctld."""

    def __init__(self, host: str = "127.0.0.1", port: int = 4532,
                 timeout: float = 2.0):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)

    # ---------- trasporto ----------
    def _command(self, command: str) -> str:
        try:
            with socket.create_connection(
                    (self.host, self.port), timeout=self.timeout) as sock:
                sock.settimeout(self.timeout)
                sock.sendall((command + "\n").encode("ascii"))
                data = bytearray()
                while not data.endswith(b"\n"):
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > 8192:
                        break
        except (OSError, ValueError) as exc:
            raise RigError(
                f"radio non raggiungibile su {self.host}:{self.port} "
                f"({exc.__class__.__name__})") from exc
        text = data.decode("utf-8", "replace").strip()
        if not text:
            raise RigError("nessuna risposta da rigctld")
        if text.startswith("RPRT ") and text != "RPRT 0":
            raise RigError(f"rigctld ha rifiutato il comando ({text})")
        return text

    def _command_ok(self, command: str) -> None:
        self._command(command)

    # ---------- letture ----------
    def get_freq(self) -> int:
        try:
            return int(self._command("f").splitlines()[0])
        except (ValueError, IndexError) as exc:
            raise RigError("risposta frequenza non valida") from exc

    def get_ptt(self) -> Optional[bool]:
        """True se la radio sta trasmettendo, None se non è leggibile."""
        try:
            value = self._command("t").splitlines()[0].strip()
        except RigError:
            return None
        return value == "1"

    def get_version(self) -> str:
        return self._command("v").splitlines()[0]

    # ---------- comandi ----------
    def set_freq(self, freq_hz: int) -> None:
        if freq_hz <= 0:
            raise RigError("frequenza non valida")
        self._command_ok(f"F {int(freq_hz)}")

    def set_mode(self, mode: str, passband_hz: int = 0) -> None:
        self._command_ok(f"M {mode} {int(passband_hz)}")

    # ---------- prova ----------
    def test(self) -> str:
        """Restituisce una descrizione dello stato della radio.

        La versione Hamlib è facoltativa: alcuni rigctld rispondono
        ``RPRT -11`` al comando ``v`` pur funzionando normalmente.
        """
        try:
            freq = self.get_freq()
        except RigError:
            raise
        details = [f"{freq / 1_000_000:.5f} MHz"]
        try:
            details.insert(0, self.get_version())
        except RigError:
            pass
        ptt = self.get_ptt()
        if ptt is True:
            details.append("in trasmissione")
        elif ptt is False:
            details.append("in ricezione")
        else:
            details.append("stato PTT non disponibile")
        return " — ".join(details)
