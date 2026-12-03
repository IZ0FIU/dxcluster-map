import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QPushButton, QToolButton, QVBoxLayout)

# Gruppi di bande e ordine delle colonne nel feed HamQSL.
BAND_ORDER = ("80m-40m", "30m-20m", "17m-15m", "12m-10m")

CONDITION_COLORS = {
    "Good": "#2e9e8b",
    "Fair": "#e8a33d",
    "Poor": "#d9534f",
}

# (etichetta, campo di SolarData) — 4 per riga, come nella scheda HamQSL.
METRICS = (
    ("SFI", "sfi"),
    ("SSN", "sunspots"),
    ("Kp", "k_index"),
    ("A", "a_index"),
    ("SW", "solarwind"),
    ("SS", "signal_noise"),
    ("X", "xray"),
    ("Aurora", "aurora"),
)


def format_updated_full(raw: str) -> str:
    """' 03 Dec 2026 1959 GMT' -> '03 Dec 19:59 GMT'."""
    raw = (raw or "").strip()
    match = re.search(
        r"(\d{1,2})\s+([A-Za-z]{3})\s+\d{4}\s+(\d{2})(\d{2})\s+GMT", raw)
    if match:
        day, month, hour, minute = match.groups()
        return f"{int(day):02d} {month} {hour}:{minute} GMT"
    return raw


def _style_pill(label: QLabel, text: str) -> None:
    value = (text or "").strip()
    color = CONDITION_COLORS.get(value.title())
    if color:
        label.setStyleSheet(
            f"background:{color}; color:white; border-radius:8px;"
            " padding:3px 10px; font-size:10px; font-weight:bold;")
    else:
        label.setStyleSheet(
            "background:transparent; color:#8d9099;"
            " padding:3px 10px; font-size:10px;")


class SolarDetailsDialog(QDialog):
    """Scheda completa con le condizioni per banda e tutti gli indici."""

    SITE_URL = "https://www.hamqsl.com/solar.html"

    def __init__(self, data=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dati solari e propagazione")
        self.setModal(False)
        self.resize(560, 380)
        self._band_labels = {}
        self._value_labels = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 12)
        root.setSpacing(8)

        # --- Intestazione ---
        head = QHBoxLayout()
        head.setSpacing(6)
        gear = QLabel("⚙")
        gear.setStyleSheet("color:#8d9099; font-size:15px;")
        title = QLabel("Dati solari e propagazione")
        title.setStyleSheet("font-size:15px; font-weight:bold;")
        info = QToolButton()
        info.setText("ⓘ")
        info.setCursor(Qt.WhatsThisCursor)
        info.setStyleSheet("QToolButton { border:none; color:#8d9099;"
                           " font-size:14px; padding:0 4px; }")
        info.setToolTip(f"Dati forniti da HamQSL.\n{self.SITE_URL}")
        head.addWidget(gear)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(info)
        root.addLayout(head)

        self.updated_label = QLabel("Ultimo aggiornamento non disponibile")
        self.updated_label.setStyleSheet("color:#8d9099; font-size:11px;")
        root.addWidget(self.updated_label)

        # --- Riquadro con tabella bande + indici ---
        card = QFrame()
        card.setObjectName("solarCard")
        card.setStyleSheet(
            "#solarCard { background:rgba(127,127,127,0.10);"
            " border-radius:10px; }")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(12)

        bands = QGridLayout()
        bands.setHorizontalSpacing(10)
        bands.setVerticalSpacing(8)
        for col, band in enumerate(BAND_ORDER, start=1):
            header = QLabel(band)
            header.setAlignment(Qt.AlignCenter)
            header.setStyleSheet("font-size:11px; font-weight:bold;")
            bands.addWidget(header, 0, col)
            bands.setColumnStretch(col, 1)
        for row, phase in enumerate(("Day", "Night"), start=1):
            row_label = QLabel("Giorno" if phase == "Day" else "Notte")
            row_label.setStyleSheet("color:#8d9099; font-size:11px;")
            bands.addWidget(row_label, row, 0)
            for col, band in enumerate(BAND_ORDER, start=1):
                pill = QLabel("–")
                pill.setAlignment(Qt.AlignCenter)
                pill.setMinimumWidth(64)
                bands.addWidget(pill, row, col)
                self._band_labels[(band, phase)] = pill
        card_layout.addLayout(bands)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color:rgba(127,127,127,0.35);")
        card_layout.addWidget(line)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        for index, (key, attr) in enumerate(METRICS):
            row = (index // 4) * 3
            col = index % 4
            key_label = QLabel(key)
            key_label.setAlignment(Qt.AlignCenter)
            key_label.setStyleSheet("color:#8d9099; font-size:11px;")
            value_label = QLabel("–")
            value_label.setAlignment(Qt.AlignCenter)
            value_label.setStyleSheet("font-size:15px; font-weight:bold;")
            grid.addWidget(key_label, row, col)
            grid.addWidget(value_label, row + 1, col)
            self._value_labels[attr] = value_label
        grid.setRowMinimumHeight(2, 8)
        card_layout.addLayout(grid)
        root.addWidget(card)

        # --- Piè di pagina ---
        footer = QHBoxLayout()
        link = QLabel(f'<a href="{self.SITE_URL}" style="color:#8d9099;">'
                      "hamqsl.com</a>")
        link.setOpenExternalLinks(True)
        link.setStyleSheet("font-size:10px;")
        close = QPushButton("Chiudi")
        close.clicked.connect(self.close)
        footer.addWidget(link)
        footer.addStretch(1)
        footer.addWidget(close)
        root.addLayout(footer)

        self.set_data(data)

    # ---------- Aggiornamento ----------
    def set_data(self, data):
        if data is None or not getattr(data, "ok", False):
            self.updated_label.setText("Dati di propagazione non disponibili")
            for label in self._band_labels.values():
                label.setText("–")
                _style_pill(label, "")
            for attr, label in self._value_labels.items():
                label.setText("–")
            return

        self.updated_label.setText(
            "Ultimo aggiornamento alle " + format_updated_full(data.updated))

        conditions = {
            key.strip().lower(): value
            for key, value in (data.band_conditions or {}).items()
        }
        for (band, phase), label in self._band_labels.items():
            text = conditions.get(f"{band} {phase}".lower(), "")
            label.setText(text or "–")
            _style_pill(label, text)

        for attr, label in self._value_labels.items():
            value = getattr(data, attr, None)
            label.setText("–" if value is None or value == "" else str(value))
