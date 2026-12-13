"""Notifiche push sul telefono per gli alert (Telegram e ntfy).

Il PC resta il "cervello": quando scatta un alert invia una richiesta HTTPS
a Telegram (Bot API) o a ntfy; il servizio recapita la notifica sul telefono
tramite i canali push di Google/Apple. Nessun server da mantenere: basta che
PC e telefono abbiano Internet.

Impostazioni (QSettings, gruppo ``push/``):
- ``telegram_enabled``, ``telegram_token``, ``telegram_chat_id``
- ``ntfy_enabled``, ``ntfy_topic``, ``ntfy_server`` (default https://ntfy.sh)

I token restano solo nel file di configurazione locale dell'utente e non
vengono mai scritti nei log.
"""
from __future__ import annotations

import html
import logging
import threading
import time

import requests

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
DEFAULT_COOLDOWN_S = 10.0


def spot_line(spot) -> str:
    """Riga sintetica dello spot: 'CALL · 20m · 14074.0 kHz · FT8'."""
    parts = [getattr(spot, "dx_call", "") or "?"]
    band = getattr(spot, "band", "") or ""
    if band:
        parts.append(band)
    freq = getattr(spot, "freq_khz", None)
    if freq:
        parts.append(f"{freq:.1f} kHz")
    mode = getattr(spot, "mode", "") or ""
    if mode:
        parts.append(mode)
    return " · ".join(parts)


def alert_text(spot, others: int = 0) -> tuple:
    """(titolo, corpo) per un normale alert DX."""
    title = f"🚨 DX Alert: {getattr(spot, 'dx_call', '?')}"
    lines = [spot_line(spot)]
    country = getattr(spot, "country", None)
    if country:
        lines.append(country)
    comment = (getattr(spot, "comment", "") or "").strip()
    if comment:
        lines.append(comment[:120])
    if others:
        lines.append(f"+{others} altri spot in alert")
    return title, "\n".join(lines)


def calling_text(spot) -> tuple:
    """(titolo, corpo) per 'ti sta chiamando' da WSJT-X."""
    title = f"📞 Ti sta chiamando: {getattr(spot, 'dx_call', '?')}"
    return title, spot_line(spot)


def telegram_html(title: str, body: str) -> str:
    """Testo Telegram in HTML con escaping dei contenuti variabili."""
    head, _, rest = body.partition("\n")
    text = f"<b>{html.escape(title)}</b>"
    if head:
        text += f"\n{html.escape(head)}"
    if rest:
        text += f"\n{html.escape(rest)}"
    return text


