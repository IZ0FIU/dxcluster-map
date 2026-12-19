"""Installazione del ponte UDP autonomo dal pulsante nelle impostazioni.

Linux: copia ``udp_bridge.py`` in una posizione stabile dell'utente
(``~/.local/share/DXClusterMap/``) e lo avvia come servizio systemd utente
(o voce di autostart dove systemd non c'è): il log QSO funziona anche a
DX Cluster Map chiusa.

Windows: usa l'eseguibile ``dxcm-bridge.exe`` distribuito accanto al
programma e lo registra nella chiave Run dell'utente (avvio al login).

In entrambi i casi l'operazione è idempotente si può ripetere.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)


def _bridge_source() -> Path | None:
    """Percorso di udp_bridge.py incluso nel pacchetto o nei sorgenti."""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "udp_bridge.py")
    candidates.append(Path(__file__).resolve().parent / "udp_bridge.py")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent
                          / "udp_bridge.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _stable_dir() -> Path:
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "DXClusterMap"


def install_linux(home: Path = None) -> tuple:
    """Installa il ponte su Linux; ritorna (ok, messaggio)."""
    src = _bridge_source()
    if src is None:
        return False, "udp_bridge.py non trovato nel pacchetto"
    home = home or Path.home()
    dest_dir = _stable_dir() if home == Path.home() else \
        home / ".local" / "share" / "DXClusterMap"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "udp_bridge.py"
    shutil.copyfile(src, dest)

    python = shutil.which("python3") or "/usr/bin/python3"
    if shutil.which("systemctl"):
        unit_dir = home / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / "dxcm-bridge.service"
        unit.write_text(
            "[Unit]\n"
            "Description=DX Cluster Map UDP bridge (WSJT-X -> WavelogGate)\n"
            "After=network.target\n\n"
            "[Service]\n"
            f"ExecStart={python} -u {dest}\n"
            "Restart=on-failure\n"
            "RestartSec=2\n\n"
            "[Install]\n"
            "WantedBy=default.target\n",
            encoding="utf-8")
        for cmd in (["systemctl", "--user", "daemon-reload"],
                    ["systemctl", "--user", "enable", "--now",
                     "dxcm-bridge.service"],
                    ["systemctl", "--user", "restart",
                     "dxcm-bridge.service"]):
            try:
                res = subprocess.run(cmd, capture_output=True, text=True,
                                     timeout=30)
            except Exception as exc:  # noqa: BLE001
                return False, f"systemctl non riuscito ({exc})"
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()[-300:]
                return False, f"systemctl ha risposto errore: {detail}"
        return True, ("✓ Ponte autonomo installato e attivo "
                      "(servizio systemd dxcm-bridge)")
    # Senza systemd: voce di autostart della sessione grafica
    auto_dir = home / ".config" / "autostart"
    auto_dir.mkdir(parents=True, exist_ok=True)
    (auto_dir / "dxcm-bridge.desktop").write_text(
        "[Desktop Entry]\nType=Application\n"
        "Name=DX Cluster Map UDP Bridge\n"
        f"Exec={python} -u {dest}\n"
        "Terminal=false\nHidden=false\n", encoding="utf-8")
    subprocess.Popen([python, "-u", str(dest)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return True, ("✓ Ponte autonomo installato (autostart della sessione) "
                  "e avviato")


def install_windows() -> tuple:
    """Registra dxcm-bridge.exe all'avvio su Windows; ritorna (ok, msg)."""
    import winreg

    exe_dir = Path(sys.executable).resolve().parent
    exe = exe_dir / "dxcm-bridge.exe"
    if not exe.is_file():
        return False, ("dxcm-bridge.exe non trovato accanto al programma: "
                       "usa l'installer/zip ufficiale della release")
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                         r"Software\Microsoft\Windows\CurrentVersion\Run",
                         0, winreg.KEY_SET_VALUE)
    try:
        winreg.SetValueEx(key, "DXClusterMapBridge", 0, winreg.REG_SZ,
                          f'"{exe}"')
    finally:
        winreg.CloseKey(key)
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | \
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(exe)], creationflags=creationflags,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, ("✓ Ponte autonomo installato (avvio automatico a ogni "
                  "accesso) e avviato")


def install_bridge() -> tuple:
    """Punto di ingresso unico dal pulsante in Impostazioni."""
    if sys.platform.startswith("win"):
        return install_windows()
    if sys.platform.startswith("linux"):
        return install_linux()
    return False, "Ponte autonomo disponibile per Linux e Windows"
