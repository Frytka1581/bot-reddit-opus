# Reddit / AI Story Bot v2.0 (Monetyzacja + Raspberry Pi 3B+)

Kompletnie przebudowany, lekki i w 100% zautomatyzowany pipeline do generowania i publikacji pionowych wideo (1080x1920) na **TikTok**, **Instagram Reels** i **YouTube Shorts**, zaprojektowany specjalnie z myślą o **maksymalnej monetyzacji** oraz pracy na **Raspberry Pi 3B+ (1 GB RAM)**.

---

## Co zostało zmienione względem starych skryptów (`wszystko.py` / `tiktok_bot.py` / `ytbot.py`)

1. **Działa stabilnie na Raspberry Pi 3B+ (1 GB RAM)**:
   - Usunięto **PyTorch**, **Coqui XTTS-v2**, **OpenAI Whisper** i **MoviePy** (które zużywały 3–5 GB RAM i powodowały OOM).
   - Nowy stos to: **Edge-TTS** (0 MB modeli lokalnych, natywne znaczniki `WordBoundary`) + **Pillow** + **czyste FFmpeg CLI** z szybkim `-ss`, limitem wątków `threads: 2`, `Nice=10` i limitem pamięci `MemoryMax=680M` w `systemd`.
2. **Zoptymalizowane pod monetyzację (TikTok CRP + YouTube Shorts + Reels)**:
   - **Długość 62–78 s**: TikTok Creator Rewards Program płaci wyłącznie za filmy **> 60 s**. Bot pilnuje liczby słów (180–215 słów) oraz automatycznie weryfikuje czas audio (jeśli brakuje sekund, dogenerowuje rozwinięcie lub lekko koryguje tempo mowy).
   - **Tryb Hybrid Reddit + Matryca Nisz High-RPM**: pobiera najświeższe historie z publicznego JSON Reddita (bez API key) i przepisuje je przez Gemini 2.5 Flash na angażujące scenariusze w 4 niszach: `drama_aita`, `revenge`, `finance_career` (najwyższe stawki reklamowe) oraz `mystery_safe`.
   - **Automatyczne serie Part 1 / Part 2**: Part 1 kończy się cliffhangerem, a Part 2 trafia do kolejki SQLite i publikuje się automatycznie w kolejnym slocie harmonogramu.
   - **Brand-Safety & Unikalność**: czyszczenie słów triggerujących demonetyzację, dopasowanie płci głosu lektora, losowy wybór niepowtarzanych fragmentów tła (`used_bg_segments` w SQLite), subtelne wariacje obrazu (`hflip`, `eq`, `vignette`), pasek postępu retencji, karta Reddit znikająca dokładnie po przeczytaniu hooka, dynamiczne napisy Hormozi-style w Safe Zone, dźwięk hooka (`pop`) i mastering audio `-14 LUFS` (`loudnorm`).
3. **Bezpieczeństwo**:
   - Wszystkie klucze przeniesione do `.env`. **Ważne:** stare pliki (`wszystko.py`, `ytbot.py`, `tiktok_bot.py`, `uploadpython.py`) miały wpisane na sztywno klucze API/sessionid — wycofaj je i wygeneruj nowe w Google AI Studio i TikToku.

---

## Szybkie uruchomienie na Raspberry Pi 3B+

1. Skopiuj projekt na Raspberry Pi (np. do `/home/pi/bot-reddit`), w tym pliki tła wideo do `assets/backgrounds/` (lub `tlo/`), oraz opcjonalnie własną muzykę bez praw autorskich (`.mp3`/`.wav`) do `assets/music/`.
2. Uruchom instalator:
   ```bash
   chmod +x deploy/install_rpi.sh
   ./deploy/install_rpi.sh
   ```
3. Uzupełnij `.env` swoimi kluczami (skopiowanym automatycznie z `.env.example`):
   ```bash
   nano .env
   ```
4. Przetestuj środowisko:
   ```bash
   .venv-rpi/bin/python run_bot.py doctor
   ```
5. Wygeneruj pierwszy film testowy (bez publikacji):
   ```bash
   .venv-rpi/bin/python run_bot.py generate
   ```

Timer `systemd` (`deploy/redditbot.timer`) uruchamia bota **3 razy dziennie** (`15:00`, `19:30`, `23:00` z losowym opóźnieniem 0–15 min). Między uruchomieniami bot zużywa **0 MB RAM**.

---

## Konfiguracja publikacji (100% automatycznej)

