#!/usr/bin/env python3
"""Ponte UDP autonomo WSJT-X -> WavelogGate (+ copia per DX Cluster Map).

Gira come servizio systemd utente (vedi packaging/install_bridge.sh) ed è
indipendente dalla GUI di DX Cluster Map: se l'app è chiusa, il fine QSO
di WSJT-X arriva comunque a WavelogGate.

Flusso:
  WSJT-X --UDP--> 127.0.0.1:2237 (questo ponte)
                      |---> 127.0.0.1:2238  WavelogGate (log QSO)
                      |---> 127.0.0.1:2240  DX Cluster Map (solo vista)

I Reply di DX Cluster Map (che deve rispondere alla porta effimera di
WSJT-X) arrivano invece sulla porta di controllo 2241: il ponte li
inoltra al mittente WSJT-X memorizzato dall'ultimo datagramma ricevuto.

Solo libreria standard: nessun requisito oltre Python 3.
"""
from __future__ import annotations

import argparse
import select
import socket
import struct
import sys

MAGIC = 0xADBCCBDA
# Messaggi che viaggiano "inverso" (dalle app verso WSJT-X), NetworkMessage:
# Clear(3), Reply(4), Replay(7), HaltTx(8), FreeText(9), Location(11),
# HighlightCallsign(13) — vanno rimandati al mittente WSJT-X.
IN_TYPES = {3, 4, 7, 8, 9, 11, 13}


def packet_type(data: bytes):
    """Tipo WSJT-X del datagramma, oppure None se non è del protocollo."""
    if len(data) < 12:
        return None
    magic, _schema, qtype = struct.unpack(">III", data[:12])
    if magic != MAGIC:
        return None
    return qtype


def _bind_udp(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.setblocking(False)
    return sock


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", type=int, default=2237,
                        help="porta dove WSJT-X invia (default 2237)")
    parser.add_argument("--waveloggate", default="127.0.0.1:2238",
                        help="destinazione log (default 127.0.0.1:2238)")
    parser.add_argument("--display", default="127.0.0.1:2240",
                        help="copia per DX Cluster Map (default 127.0.0.1:2240)")
    parser.add_argument("--control", type=int, default=2241,
                        help="porta di controllo per i Reply (default 2241)")
    args = parser.parse_args(argv)

    def parse_addr(text):
        host, _, port = text.rpartition(":")
        return (host or "127.0.0.1", int(port))

    wlg_addr = parse_addr(args.waveloggate)
    display_addr = parse_addr(args.display)

    listen_sock = _bind_udp("0.0.0.0", args.listen)
    control_sock = _bind_udp("127.0.0.1", args.control)
    peer = None  # ultimo mittente WSJT-X (host, porta effimera)

    print(f"dxcm-bridge in ascolto su :{args.listen} "
          f"-> WavelogGate {wlg_addr}, copia vista {display_addr}, "
          f"controllo :{args.control}", flush=True)

    while True:
        readable, _, _ = select.select([listen_sock, control_sock], [], [], 30)
        for sock in readable:
            try:
                data, addr = sock.recvfrom(65536)
            except OSError:
                continue
            qtype = packet_type(data)
            if sock is control_sock:
                # Comando (Reply & C.) da DX Cluster Map: a WSJT-X
                if qtype in IN_TYPES and peer is not None:
                    try:
                        listen_sock.sendto(data, peer)
                    except OSError:
                        pass
                continue
            # Datagramma in arrivo sulla porta di WSJT-X
            if qtype is None:
                continue
            if addr != peer:
                peer = addr
                print(f"WSJT-X mittente: {addr[0]}:{addr[1]}", flush=True)
            if qtype in IN_TYPES:
                # Non dovrebbe succedere (sono le app a mandarli): se capita
                # su questa porta, rimandali a WSJT-X invece di registrarli
                if peer is not None and addr != peer:
                    try:
                        listen_sock.sendto(data, peer)
                    except OSError:
                        pass
                continue
            for dest in (wlg_addr, display_addr):
                try:
                    listen_sock.sendto(data, dest)
                except OSError:
                    pass  # destinazione spenta: il log non deve bloccarsi


if __name__ == "__main__":
    sys.exit(main())
