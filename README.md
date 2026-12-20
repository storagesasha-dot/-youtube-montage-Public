# YouTube montage (IGAS)

Второй GitHub Actions для параллельного монтажа YouTube Shorts до 3 минут.
Программа монтажа Claude: tools/montage-claude.py (вертикаль 1080x1920, переходы, плашки, без субтитров).
Workflow: скопировать tools/montage-render.yml в .github/workflows/montage-render.yml (интеграция Muse workflow писать не может, один раз вручную).
Рендер на runner 16 ГБ RAM, результат артефактом montage-video.