class PushNotifier:
    """Invia le push con throttle globale (niente raffiche sul telefono)."""

    def __init__(self, cooldown_s: float = DEFAULT_COOLDOWN_S):
        self.cooldown_s = float(cooldown_s)
        self._last_send = 0.0
        self._lock = threading.Lock()

    # ---------- impostazioni ----------
    @staticmethod
    def current_settings() -> dict:
        from PySide6.QtCore import QSettings

        s = QSettings()
        return {
            "telegram_enabled": s.value("push/telegram_enabled", False,
                                        type=bool),
            "telegram_token": s.value("push/telegram_token", "", type=str),
            "telegram_chat_id": s.value("push/telegram_chat_id", "", type=str),
            "ntfy_enabled": s.value("push/ntfy_enabled", False, type=bool),
            "ntfy_topic": s.value("push/ntfy_topic", "", type=str),
            "ntfy_server": s.value("push/ntfy_server", "https://ntfy.sh",
                                   type=str) or "https://ntfy.sh",
        }

    # ---------- throttle ----------
    def _due(self) -> bool:
        with self._lock:
            now = time.monotonic()
            if now - self._last_send < self.cooldown_s:
                return False
            self._last_send = now
            return True

    def reset_throttle(self):
        with self._lock:
            self._last_send = 0.0

    # ---------- invii ----------
    def notify(self, title: str, body: str, priority: int = 4,
               cfg: dict = None) -> dict:
        """Invia alert/calling ai canali abilitati; throttle applicato.

        Restituisce un dict canale -> messaggio esito ('' se ok, altrimenti
        la spiegazione dell'errore o 'saltato')."""
        if cfg is None:
            cfg = self.current_settings()
        results = {}
        if not self._due():
            return {"all": "saltato (troppo presto)"}
        if cfg["telegram_enabled"]:
            results["telegram"] = self._send_telegram(
                cfg["telegram_token"], cfg["telegram_chat_id"], title, body)
        if cfg["ntfy_enabled"]:
            results["ntfy"] = self._send_ntfy(
                cfg["ntfy_server"], cfg["ntfy_topic"], title, body, priority)
        return results

    def notify_async(self, title: str, body: str, priority: int = 4):
        """Come notify(), ma in un thread: la GUI non resta mai bloccata.

        Le impostazioni sono lette nel thread chiamante (GUI)."""
        cfg = self.current_settings()
        if not (cfg["telegram_enabled"] or cfg["ntfy_enabled"]):
            return
        threading.Thread(target=self._notify_worker,
                         args=(title, body, priority, cfg),
                         daemon=True).start()

    def _notify_worker(self, title, body, priority, cfg):
        try:
            results = self.notify(title, body, priority, cfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("Push non riuscita: %s", exc)
            return
        for channel, err in results.items():
            if err and err != "saltato (troppo presto)":
                log.warning("Push %s: %s", channel, err)

    # ---------- Telegram ----------
    @staticmethod
    def _send_telegram(token: str, chat_id: str, title: str, body: str):
        token = (token or "").strip()
        chat_id = (chat_id or "").strip()
        if not token:
            return "token Telegram mancante"
        if not chat_id:
            resolved, err = PushNotifier._resolve_chat_id(token)
            if err:
                return err
            chat_id = resolved
        try:
            resp = requests.post(
                f"{TELEGRAM_API}/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": telegram_html(title, body),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }, timeout=8)
        except Exception as exc:  # noqa: BLE001
            return f"Telegram non raggiungibile ({exc.__class__.__name__})"
        if resp.status_code != 200:
            return f"Telegram ha risposto HTTP {resp.status_code}"
        return ""

    @staticmethod
    def _resolve_chat_id(token: str):
        """Ricava il chat_id dagli ultimi messaggi @BotFather avviati.

        L'utente deve prima aprire la chat col bot e premere Avvia.
        Restituisce (chat_id, '') oppure ('', spiegazione)."""
        try:
            resp = requests.get(f"{TELEGRAM_API}/bot{token}/getUpdates",
                                timeout=8)
        except Exception as exc:  # noqa: BLE001
            return "", f"Telegram non raggiungibile ({exc.__class__.__name__})"
        if resp.status_code != 200:
            return "", f"token non valido (HTTP {resp.status_code})"
        try:
            updates = resp.json().get("result") or []
        except Exception:  # noqa: BLE001
            return "", "risposta Telegram non valida"
        for upd in reversed(updates):
            chat = (upd.get("message") or {}).get("chat") or {}
            if chat.get("id") is not None:
                from PySide6.QtCore import QSettings

                QSettings().setValue("push/telegram_chat_id", str(chat["id"]))
                return str(chat["id"]), ""
        return ("", "nessuna chat trovata: apri la chat col bot in Telegram "
                    "e premi Avvia, poi riprova")

    # ---------- ntfy ----------
    @staticmethod
    def _send_ntfy(server: str, topic: str, title: str, body: str,
                   priority: int = 4):
        server = (server or "https://ntfy.sh").strip().rstrip("/")
        topic = (topic or "").strip().strip("/")
        if not topic:
            return "topic ntfy mancante"
        try:
            resp = requests.post(
                server + "/",
                json={
                    "topic": topic,
                    "title": title,
                    "message": body,
                    "priority": max(1, min(5, int(priority))),
                }, timeout=8)
        except Exception as exc:  # noqa: BLE001
            return f"ntfy non raggiungibile ({exc.__class__.__name__})"
        if resp.status_code != 200:
            return f"ntfy ha risposto HTTP {resp.status_code}"
        return ""

    # ---------- prova manuale (bottoni nelle impostazioni) ----------
    def test(self, channel: str, cfg: dict) -> tuple:
        """Invia un messaggio di prova al canale indicato.

        ``cfg`` contiene i valori *correnti dei campi* (non ancora salvati),
        così la Prova funziona anche prima di premere OK.
        Restituisce (ok, messaggio per l'utente)."""
        title = "📻 DX Cluster Map"
        body = "Prova push riuscita: gli alert DX arriveranno qui."
        if channel == "telegram":
            err = self._send_telegram(cfg.get("telegram_token", ""),
                                      cfg.get("telegram_chat_id", ""),
                                      title, body)
            return (not err,
                    "✓ Telegram: messaggio di prova inviato"
                    if not err else f"✗ Telegram: {err}")
        if channel == "ntfy":
            err = self._send_ntfy(cfg.get("ntfy_server", ""),
                                  cfg.get("ntfy_topic", ""), title, body, 3)
            return (not err,
                    "✓ ntfy: messaggio di prova inviato"
                    if not err else f"✗ ntfy: {err}")
        return False, "canale push sconosciuto"
