# Video Editing (ffmpeg, бесплатно, на сервере Muse)

Локальный монтаж видео системным ffmpeg — без аккаунтов, без платных
сервисов, ничего не ставится на Mac пользователя. Helper — чистый
Python stdlib + вызовы ffmpeg/ffprobe:

`~/workspace/custom-skills/video-editing/bin/video.py`

Проверено 2026-12-17: ffmpeg 8.1.2 (`/usr/bin/ffmpeg`), кодеки
libx264 + aac, фильтры subtitles (libass), drawtext, crop, boxblur —
всё на месте, статичный билд не нужен. Шрифт по умолчанию
DejaVuSans-Bold — кириллица поддерживается.

## Команды

```bash
V=~/workspace/custom-skills/video-editing/bin/video.py

python3 $V info in.mp4                                  # ffprobe JSON
python3 $V reframe9x16 in.mp4 out.mp4                   # горизонт -> 1080x1920, crop по центру
python3 $V reframe9x16 in.mp4 out.mp4 --mode blur       # весь кадр + размытый фон
python3 $V trim in.mp4 out.mp4 --start 00:00:05 --end 00:00:20
python3 $V trim in.mp4 out.mp4 --start 5 --duration 15
python3 $V subtitles in.mp4 out.mp4 --srt subs.srt      # burn-in, стиль для соцсетей
python3 $V text in.mp4 out.mp4 --text "Заголовок" --position top
python3 $V extract-audio in.mp4 audio.wav               # 16 кГц моно для Whisper
python3 $V make-srt subs.srt --segments-json segs.json  # Whisper JSON -> SRT
python3 $V make-srt subs.srt --text-file lines.txt --duration 30
```

Общие флаги: `--force` (перезаписать выход; без него helper откажется),
`--crf 20` (качество x264), `--preset medium` (`ultrafast` для черновиков,
`slow` для финала). Выход mp4 — H.264 + AAC, `+faststart` для соцсетей.

Нюансы:
- `reframe9x16 --mode crop` режет бока горизонтального видео; если важный
  объект не по центру или нельзя терять края — бери `--mode blur`.
- `trim` перекодирует (кадрово точно), а не stream-copy — медленнее, но
  без битых первых кадров и рассинхрона звука.
- `subtitles`: белый жирный текст с чёрной обводкой, поднят над зоной UI
  TikTok/Reels (`--margin-v 60`, `--fontsize 20` в единицах ASS).
- `text`: текст пишется через textfile + `expansion=none`, поэтому кавычки,
  `%` и `:` в заголовке безопасны. Длинный заголовок не переносится сам —
  дели вручную короткими фразами, проверяй кадр.
- После рендера проверяй результат: `python3 $V info out.mp4` и, для
  текста/субтитров, кадр: `ffmpeg -ss 1 -i out.mp4 -frames:v 1 frame.jpg`.

## Субтитры из речи: Whisper -> SRT -> burn-in

Groq Whisper уже подключён (бесплатный лимит, ключ в secure vault):

```bash
V=~/workspace/custom-skills/video-editing/bin/video.py
python3 $V extract-audio in.mp4 /tmp/audio.wav
python3 ~/workspace/custom-connectors/custom.groq/bin/groq.py transcribe --file /tmp/audio.wav
```

Дальше по ситуации:
- Если транскрипт пришёл с сегментами/таймкодами (JSON вида
  `{"segments":[{"start":0.0,"end":2.4,"text":"..."}]}`) — сохрани его и:
  `python3 $V make-srt subs.srt --segments-json segs.json`
- Если пришёл только сплошной текст — разбей на короткие строки (3–6 слов,
  как читаются в TikTok) в `lines.txt` и:
  `python3 $V make-srt subs.srt --text-file lines.txt --duration <секунд видео>`
  (равномерная разбивка — приблизительная; для точной синхронизации
  проставь таймкоды вручную: `[0.0-2.5] текст` по строке, make-srt поймёт).
- Затем вшей: `python3 $V subtitles in.mp4 out.mp4 --srt subs.srt`
  и проверь кадр с субтитрами глазами перед публикацией.

## Что сюда НЕ входит

Генерация видео из HTML/React — это Remotion
(`~/workspace/remotion-videos/`, уже установлен и работает: React-композиции
-> headless Chrome -> ffmpeg). Этот skill — про монтаж готового видео:
переформат, обрезка, субтитры, заголовки, звук для транскрибации.

HyperFrames (heygen-com/hyperframes) оценён 2026-12-17 и сознательно
НЕ установлен: Apache-2.0 и бесплатно, но это тот же класс «HTML ->
headless Chrome -> ffmpeg», что уже закрывает Remotion; CLI молодой и
быстро меняется (0.9.x), тянет большой npm-граф и скачивает бинарь
chrome-headless-shell — ставить вслепую через npx не стали. Если
понадобится именно HTML-авторинг без React или их registry-блоки —
ставить отдельной задачей: зафиксировать версию, просмотреть
зависимости/postinstall, `hyperframes doctor`, тестовый рендер.
