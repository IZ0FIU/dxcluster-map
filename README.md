# DX Cluster Map

Mappa interattiva degli spot radioamatoriali per desktop: sorgenti multiple
(Spothole, WSJT-X e PSK Reporter), satelliti in tempo reale, previsione dei
passaggi, worked-before dal log ADIF, propagazione HF (HamQSL) e avvisi
sonori/vocali.

[![Release](https://img.shields.io/github/v/release/IZ0FIU/dxcluster-map?color=ffb02e&label=versione)](https://github.com/IZ0FIU/dxcluster-map/releases/latest)
[![Piattaforme](https://img.shields.io/badge/Windows%20%7C%20Linux-3a3c42)](#download)
[![Licenza](https://img.shields.io/badge/licenza-MIT-8d9099)](#licenza)

![DX Cluster Map — schermata principale](docs/screenshot.png)

## Download

Dalla pagina [Releases](https://github.com/IZ0FIU/dxcluster-map/releases/latest):

| Piattaforma | File | Avvio |
|---|---|---|
| **Windows 10/11 (64 bit)** | `DXClusterMap-vX.Y.Z-windows-setup.exe` | esegui l'installer: installazione per utente, senza permessi di amministratore |
| **Windows (portable)** | `DXClusterMap-vX.Y.Z-windows-x64.zip` | scompatta e avvia `DXClusterMap.exe` |
| **Linux (AppImage)** | `DXClusterMap-vX.Y.Z-x86_64.AppImage` | rendi eseguibile e avvia: nessuna installazione |
| **Linux (sorgenti)** | `DXClusterMap-vX.Y.Z-linux.tar.gz` | scompatta, crea il venv, `pip install -r requirements.txt`, poi `./run.sh` |

Su Windows non serve installare Python: l'eseguibile contiene già Python e
Qt/PySide6. L'installer crea i collegamenti nel menu Start e, se vuoi, sul
desktop; la versione portable non scrive nulla nel sistema. I dati utente
(impostazioni e log) restano in `%LOCALAPPDATA%\DXClusterMap`.

Al primo avvio Windows SmartScreen potrebbe chiedere conferma perché
l'eseguibile non è firmato: scegli **Ulteriori informazioni → Esegui comunque**.

### Linux

L'**AppImage** contiene già Python e Qt: è un singolo file, non serve
installare nulla.

```bash
chmod +x DXClusterMap-vX.Y.Z-x86_64.AppImage
./DXClusterMap-vX.Y.Z-x86_64.AppImage
```

Per integrare l'icona nel menu applicazioni puoi usare
[AppImageLauncher](https://github.com/TheAssassin/AppImageLauncher) o spostare
il file in `~/Applications`.

Se l'AppImage non parte perché manca FUSE 2 (su alcune distribuzioni recenti
non è installato per default), avviala così:

```bash
./DXClusterMap-vX.Y.Z-x86_64.AppImage --appimage-extract-and-run
```

In alternativa, dai **sorgenti** (serve Python 3.10 o superiore con
`python3-venv` e una connessione a Internet per le mappe e i dati TLE):

```bash
tar xzf DXClusterMap-vX.Y.Z-linux.tar.gz
cd DXClusterMap-vX.Y.Z
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./run.sh
```

> **Voce Piper dai sorgenti:** `piper-tts`/`onnxruntime` non hanno ancora
> pacchetti per Python 3.15, quindi la voce Serena risulta “non disponibile”
> se l'app gira con Python 3.15. Per usarla anche da sorgente crea un
> ambiente Python 3.12 (`uv venv --python 3.12 .venv312` e
> `uv pip install -r requirements.txt -r requirements-voice.txt`):
> `./run.sh` lo usa automaticamente. Nei pacchetti AppImage e Windows la
> voce è già inclusa.

## Funzioni principali

- **Sorgenti dati** — Spothole (cluster web), WSJT-X via UDP locale (porta
  2237), PSK Reporter (polling ogni 10 minuti con backoff) e attivazioni
  **SOTA/POTA** via Spothole v3 (doppio clic per sintonizzare); al cambio di
  sorgente una **riga rossa** separa nella lista gli spot del blocco
  precedente da quelli nuovi, e le decodifiche WSJT-X non sono nascoste dai
  filtri banda/continente del cluster
- **Ponte UDP** — inoltro byte-per-byte dei datagrammi WSJT-X ad altri
  programmi (es. WavelogGate) su una porta separata, per default
  `127.0.0.1:2238`; il ponte resta attivo in ogni modalità di
  visualizzazione, così il fine QSO registrato da WSJT-X arriva al log
  anche guardando il Cluster. Per renderlo **indipendente dall'app**
  (il log funziona anche a DX Cluster Map chiusa), usa il pulsante
  **Installa ponte autonomo** in *Impostazioni → Sorgenti* (Linux:
  servizio systemd o autostart; Windows: avvio automatico) oppure, dai
  sorgenti, `./packaging/install_bridge.sh`: un piccolo demone
  (`udp_bridge.py`, sola libreria standard) in ascolto sulla 2237 che
  inoltra a WavelogGate (2238) e una copia a DX Cluster Map (2240);
  i Reply viaggiano sulla sua porta di controllo (2241). Nei pacchetti
  scaricabili il ponte è incluso e il pulsante lo installa da lì
- **Satelliti** — circa 100 satelliti radioamatoriali con posizione in tempo
  reale, etichetta e traiettoria orbitale (clic sul marker); cache TLE su disco
  per 24 ore
- **Passaggi satelliti** (`F10`) — previsione AOS/LOS, elevazione massima,
  azimut e **polar plot** del passaggio, calcolata con SGP4; con
  **Satelliti → Avvisi di passaggio (AOS)** l'app avvisa 10 minuti prima
  dell'AOS dei satelliti selezionati (anche via push, se attive)
- **Worked-before da log ADIF** — legge `wsjtx_log.adi`, marca **B4** gli spot
  già a log e segnala **NUOVO** (nuova entità DXCC) e **BANDA** (nuova banda);
  ricarica automatica quando WSJT-X aggiorna il log
- **Avvisi sonori e vocali** — suoni distinti per alert, nuovo DXCC e
  "ti sta chiamando" (decodifiche WSJT-X col proprio nominativo), con sintesi
  vocale e notifica di sistema
- **Filtri** — bande, modo, continente dello spotter, età degli spot, satellite,
  nominativi in alert e rotta verso un locator target
- **Mappa** — grayline, heatmap, legenda bande, distanza e bearing dal proprio
  locator, rotta a grande cerchio verso il target
- **Interfaccia** — tema scuro/chiaro, dock spostabili, orologio UTC nella
  barra di stato, icona nel system tray
- **Impostazioni a schede** — un unico dialogo con sezioni *Stazione*, *Log
  ADIF*, *Avvisi*, *Filtri*, *Radio*, *Sorgenti* e *Aggiornamenti*; il menu
  omonimo apre direttamente la sezione scelta

## Passaggi satelliti

Apri la finestra da **Satelliti → Passaggi e polar plot…** oppure con `F10`.

![Passaggi satelliti — tabella AOS/LOS e polar plot](docs/passes.png)

- Tabella con **AOS, LOS, durata, elevazione massima, azimut** e conto alla
  rovescia, con orari in UTC
- **Polar plot** con nord in alto, cerchi a 30/60/90°, traiettoria del
  passaggio, punti di AOS/LOS e di massima elevazione
- Posizione attuale del satellite: se è sotto l'orizzonte il plot lo indica
  invece di disegnare un punto fuorviante
- Filtri per satellite, elevazione minima e orizzonte (6/12/24/48 ore)
- Richiede il **locator** impostato in *Impostazioni → Locator*

## Worked-before dal log ADIF

Il percorso di `wsjtx_log.adi` viene rilevato automaticamente; puoi indicarne
uno diverso in *Impostazioni → File ADIF* (con pulsante **Sfoglia…**).

| Badge | Significato |
|---|---|
| **B4** | Nominativo già a log su quella banda (riga attenuata) |
| **NUOVO** | Nuova entità DXCC, mai lavorata |
| **BANDA** | Entità già lavorata, ma non su quella banda |

Il file viene ricaricato automaticamente quando cambia; puoi forzare la
rilettura con `F9`. Lo stato è visibile anche nel **Dettaglio stazione** e
nelle statistiche del log.

## Avvisi sonori e vocali

In *Impostazioni → Avvisi* puoi attivare suono e voce, regolare il volume e
usare **Prova**.

- Suoni distinti per alert generico, **nuovo DXCC** e **"ti sta chiamando"**
- **Tipo di voce** in *Impostazioni → Avvisi*: **Piper — Serena**, voce
  neurale italiana inclusa nel pacchetto (funziona offline, ritmo leggermente
  rallentato per essere più comprensibile), oppure la voce di sistema
- Se Piper non è disponibile, la voce usa `QtTextToSpeech` (motore
  `speechd`) e in ultima istanza `spd-say`/`espeak-ng`
- "Ti sta chiamando" riconosce le decodifiche WSJT-X indirizzate al tuo
  nominativo (es. `W1ABC IZ0FIU -10`) e mostra anche una notifica di sistema
- Il campo **Nominativo** in *Impostazioni* è usato per questo controllo; se
  vuoto viene usato il nominativo di PSK Reporter

### Push sul telefono (Telegram / ntfy)

In *Impostazioni → Avvisi → Avvisi sul telefono* puoi far arrivare gli alert
anche sul telefono, ovunque ti trovi (il PC deve restare acceso con l'app
aperta):

- **Telegram**: crea un bot con `@BotFather` (`/newbot`), incolla qui il
  token, abilita la casella e premi **Prova push** (prima apri la chat col
  bot e premi **Avvia**: il Chat ID viene rilevato automaticamente). Gli
  alert arrivano come normali messaggi Telegram.
- **ntfy**: installa l'app ntfy sul telefono e abbonati a un topic lungo e
  casuale (es. `dxcm-9f3ka82xz`); è la chiave di accesso, chi non lo conosce
  non può leggere né inviare. Il server si può cambiare (anche self-hosted).

Le notifiche sono diradate (al massimo una ogni 10 secondi) per non
intassare il telefono durante le raffiche di decodifiche FT8.

## Sintonizzazione radio (Hamlib)

Se sul computer è in ascolto un demone **`rigctld`** (Hamlib), DX Cluster Map
può sintonizzare la radio:

- **doppio clic** su uno spot della lista, oppure pulsante **📻 Sintonizza
  radio** nel pannello Dettaglio;
- **QSY rapidi** dal menu **Radio → QSY rapidi**: frequenze FT8/FT4/CW
  preimpostate per banda, con un clic;
- in modalità WSJT-X il doppio clic su una decodifica invia anche il
  **Reply** a WSJT-X (come doppio clic nella sua finestra Band Activity:
  imposta il bersaglio della QSO), se l'opzione è attiva in
  *Impostazioni → Radio*; disponibile anche il pulsante
  **📨 Rispondi via WSJT-X** nel Dettaglio. In WSJT-X va attivata
  *Settings → Reporting → Accept UDP requests*;
- in *Impostazioni → Radio* si impostano server e porta (`127.0.0.1:4532` di
  default), si abilita la funzione e si può scegliere se inviare **solo la
  frequenza** o anche il modo;
- i modi digitali (FT8, FT4, PSK…) vengono mappati su **USB-D** (`PKTUSB` in
  Hamlib), così la radio resta in modalità dati; se il rig non supporta
  `PKTUSB` l'app ripiega automaticamente su USB;
- il pulsante **Prova** mostra frequenza corrente e stato PTT (la versione
  Hamlib è mostrata quando il rig la espone).

`rigctld` è pensato per **condividere la radio tra più programmi**: WSJT-X,
WavelogGate e DX Cluster Map possono collegarsi allo stesso server TCP. Ogni
sintonizzazione apre una connessione breve e la chiude, quindi non resta
occupato nulla.

```bash
# esempio: IC-7300 su /dev/ttyUSB0, condiviso da tutti i programmi
rigctld -m 3073 -r /dev/ttyUSB0 -s 19200 -t 4532
```

In WSJT-X imposta *Radio → Rig* su **Hamlib NET rigctl**,
`127.0.0.1:4532`: in questo modo il cavo seriale resta a `rigctld` e tutti i
client lo condividono. Se invece WSJT-X apre direttamente la porta seriale,
un secondo programma non può usarla: è il caso in cui va spostato su
“Hamlib NET rigctl”.

Per sicurezza la frequenza **non viene cambiata mentre la radio trasmette**
(viene letto il PTT) e le operazioni hanno un timeout breve: se la radio è
spenta o scollegata l'app avvisa senza bloccarsi.

## Aggiornamenti

All'avvio DX Cluster Map può controllare su GitHub se è disponibile una nuova
release. Se c'è, compare un avviso con il link alla pagina di download; non
viene scaricato nulla automaticamente. Il controllo si può disattivare in
*Impostazioni → Aggiornamenti* e, per una singola versione, con “Non avvisare
per questa versione”.

## Scorciatoie da tastiera

| Tasto | Azione |
|---|---|
| `F5` | Aggiorna gli spot |
| `F9` | Ricarica il log ADIF |
| `F10` | Passaggi satelliti e polar plot |
| `F11` | Mappa a tutto schermo |
| `Esc` | Torna alla lista / esci da tutto schermo |
| `Ctrl+F` | Vai al campo Avvisi |

## Primo avvio

1. Imposta il **locator** della tua stazione in *Impostazioni → Locator*
2. Indica il tuo **nominativo** in *Impostazioni → Nominativo* (per gli avvisi
   "ti sta chiamando")
3. Controlla il percorso del **file ADIF** in *Impostazioni → File ADIF*
4. Scegli la **Modalità operativa** nella barra dei filtri: Cluster, WSJT-X o
   PSK Reporter

## Sviluppo

Il progetto è in Python con PySide6; la mappa usa Leaflet. Per eseguire dal
sorgente, eseguire i test e pubblicare una release vedi
[CONTRIBUTING.md](CONTRIBUTING.md).

## Licenza

MIT — vedi [LICENSE](LICENSE). Il software è fornito così com'è, senza
garanzie; puoi usarlo, modificarlo e ridistribuirlo mantenendo l'avviso di
copyright.

La voce neurale **Serena** (Piper) è inclusa nei pacchetti e deriva dal
dataset [committa/serena-synthetic-it-27h](https://huggingface.co/datasets/committa/serena-synthetic-it-27h),
distribuito con licenza **CC-BY-4.0**. Le voci Piper sono di
[rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices).
