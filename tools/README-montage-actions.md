# Монтаж Claude в GitHub Actions
Программа: tools/montage-claude.py (вертикальный монтаж 1080x1920, ffmpeg).
Workflow: .github/workflows/montage-render.yml — ручной запуск (workflow_dispatch) для больших роликов, рендер на runner 16 ГБ RAM, результат артефактом montage-video.
Для реального ролика: заменить тестовые assets/config.json на настоящие фото, голос и конфиг.
