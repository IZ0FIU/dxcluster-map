#!/usr/bin/env python3
"""Scarica il modello vocale Piper di Serena nella cartella ``voices/``.

Serve solo alla compilazione dei pacchetti (AppImage, installer Windows):
il modello non è versionato in git perché pesa ~61 MB. Il download è
fissato a un commit preciso del repository delle voci Piper.

Uso: python packaging/fetch_voice.py
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

# Commit di rhasspy/piper-voices usato per una build riproducibile.
REVISION = "9642c3d66c983be64ac78d7c95eaa30aee17f638"
BASE = ("https://huggingface.co/rhasspy/piper-voices/resolve/"
        f"{REVISION}/it/it_IT/serena/medium")
FILES = ("it_IT-serena-medium.onnx", "it_IT-serena-medium.onnx.json")
DEST = Path(__file__).resolve().parent.parent / "voices"


def download(name: str) -> None:
    url = f"{BASE}/{name}"
    target = DEST / name
    if target.is_file() and target.stat().st_size > 1024:
        print(f"   già presente: {name}")
        return
    print(f"   scarico {name} …")
    tmp = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as response:
        with open(tmp, "wb") as out:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
    tmp.replace(target)
    print(f"   {name}: {target.stat().st_size / 1024 / 1024:.1f} MB")


def main() -> int:
    DEST.mkdir(parents=True, exist_ok=True)
    try:
        for name in FILES:
            download(name)
    except Exception as exc:  # noqa: BLE001
        print(f"Download del modello vocale fallito: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
