from PySide6.QtCore import QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QTableWidget,
                               QTableWidgetItem)

from adif_log import NEW_BAND, NEW_CALL, NEW_COUNTRY, WORKED
from models import spot_matches_alert

COLUMNS = ["Ora", "DX", "Log", "Banda", "Freq", "Modo", "Spotter", "Commento"]

# Etichette e colori della colonna "Log" (worked-before)
LOG_STYLE = {
    NEW_COUNTRY: ("NUOVO", QColor("#ffb02e")),
    NEW_BAND: ("BANDA", QColor("#5fd38d")),
    NEW_CALL: ("", QColor("#6aa9ff")),
    WORKED: ("B4", QColor("#777a82")),
}
LOG_TIP = {
    NEW_COUNTRY: "Nuova entità DXCC: non risulta mai lavorata",
    NEW_BAND: "Entità già lavorata, ma non su questa banda",
    NEW_CALL: "Nominativo mai lavorato (entità e banda già a log)",
    WORKED: "Già a log su questa banda (B4)",
}


class SpotList(QTableWidget):
    spot_selected = Signal(object)
    spot_activated = Signal(object)

    def __init__(self):
        super().__init__(0, len(COLUMNS))
        self.setHorizontalHeaderLabels(COLUMNS)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.setAlternatingRowColors(True)
        self.setSortingEnabled(False)

        header = self.horizontalHeader()
        # Colonne ridimensionabili trascinando il bordo: larghezze libere per
        # le colonne dati, l'ultima (Commento) assorbe lo spazio restante.
        # Niente stretch sull'ultima sezione in modalità Interactive: durante
        # il trascinamento creava salti e impediva di allargare le colonne.
        header.setMinimumSectionSize(36)
        for col in range(len(COLUMNS) - 1):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(len(COLUMNS) - 1,
                                    QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        default_widths = [60, 100, 64, 60, 80, 60, 80]
        saved_widths = []
        try:
            saved_widths = QSettings().value(
                "ui/spot_column_widths", [], type=list) or []
        except Exception:  # noqa: BLE001
            saved_widths = []
        for col, width in enumerate(default_widths):
            if col < len(saved_widths):
                try:
                    width = max(36, int(saved_widths[col]))
                except (TypeError, ValueError):
                    pass
            self.setColumnWidth(col, width)
        self._save_widths_timer = QTimer(self)
        self._save_widths_timer.setSingleShot(True)
        self._save_widths_timer.setInterval(400)
        self._save_widths_timer.timeout.connect(self._save_column_widths)
        header.sectionResized.connect(self._on_section_resized)

        self._spots = []
        self._row_spots = []
        self._separator_rows = []
        self._alert_entries = []
        self._adif = None
        self.cellClicked.connect(self._on_cell_clicked)
        self.cellDoubleClicked.connect(self._on_cell_double_clicked)

    def set_alerts(self, entries):
        """Imposta le voci di alert (prefissi, '@banda') per l'evidenziazione (20)."""
        self._alert_entries = list(entries)

    def set_adif_log(self, adif):
        """Imposta il log ADIF per le verifiche worked-before."""
        self._adif = adif

    def set_spots(self, spots, separators=None):
        """Riempie la tabella; ``separators`` è una lista di (momento, testo).

        Per ogni momento inserisce una riga rossa a tutta larghezza tra gli
        spot più recenti e quelli precedenti (es. al cambio di sorgente:
        sopra le decodifiche WSJT-X, sotto gli spot del cluster). La riga è
        mostrata solo se ci sono spot su entrambi i lati.
        """
        self._spots = list(spots)
        sep_by_index = {}
        spots_list = self._spots
        for when, text in (separators or []):
            if when is None:
                continue
            for idx, s in enumerate(spots_list):
                if s.timestamp is not None and s.timestamp < when:
                    if 0 < idx < len(spots_list) and idx not in sep_by_index:
                        sep_by_index[idx] = text or "— cambio sorgente —"
                    break

        self.clearSpans()
        self.setRowCount(0)
        self.setRowCount(len(spots_list) + len(sep_by_index))
        self._row_spots = []
        self._separator_rows = []

        alert_bg = QColor(255, 176, 46, 46)  # ambra trasparente (tema scuro)
        dim = QColor("#777a82")

        dx_font = QFont("Monospace")
        dx_font.setBold(True)

        row = 0
        for spot_index, s in enumerate(spots_list):
            if spot_index in sep_by_index:
                self._add_separator_row(row, sep_by_index[spot_index])
                row += 1
            ora = s.timestamp.strftime("%H:%M") if s.timestamp else "—"
            freq = f"{s.freq_khz:.1f}"
            comment = (s.comment or "")[:120]
            if not s.has_coords:
                comment = "⚠ nessuna posizione — " + comment

            is_alert = spot_matches_alert(s, self._alert_entries)
            is_calling = bool(getattr(s, "calling_me", False))
            prefix = "📞 " if is_calling else ("⭐ " if is_alert else "")
            dx_text = prefix + s.dx_call

            log_status = None
            if self._adif is not None:
                log_status = self._adif.status_for(
                    s.dx_call, s.band, getattr(s, "country", None))
            log_label, log_color = LOG_STYLE.get(log_status, ("", None))

            values = [ora, dx_text, log_label, s.band, freq, s.mode,
                      s.spotter, comment]

            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 1:
                    item.setForeground(QColor("#ffb02e"))
                    item.setFont(dx_font)
                if col == 2:
                    if log_color:
                        item.setForeground(log_color)
                        f = QFont()
                        f.setBold(True)
                        item.setFont(f)
                    tip = LOG_TIP.get(log_status)
                    if tip:
                        item.setToolTip(tip)
                if col == 3:
                    item.setForeground(QColor(s.color))
                    f = QFont()
                    f.setBold(True)
                    item.setFont(f)
                    item.setText("● " + s.band)
                if not s.has_coords:
                    item.setForeground(dim)

                if is_alert or is_calling:
                    item.setBackground(alert_bg)
                    f = QFont()
                    f.setBold(True)
                    item.setFont(f)
                elif log_status == WORKED:
                    # B4: riga attenuata, ma la banda resta riconoscibile
                    if col != 3:
                        item.setForeground(dim)

                self.setItem(row, col, item)

            # Paese dello spotter come tooltip (21)
            sc = getattr(s, "spotter_country", None)
            if sc:
                flag = getattr(s, "spotter_flag", None) or ""
                tip = f"{s.spotter} — {sc}".strip()
                if flag:
                    tip = f"{flag} {tip}"
                self.item(row, 6).setToolTip(tip)

            self._row_spots.append(s)
            row += 1

    def _add_separator_row(self, row, text):
        """Riga rossa a tutta larghezza che separa due blocchi di spot."""
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignCenter)
        item.setForeground(QColor("#ffffff"))
        item.setBackground(QColor("#b22222"))
        f = QFont()
        f.setBold(True)
        item.setFont(f)
        # Non selezionabile: un clic sulla riga non deve scegliere uno spot.
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setToolTip("Separatore: gli spot sotto questa riga sono del blocco precedente")
        self.setSpan(row, 0, 1, len(COLUMNS))
        self.setItem(row, 0, item)
        self.setRowHeight(row, 22)
        self._row_spots.append(None)
        self._separator_rows.append(row)

    def _on_section_resized(self, _logical_index, _old_size, _new_size):
        # Salvataggio differito: durante il trascinamento l'evento arriva di
        # continuo e non deve rallentarlo scrivendo su disco a ogni pixel.
        self._save_widths_timer.start()

    def _save_column_widths(self):
        widths = [self.columnWidth(col) for col in range(len(COLUMNS) - 1)]
        try:
            QSettings().setValue("ui/spot_column_widths", widths)
        except Exception:  # noqa: BLE001
            pass

    def _spot_at_row(self, row):
        if 0 <= row < len(self._row_spots):
            return self._row_spots[row]
        return None

    def _on_cell_clicked(self, row, _col):
        spot = self._spot_at_row(row)
        if spot is not None:
            self.spot_selected.emit(spot)

    def _on_cell_double_clicked(self, row, _col):
        spot = self._spot_at_row(row)
        if spot is not None:
            self.spot_activated.emit(spot)
