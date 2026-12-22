# Новостные ролики TikTok @isranews247 — промпт и правила (перенесено с сервера Muse 22.12.2026)

Монтаж ТОЛЬКО на GitHub Actions (второй хаб storagesasha-dot/-youtube-montage-Public), локально не монтировать.
Скрипт монтажа: tools/montage-claude.py — тот же, что работал на сервере, настройки одинаковые.
Озвучка: tools/tts_news.py — Gemini 3.1 Flash TTS, голос Puck, гонзо, ключи GEMINI_API_KEY_1..3 параллельно.
Промпт озвучки (DIRECTOR'S NOTES, обычный промпт зачитывается вслух):
Style: a real living man talking to a friend, not an announcer and not a robot. Natural pauses, varied intonation, a smile and irony in the voice, black-humor gonzo energy, clear diction. Pace: lively conversational tempo, never monotone. Accent: Russian.

Правила ролика:
- 8 роликов в день до 2 минут, окно 14:00–22:00 Asia/Jerusalem, самая сильная новость, хук первые 1–2 секунды.
- Вертикаль 1080x1920, картинка целиком по центру без растяжения/сжатия, блюр-фон той же картинки, без тряски.
- Анимированная графика, плашки максимум 2 строки, верх от 300 px, отступы от 80 px, нумерованные около y=1320, не на лице.
- Тихая музыка Mixkit под голосом около −22 дБ с ducking, без субтитров, без звука рации.
- Источники голосом не называть. Нет Gemini TTS — ролик не публиковать. Fenrir/Charon/женский/Piper/Edge запрещены.
- Тот же ролик в Instagram Stories до 60 сек; YouTube не заливать (отмена 22.12.2026).
- Каждое видео перепроверять кадром глазами перед публикацией.

Вход Action: input/script.txt (текст озвучки), input/config.json (конфиг montage-claude.py),
картинки по URL в config или input/. Выход: artifact video (out.mp4).
Секреты репозитория: GEMINI_API_KEY_1, GEMINI_API_KEY_2, GEMINI_API_KEY_3.
