# Kontekst produkcyjny bota (Handoff dla Opus 5.5)

Ten plik opisuje środowisko produkcyjne, wyniki z TikToka/YouTube oraz twarde ograniczenia sprzętowe, których nie widać z samego kodu źródłowego.

## 1. Cel i aktywny tryb
- Główny aktywny format to **`chat`** (`content.format: "chat"`, `content.chat_theme: "light"` w `config.yaml` na produkcji).
- Tryb `reddit` pozostaje jako zapasowy (przełączany w `config.yaml`), ale nie wolno go psuć.
- Publikacja leci automatycznie na **YouTube Shorts** (`@vixhael`) i **TikTok** (`@xalerin_` przez Zernio API).

## 2. Środowisko produkcyjne (Raspberry Pi 3B+)
- **Sprzęt:** Raspberry Pi 3B+ (**905 MB RAM**, swap 905 MB, 4 rdzenie ARM, Python 3.13 w `.venv-rpi/`).
- **Współdzielony serwer:** Na tym samym RPi działają inne usługi (`trener-web.service`, `trener-bot.service`, `pi_hub`) — bot nie może zjadać całego RAM-u ani zamrażać systemu.
- **Ustawienia RPi w `config.yaml`:** `720x1280`, `fps: 30`, `preset: "ultrafast"`, `crf: 19`, `threads: 2`, `chat_rate: "+32%"`.
- **Tło dla chatu:** `assets/chat_backgrounds/bg_minecraft_parkour_vertical_720p30.mp4` (965 s, pionowy Minecraft parkour 720p30).
- **Harmonogram (`crontab`):** `deploy/run_cron.sh --jitter` o `08:00` (pn-pt), `09:00` (sob-nd), `15:30`, `22:00`.

## 3. Twarde ograniczenia techniczne (nie łamać!)
1. **Brak emoji Unicode w Pillow na Linux/RPi:** Czcionki systemowe (`DejaVuSans`) rysują puste prostokąty zamiast emoji. Wszystko przechodzi przez `clean_ascii_ui_text()`. Jeśli chcesz dodać reakcje typu emoji, muszą to być grafiki PNG/wektory, nie tekst Unicode.
2. **FFmpeg na RPi:** Używaj inline `-filter_complex` (nie `-filter_complex_script`, który zawodzi na tej kompilacji FFmpeg). Nie dodawaj ciężkich filtrów per-klatka typu `zoompan` na całym wideo 720p/1080p — efekt shake/pop przy twiście robimy tanio na poziomie pojedynczych klatek PNG w `concat` (`chat_renderer.py`), dzięki czemu cały render 45–50 s trwa na RPi ok. 2–3 min.
3. **Fallback modeli Gemini:** `gemini-3.5-flash` miewa szczyty `503 UNAVAILABLE`, a `gemini-2.5-flash` / `gemini-flash-latest` zwracają `404`. W `bot/chat/chat_generator.py` jest lista fallbacków (`gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`) — zachowaj ją przy zmianach.
4. **YouTube przypięte komentarze:** Obecny `token.json` ma tylko scope `youtube.upload`, więc `commentThreads.insert` rzuca `403 insufficientPermissions` (to znany problem po stronie tokena OAuth, nie błąd logiki publikacji).

## 4. Aktualne statystyki z produkcji (pobrane 11.12.2026 ~21:45 CET)

### TikTok (`@xalerin_` — 34 obserwujących, 155 polubień)
- **Format `reddit` (starsze filmy):** 286–484 wyświetleń, śr. czas oglądania 5,05–12,87 s, **1,5%–7,9%** ukończeń (*Watched full video*), 0 komentarzy pod prawie każdym filmem.
- **Format `chat` v1 (85 s):** `479` wyświetleń (`He found a secret lease...`), śr. czas 14,75 s, **9,9%** ukończeń, 9 like / 1 kom / 1 share / 1 save.
- **Format `chat` v2 (krótszy ~43–48 s, szybki TTS +32%, haczyk 0–2,5 s):**
  - `She was framed until she remembered her dashcam` (`7717415837501525287`): **625 wyświetleń** (15% ukończeń wg TikTok Studio po 9h)
  - `Never ignore a wrong number text at midnight` (`7717700635944062247`): **599 wyświetleń**
  - `did she go too far by draining the account at the end?` (`7717784974740491559`): **617 wyświetleń**
  - `Her sister thought family meant no consequences` (`7717941048206478631`, dziś rano): **201 wyświetleń** (w trakcie dystrybucji)
  - `Was taking the whole wedding account too far...` (`7718143222207286561`, świeży): **29 wyświetleń**
- **Wniosek pod dalszą rozbudowę:** Chat v2 jako jedyny przełamał barierę 500 wyświetleń (599–625 na 3/3 przetworzonych filmach). Główny wąski gardło z TikTok Studio to nadal odpad części widzów w `0:01 / 0:02` — dopracowanie pierwszych 1,5 s może podbić filmy z ~600 na kilka/kilkanaście tysięcy.

### YouTube Shorts (`@vixhael` — 6 subskrybentów, 24 filmy)
- **Najnowsze filmy `chat`:**
  - `Boyfriend Scammed Me and Stranger` (`DSit294hoxc`): **1,6 tys. wyświetleń**
  - `He Dumped Her Right Before Closing On A House` (`Yhjaads1oik`): **1,3 tys. wyświetleń**
  - `He Got Caught On Camera Stealing Cash...` (`y1omCfCHsD4`): **1,3 tys. wyświetleń**
  - `He falsely accused her of stealing until she checked her dashcam` (`5-i9VFgJMd0`): **1,2 tys. wyświetleń**
  - `He found my secret apartment lease...` (`ye6MLY-Xzuk`): **1,2 tys. wyświetleń**
  - `She Stole Mom's Medical Money...` (`kN0r-hSfS20`, dziś rano): **1 wyświetlenie** (czeka na falę Shorts)
  - `He lied about his location...` (`cG4PG_e_l3c`, 21:17): **0 wyświetleń** (świeżo opublikowany)
- **Starsze filmy `reddit`:** rozstrzał od `488–591` (`Entitled Cousin`, `Management Fired IT`, `Joint Savings`) do `906–1,8 tys.` (`Manager Banned Overtime` 1,8 tys., `I Left My Daughter` 1,2 tys., `Freeloading Roommate` 1,2 tys.).
