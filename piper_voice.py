"""Sintesi vocale neurale opzionale basata su Piper.

Se il pacchetto Python ``piper`` e il modello italiano di Serena sono
presenti (inclusi nel pacchetto, oppure in ~/.cache/DXClusterMap/piper)
la voce degli avvisi è quella neurale; altrimenti l'app usa la voce di
sistema come prima. La sintesi avviene in locale, senza rete.

Il modello può essere indicato anche con la variabile d'ambiente
``DXCLUSTER_PIPER_MODEL``.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import sys
import threading
import wave
from pathlib import Path

log = logging.getLogger(__name__)

VOICE_NAME = "Serena"
MODEL_NAME = "it_IT-serena-medium.onnx"
# Piper: length_scale > 1 rallenta la voce. +12% resta naturale ma più
# comprensibile sulle bande e sui nominativi.
LENGTH_SCALE = 1.12
CACHE_DIR = Path.home() / ".cache" / "DXClusterMap" / "piper"


def _app_dir() -> Path:
    """Cartella dei dati inclusi nel pacchetto (o del sorgente)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def model_candidates():
    env = os.environ.get("DXCLUSTER_PIPER_MODEL")
    if env:
        yield Path(env).expanduser()
    yield _app_dir() / "voices" / MODEL_NAME
    yield CACHE_DIR / MODEL_NAME
    yield Path.home() / ".local" / "share" / "DXClusterMap" / "piper" / MODEL_NAME


def find_model():
    """Percorso del modello vocale, oppure None."""
    for path in model_candidates():
        if path.is_file():
            return path
    return None


def _piper_importable() -> bool:
    # find_spec non importa onnxruntime: il caricamento pesante avviene nel
    # thread di sintesi, senza bloccare la GUI.
    try:
        return importlib.util.find_spec("piper") is not None
    except (ImportError, ValueError):
        return False


def available() -> bool:
    """True se motore e modello sono utilizzabili."""
    return _piper_importable() and find_model() is not None


class PiperEngine:
    """Carica il modello una volta e sintetizza su file WAV."""

    def __init__(self):
        self._impl = None
        self._lock = threading.Lock()

    def synthesize(self, text: str, wav_path, volume: float = 1.0) -> bool:
        text = (text or "").strip()
        if not text:
            return False
        try:
            from piper import PiperVoice, SynthesisConfig
        except Exception as exc:  # noqa: BLE001
            log.debug("Piper non disponibile: %s", exc)
            return False
        model_path = find_model()
        if model_path is None:
            return False
        with self._lock:
            try:
                if self._impl is None:
                    self._impl = PiperVoice.load(str(model_path))
                config = SynthesisConfig(length_scale=LENGTH_SCALE)
                with wave.open(str(wav_path), "wb") as wav_file:
                    self._impl.synthesize_wav(text, wav_file, syn_config=config)
                return True
            except Exception as exc:  # noqa: BLE001
                log.warning("Sintesi Piper fallita: %s", exc)
                self._impl = None
                return False


_ENGINE = None
_ENGINE_LOCK = threading.Lock()


def get_engine() -> PiperEngine:
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = PiperEngine()
        return _ENGINE
