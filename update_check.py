"""Controllo delle nuove release su GitHub.

All'avvio, in un thread separato, interroga l'API delle release e avvisa
solo se esiste una versione più recente. Non scarica nulla: offre il link
alla pagina di download.
"""
from __future__ import annotations

import logging
import re
import threading

import requests
from PySide6.QtCore import QObject, Signal

log = logging.getLogger(__name__)

API_URL = "https://api.github.com/repos/IZ0FIU/dxcluster-map/releases/latest"
RELEASES_URL = "https://github.com/IZ0FIU/dxcluster-map/releases/latest"


def parse_version(text: str) -> tuple:
    """'v2.3.1' / '2.3.1-beta' -> (2, 3, 1)."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    if not match:
        return (0, 0, 0)
    return tuple(int(part) for part in match.groups())


def is_newer(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


class UpdateChecker(QObject):
    """Cerca l'ultima release senza bloccare l'interfaccia."""

    update_available = Signal(object)

    def __init__(self, current_version: str, parent=None):
        super().__init__(parent)
        self.current_version = current_version
        self._started = False

    def start(self):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self):
        try:
            response = requests.get(
                API_URL, timeout=6,
                headers={
                    "User-Agent": f"DXClusterMap/{self.current_version}",
                    "Accept": "application/vnd.github+json",
                })
            if response.status_code != 200:
                log.debug("Controllo aggiornamenti: HTTP %s",
                          response.status_code)
                return
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            log.debug("Controllo aggiornamenti fallito: %s", exc)
            return

        tag = data.get("tag_name") or ""
        if not is_newer(tag, self.current_version):
            return
        self.update_available.emit({
            "version": tag.lstrip("vV"),
            "url": data.get("html_url") or RELEASES_URL,
            "name": data.get("name") or tag,
        })
