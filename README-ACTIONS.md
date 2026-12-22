# News montage — ONLY GitHub Actions (IGAS rule 22.12.2026)

Nothing renders locally. Pipeline:
1. Agent pushes `input/news.json` (episode, title, music_url, items[{text,label,image_url}]).
2. Workflow `.github/workflows/news-montage.yml` runs: prepare_news.py downloads
   images/music, tts_keys.py voices Puck on Gemini keys 1–3 (secrets
   GEMINI_API_KEY_1..3 in this repo), montage-claude.py renders 1080x1920.
3. Ready video is published as a Release asset:
   https://github.com/storagesasha-dot/-youtube-montage-Public/releases/download/ep-<episode>/video.mp4
4. Agent waits for that URL, checks it, publishes via Buffer/Instagram.
   Local ffmpeg/TTS montage is forbidden; if Actions fails, fix Actions, do not render locally.
