#!/usr/bin/env python3
"""Prepare a news render inside GitHub Actions from input/news.json.

input/news.json:
{"episode":"20261222-1406","title":"ЗАГОЛОВОК\\n2 СТРОКИ",
 "music_url":"https://.../music.mp3",
 "items":[{"text":"...","label":"...","image_url":"https://.../1.jpg"}, ...]}
Writes assets/*.jpg, assets/music.mp3, input/script.txt, config.json
for tools/montage-claude.py. Runs ONLY in Actions (rule of IGAS 22.12.2026:
no local montage).
"""
import json, pathlib, urllib.request

root = pathlib.Path.cwd()
data = json.loads((root / "input/news.json").read_text(encoding="utf-8"))
assets = root / "assets"; assets.mkdir(exist_ok=True)
hdr = {"User-Agent": "Mozilla/5.0 (news montage actions)"}

def dl(url, dst):
    req = urllib.request.Request(url, headers=hdr)
    with urllib.request.urlopen(req, timeout=120) as r:
        dst.write_bytes(r.read())
    print("downloaded", dst, dst.stat().st_size)

news = []
for i, it in enumerate(data["items"], 1):
    img = assets / f"img{i}.jpg"
    dl(it["image_url"], img)
    news.append({"text": it["text"], "label": it.get("label", ""),
                 "image": f"assets/img{i}.jpg"})

music = None
if data.get("music_url"):
    dl(data["music_url"], assets / "music.mp3")
    music = "assets/music.mp3"

(root / "input/script.txt").write_text(
    "\n\n".join(it["text"] for it in data["items"]), encoding="utf-8")
(root / "input/episode.txt").write_text(str(data["episode"]), encoding="utf-8")

config = {
    "output": "out/video.mp4", "title": data["title"], "fps": 30,
    "voice": "assets/voice.wav", "music": music,
    "x264_preset": "ultrafast", "supersample": 1, "crossfade": 0.4,
    "font": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "banner": {"enabled": True, "font_size": 44, "pad": 36,
               "box_color": "0xB00020"},
    "subtitles": {"enabled": False},
    "timing": {"use_whisper": False},
    "audio": {"duck": True, "duck_ratio": 4, "music_rel_db": -22},
    "news": news,
}
(root / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
print("config.json ready, episode", data["episode"], "items", len(news))