### 1. YouTube Shorts (Oficjalne YouTube Data API v3)
- W Google Cloud Console włącz **YouTube Data API v3** i pobierz `client_secrets.json` do głównego katalogu projektu.
- Autoryzuj raz (na RPi przez SSH użyj `--headless`):
  ```bash
  .venv-rpi/bin/python run_bot.py auth youtube --headless
  ```
- Zostanie utworzony `token.json` z automatycznym odświeżaniem (bot potrafi też jednorazowo zmigrować stary `token.pickle`).
- W `.env` ustaw `YOUTUBE_ENABLED=true`.
- Bot automatycznie wrzuci film z tagami pod Shorts oraz doda pierwszy komentarz z pytaniem napędzającym dyskusję (wymaga scope `youtube.force-ssl` przy autoryzacji).

### 2. Instagram Reels (Oficjalne Meta Graph API v21.0 + darmowe Cloudflare R2)
Meta API wymaga publicznego linku HTTPS do pliku MP4:
- Utwórz darmowy bucket **Cloudflare R2** (10 GB darmowe, brak opłat za transfer) z włączonym publicznym URL (`pub-xxxx.r2.dev`).
- W `.env` uzupełnij: `IG_USER_ID`, `IG_ACCESS_TOKEN`, `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `R2_PUBLIC_BASE_URL` oraz `INSTAGRAM_ENABLED=true`.
- Bot wrzuci MP4 do R2, opublikuje Reel na Instagramie, doda pierwszy komentarz i **od razu usunie plik tymczasowy z R2**.
- Alternatywnie ustaw `staging_mode: "tunnel"` w `config.yaml` i `PUBLIC_BASE_URL` w `.env`, jeśli wystawiasz katalog przez Cloudflare Tunnel z Raspberry Pi.

### 3. TikTok (Oficjalne Content Posting API v2 lub Webhook Bridge)
- **Opcja A — TikTok Content Posting API v2 (`TIKTOK_ENABLED=true`)**:
  - `TIKTOK_PUBLISH_MODE=inbox` wysyła gotowy film jako **szkic do skrzynki TikTok** (działa natychmiast bez przechodzenia pełnego audytu Direct Post).
  - `TIKTOK_PUBLISH_MODE=direct` publikuje w 100% automatycznie na profil (wymaga zatwierdzenia aplikacji przez TikTok pod `video.publish`).
- **Opcja B — Webhook Bridge (`WEBHOOK_ENABLED=true`)**:
  - Jeśli używasz zewnętrznego schedulera z oficjalnym API (np. Postiz, Upload-Post, n8n, Make), podaj `PUBLISH_WEBHOOK_URL` i `PUBLISH_WEBHOOK_TOKEN` w `.env` — bot wyśle plik MP4 i gotowe opisy dla wszystkich platform.

### 4. Telegram (Powiadomienia + awaryjny tryb draft na telefon)
- Utwórz bota przez `@BotFather` i podaj `TELEGRAM_BOT_TOKEN` oraz `TELEGRAM_CHAT_ID` w `.env`, ustaw `TELEGRAM_ENABLED=true`.
- Dostaniesz raport każdego filmu, alerty o temperaturze/miejscu na dysku RPi oraz (opcjonalnie) gotowy plik MP4 z opisami gotowymi do wklejenia.

### 5. Zernio (1 API dla Instagram Reels + TikTok + opcjonalnie YouTube)
- Ustaw `ZERNIO_ENABLED=true` i wklej `ZERNIO_API_KEY` w `klucze.env`.
- Podłącz swoje konta w panelu https://zernio.com i sprawdź połączenie komendą:
  ```bash
  python run_bot.py zernio
  ```
- Bot sam wysyła wideo przez presigned upload (`POST /v1/media/presign`) i publikuje na wskazane platformy z `ZERNIO_TARGET_PLATFORMS` (domyślnie `instagram,tiktok`).

---

## Przydatne komendy CLI

```bash
python run_bot.py doctor              # Pełna diagnostyka (dysk, RAM, temperatura RPi, ffmpeg, tła)
python run_bot.py zernio              # Lista podpiętych kont w Zernio (tylko odczyt)
python run_bot.py generate            # Wygeneruj 1 wideo bez publikowania
python run_bot.py generate --series   # Wymuś serię Part 1 + Part 2
python run_bot.py run                 # Pełny cykl: retry -> generate -> publish -> cleanup
python run_bot.py retry               # Ponów nieudane publikacje dla włączonych platform
python run_bot.py stats               # Statystyki z bazy SQLite (data/bot.db)
python run_bot.py cleanup             # Ręczne czyszczenie plików tymczasowych i starych wideo
```
