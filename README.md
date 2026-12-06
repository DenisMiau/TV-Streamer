# TV Streamer

[![CI](https://github.com/DenisMiau/TV-Streamer/actions/workflows/ci.yml/badge.svg)](https://github.com/DenisMiau/TV-Streamer/actions/workflows/ci.yml)
[![Release Build](https://github.com/DenisMiau/TV-Streamer/actions/workflows/release.yml/badge.svg)](https://github.com/DenisMiau/TV-Streamer/actions/workflows/release.yml)
[![Latest Release](https://img.shields.io/github/v/release/DenisMiau/TV-Streamer)](https://github.com/DenisMiau/TV-Streamer/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Aplicație desktop Windows (open-source, Python + PySide6) pentru streaming direct **4K / HDR** de pe PC pe Smart TV (Samsung Tizen, Vortex, LG, Android TV etc.) prin DLNA/UPnP, cu subtitrări în română, telecomandă web de pe telefon și manager de descărcări integrat.

> *Open-source Windows desktop media streamer (DLNA/UPnP) with automatic AC3 audio / UTF-8 subtitle remuxing, mobile Web Remote, TMDB discovery, and fast incremental updates.*

---

## Funcționalități principale

- **Streaming DLNA 4K / HDR fără pierderi** — detectează automat Smart TV-ul din rețea, suportă reluarea de unde ai rămas și avansare automată la episodul următor la generic.
- **Compatibilitate maximă cu televizoare (Samsung / Vortex)** — convertește automat piste audio DTS / TrueHD în AC3 5.1 și poate integra subtitrarea aleasă direct în containerul MKV (`embed_subtitles`), fără re-encodare video.
- **Subtitrări automate & sincronizare live** — extragere piste MKV, descărcare OpenSubtitles, traducere automată în română și ajustare live de offset.
- **Telecomandă Web de pe telefon** — interfață responsive accesibilă doar din rețeaua locală (LAN) prin cod QR.
- **Descoperire filme & seriale** — secțiune *Populare* (TMDB, filtru pe platforme & genuri), *Seriale urmărite*, *Oprire automată (Sleep Timer)* și *Stinge ecranul PC*.
- **Update-uri automate rapide (~4.5 MB)** — actualizările noi se descarcă direct din aplicație în câteva secunde.

---

## Instalare rapidă (Windows 10 / 11)

1. Descarcă **`TV Streamer Setup.exe`** din pagina [Latest Release](https://github.com/DenisMiau/TV-Streamer/releases/latest).
2. Rulează installer-ul (se instalează în `%LOCALAPPDATA%\TV Streamer`, fără drepturi de administrator).
3. La lansare, aplicația se va actualiza automat pe viitor când apar versiuni noi.

---

## De ce apare Windows SmartScreen la prima instalare?

La prima rulare a fișierului descărcat din browser, Windows poate afișa mesajul **„Windows protected your PC” / „Windows v-a protejat PC-ul”**.

**De ce apare:**  
Un certificat comercial de semnare digitală pentru Windows (Code Signing) costă sute de euro pe an. Fiind un proiect gratuit și open-source, executabilul nu este semnat comercial, iar Windows afișează automat acest avertisment pentru orice `.exe` nou descărcat din browser.

**Cum poți verifica faptul că aplicația este curată:**
1. **Cod 100% public:** întregul cod sursă se află în acest repository și poate fi inspectat liber.
2. **Compilare transparentă în cloud (GitHub Actions):** pachetele din [Releases](https://github.com/DenisMiau/TV-Streamer/releases) sunt construite automat de serverele GitHub direct din codul public, cu **`SHA256SUMS.txt`** și **GitHub Build Provenance Attestation** verificabile public în tab-ul *Actions*.
3. **Confidențialitate:** toate setările personale (foldere, chei API, credențiale) rămân exclusiv pe PC-ul tău în `%LOCALAPPDATA%\TVStreamer\settings.json`.

**Cum treci de SmartScreen la prima instalare:**
- Click pe **More info (Mai multe informații)** → **Run anyway (Rulează oricum)**, **sau**
- Click dreapta pe `TV Streamer Setup.exe` → **Properties** → bifează **Unblock (Deblochează)** → **OK**.

> După instalarea inițială, update-urile automate descărcate din aplicație nu mai declanșează SmartScreen.

---

## Compilare din codul sursă (Build from Source)

Necesită **Windows 10/11** și **Python 3.14+**:

```powershell
git clone https://github.com/DenisMiau/TV-Streamer.git
cd TV-Streamer
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
```

Plasează `ffmpeg.exe` + `ffprobe.exe` în `tools\ffmpeg\` (sau în `PATH`) și `transmission-daemon.exe` (+ DLL-urile aferente) în `tools\transmission\`, apoi:

```powershell
# Rulează testele automate
.\.venv\Scripts\python.exe tests\test_improvements.py

# Rulează direct din sursă
.\.venv\Scripts\python.exe run_app.py

# Construiește aplicația portabilă, patch-ul rapid și installer-ul
.\.venv\Scripts\python.exe build_exe.py
.\.venv\Scripts\python.exe build_patch.py
.\.venv\Scripts\python.exe build_installer.py
```

---

## Licență

Acest proiect este licențiat sub **MIT License** — vezi fișierul [LICENSE](LICENSE).  
Binarele open-source opționale împachetate în distribuția Windows (**FFmpeg** și **Transmission**) rămân sub licențele lor originale (GPL/LGPL).
