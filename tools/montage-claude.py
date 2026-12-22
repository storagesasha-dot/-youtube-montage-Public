#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
montage.py — автоматический монтаж вертикальных новостных роликов 1080x1920 для TikTok.

Зависимости: Python 3.8+ (только стандартная библиотека), ffmpeg и ffprobe (4.4+).
Запуск:
    python3 montage.py config.json [--dry-run] [--debug] [--skip-critic]
                                   [--no-publish] [--clean]
Коды выхода: 0 — готово; 1 — ошибка; 2 — ролик собран, но проверка качества не пройдена.
Всё, что зависит от внешних API (озвучка, Whisper, критика, апскейл, публикация),
делается через helper-скрипты: пути и шаблоны команд задаются в конфиге,
ключей в коде нет.
"""
import argparse
import copy
import json
import logging
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

W, H = 1080, 1920
AR = W / H
FF = ["ffmpeg", "-y", "-hide_banner", "-nostdin"]
MOTIONS = ("auto", "none", "zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down")
log = logging.getLogger("montage")

DEFAULTS = {
    "output": "out/video.mp4",
    "work_dir": None,
    "title": "",
    "fps": 30,
    "video_bitrate": "10M",
    "x264_preset": "medium",
    "font": None,
    "voice": "voice.wav",
    "music": None,
    "crossfade": 0.4,
    "fade_in": 0.4,
    "fade_out": 0.5,
    "motion": "auto",
    "max_zoom": 1.05,
    "supersample": 3,
    "min_photo_width": 720,
    "safe": {"top": 340, "bottom": 660, "left": 80, "right": 80},
    "banner": {"enabled": True, "font_size": 64, "y": None, "pad": 24,
               "text_color": "white", "box_color": "0xB00020", "box_opacity": 0.92},
    "subtitles": {"enabled": False, "font_size": 38, "max_chars": 24,
                  "text_color": "white", "box_color": "black", "box_opacity": 0.45},
    # Анимированная графика (слово IGAS 21.12.2026): БЕЗ субтитров.
    # На новость можно задать: label, metric_value, metric_label, metric_suffix, progress (0..1).
    "graphics": {"enabled": True, "numbered_plates": True, "counters": True,
                 "progress_bars": True, "hud": True, "flash_blur": True,
                 "sfx": True, "accent": "0x00E676", "accent2": "0xFFD600",
                 "plate_y": 1320, "counter_y": 1420, "progress_y": 1580},
    "audio": {"voice_lufs": -16.0, "true_peak": -3.0, "music_rel_db": -22.0,
              "music_enabled": True,
              "duck": True, "duck_threshold": 0.03, "duck_ratio": 4.0,
              "duck_attack": 20, "duck_release": 400,
              "music_fade_in": 1.0, "music_fade_out": 1.5, "aac_bitrate": "192k"},
    "tts": {"enabled": False, "mode": "single", "force": False, "gap": 0.25},
    "timing": {"use_whisper": True},
    "critic": {"enabled": False, "block_on_fail": False},
    "upscale": {"enabled": False, "min_crop_width": 720},
    "publish": {"enabled": False, "caption": ""},
    "helpers": {"timeout_sec": 300, "upscale_timeout_sec": 2400,
                "tts": [], "whisper": [], "critic": [], "host": [], "buffer": []},
    "news": [],
}


class MontageError(Exception):
    """Ожидаемая ошибка с понятным сообщением (без трейсбека)."""


class ListHandler(logging.Handler):
    """Собирает все сообщения для итогового отчёта."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.items = []

    def emit(self, record):
        self.items.append(f"[{record.levelname}] {record.getMessage()}")


# ───────────────────────── базовые утилиты ─────────────────────────

def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out
def run(cmd, what, cwd=None, timeout=None):
    """Запускает внешнюю команду. Возвращает stdout или бросает MontageError."""
    cmd = [str(c) for c in cmd]
    log.debug("$ %s", " ".join(shlex.quote(c) for c in cmd))
    try:
        p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout)
    except FileNotFoundError:
        raise MontageError(f"{what}: команда не найдена: {cmd[0]}")
    except PermissionError:
        raise MontageError(f"{what}: нет прав на запуск {cmd[0]}")
    except subprocess.TimeoutExpired:
        raise MontageError(f"{what}: превышен таймаут {timeout} c")
    except OSError as e:
        raise MontageError(f"{what}: не удалось запустить {cmd[0]}: {e}")
    err = p.stderr.decode("utf-8", "replace")
    if p.returncode != 0:
        tail = "\n".join(err.strip().splitlines()[-10:]) or "(stderr пуст)"
        raise MontageError(f"{what}: код возврата {p.returncode}\n{tail}")
    return p.stdout.decode("utf-8", "replace")


def parse_bitrate(s):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmM]?)\s*", str(s))
    if not m:
        raise MontageError(f"Непонятный битрейт: {s!r} (пример: \"10M\")")
    return int(float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6}[m.group(2).lower()])


def probe_duration(path, what):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", path], f"ffprobe ({what})")
    try:
        d = float(out.strip().splitlines()[0])
    except (ValueError, IndexError):
        raise MontageError(f"Не удалось определить длительность ({what}): {path}")
    if not d > 0:
        raise MontageError(f"Нулевая длительность ({what}): {path}")
    return d


def probe_image(path):
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
               "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
              f"ffprobe ({os.path.basename(str(path))})")
    m = re.match(r"(\d+)x(\d+)", out.strip())
    if not m or int(m.group(1)) < 2 or int(m.group(2)) < 2:
        raise MontageError(f"Файл не читается как изображение: {path}")
    return int(m.group(1)), int(m.group(2))


def preflight():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise MontageError(f"Не найден {tool}. Установите: sudo apt-get install -y ffmpeg")
    filters = run(["ffmpeg", "-hide_banner", "-filters"], "проверка ffmpeg")
    need = ["zoompan", "xfade", "drawtext", "loudnorm", "sidechaincompress", "amix",
            "alimiter", "ebur128", "volumedetect", "hstack"]
    missing = [f for f in need if not re.search(r"^\s*\S+\s+%s\s" % f, filters, re.M)]
    if missing:
        raise MontageError("В этой сборке ffmpeg нет фильтров: " + ", ".join(missing) +
                           ". Нужен ffmpeg 4.4+ из репозитория дистрибутива (с libfreetype).")
    encoders = run(["ffmpeg", "-hide_banner", "-encoders"], "проверка кодеков")
    if "libx264" not in encoders:
        raise MontageError("В этой сборке ffmpeg нет кодека libx264.")
    amix_help = run(["ffmpeg", "-hide_banner", "-h", "filter=amix"], "проверка amix")
    return {"amix_normalize": "normalize" in amix_help}
def find_font(cfg_font):
    if cfg_font:
        if not os.path.isfile(cfg_font):
            raise MontageError(f"Шрифт из конфига не найден: {cfg_font}")
        return cfg_font
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    if shutil.which("fc-match"):
        try:
            out = run(["fc-match", "-f", "%{file}", "DejaVu Sans:bold"], "fc-match").strip()
            if out and os.path.isfile(out):
                return out
        except MontageError:
            pass
    raise MontageError("Не найден шрифт с кириллицей. Установите: sudo apt-get install -y "
                       "fonts-dejavu-core — или укажите путь в поле font.")


# ───────────────────────── конфиг ─────────────────────────

def load_config(path):
    p = Path(path)
    if not p.is_file():
        raise MontageError(f"Конфиг не найден: {path}")
    try:
        user = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise MontageError(f"Конфиг не является корректным JSON (строка {e.lineno}, "
                           f"столбец {e.colno}): {e.msg}")
    except UnicodeDecodeError:
        raise MontageError("Конфиг должен быть в кодировке UTF-8")
    if not isinstance(user, dict):
        raise MontageError("Конфиг должен быть JSON-объектом { ... }")
    cfg = deep_merge(DEFAULTS, user)
    base = p.resolve().parent

    def rp(v):
        return str((base / str(v)).resolve()) if v else None

    for key in ("output", "work_dir", "voice", "music", "font"):
        cfg[key] = rp(cfg.get(key))
    if not cfg["output"] or not cfg["output"].lower().endswith(".mp4"):
        raise MontageError("Поле output должно быть путём к файлу .mp4")
    if cfg["fps"] not in (25, 30):
        raise MontageError("fps должен быть 25 или 30")
    br = parse_bitrate(cfg["video_bitrate"])
    if not 8e6 <= br <= 12e6:
        log.warning("video_bitrate=%s вне диапазона 8–12 Мбит/с", cfg["video_bitrate"])
    if str(cfg["motion"]).lower() not in MOTIONS:
        raise MontageError(f"motion: допустимо {', '.join(MOTIONS)}")
    try:
        cfg["crossfade"] = min(max(float(cfg["crossfade"]), 0.0), 1.0)
        cfg["supersample"] = min(max(int(cfg["supersample"]), 1), 4)
        cfg["max_zoom"] = float(cfg["max_zoom"])
    except (TypeError, ValueError):
        raise MontageError("crossfade, supersample и max_zoom должны быть числами")
    if cfg["crossfade"] and not 0.3 <= cfg["crossfade"] <= 0.5:
        log.warning("crossfade=%.2f c вне рекомендованных 0.3–0.5 c", cfg["crossfade"])
    if cfg["max_zoom"] > 1.05:
        log.warning("max_zoom=%.3f больше 1.05 — ограничиваю до 1.05", cfg["max_zoom"])
    cfg["max_zoom"] = min(max(cfg["max_zoom"], 1.0), 1.05)
    if cfg["tts"]["mode"] not in ("single", "per_news"):
        raise MontageError("tts.mode: допустимо single или per_news")
    news = cfg["news"]
    if not isinstance(news, list) or not news:
        raise MontageError("В конфиге нет новостей (поле news)")
    if len(news) > 5:
        raise MontageError(f"В выпуске {len(news)} новостей, максимум 5")
    for i, item in enumerate(news, 1):
        if not isinstance(item, dict):
            raise MontageError(f"Новость {i}: ожидается объект {{...}}")
        item["text"] = str(item.get("text") or "").strip()
        imgs = item.get("image")
        if isinstance(imgs, str):
            imgs = [imgs]
        if not isinstance(imgs, list) or not imgs:
            raise MontageError(f"Новость {i}: не указан путь к фото (поле image)")
        found = []
        for img in imgs:
            ip = rp(img)
            if ip and os.path.isfile(ip):
                found.append(ip)
            else:
                log.warning("Новость %d: файл фото не найден: %s", i, ip)
        if not found:
            raise MontageError(f"Новость {i}: ни один файл фото не найден")
        item["images"] = found
        for k in ("start", "end", "focus_x", "focus_y"):
            if item.get(k) is None:
                item.pop(k, None)
                continue
            try:
                item[k] = float(item[k])
            except (TypeError, ValueError):
                raise MontageError(f"Новость {i}: поле {k} должно быть числом")
        if ("start" in item) != ("end" in item):
            raise MontageError(f"Новость {i}: укажите и start, и end — либо ни одного")
        for k in ("focus_x", "focus_y"):
            if k in item and not 0.0 <= item[k] <= 1.0:
                raise MontageError(f"Новость {i}: {k} должен быть от 0 до 1")
        if item.get("motion") and str(item["motion"]).lower() not in MOTIONS:
            raise MontageError(f"Новость {i}: motion — допустимо {', '.join(MOTIONS)}")
    return cfg


# ───────────────────────── helper-скрипты (внешние API) ─────────────────────────

def run_helper(cfg, name, subst, out_file=None, require=True, timeout=None):
    """Пробует варианты команды helper-а по очереди (fallback). Возвращает stdout или None."""
    variants = cfg["helpers"].get(name) or []
    if variants and all(isinstance(x, str) for x in variants):
        variants = [variants]
    if not variants:
        log.warning("Helper «%s» не настроен (config.helpers.%s) — шаг пропущен", name, name)
        return None
    timeout = timeout or cfg["helpers"].get("timeout_sec", 300)
    total = len(variants)
    for n, tpl in enumerate(variants, 1):
        if not isinstance(tpl, list) or not tpl:
            log.warning("Helper «%s»: вариант %d задан неверно (нужен список аргументов)", name, n)
            continue
        cmd = []
        for part in tpl:
            part = str(part)
            for k, v in subst.items():
                part = part.replace("{%s}" % k, str(v))
            cmd.append(part)
        if out_file and os.path.exists(str(out_file)):
            os.remove(str(out_file))
        t0 = time.time()
        try:
            out = run(cmd, f"helper {name} [{n}/{total}]", timeout=timeout)
            if out_file and require and (not os.path.isfile(str(out_file))
                                         or os.path.getsize(str(out_file)) == 0):
                raise MontageError(f"helper {name} [{n}/{total}]: завершился без ошибки, "
                                   f"но не создал файл {out_file}")
            log.info("Helper «%s»: вариант %d/%d отработал за %.1f c", name, n, total,
                     time.time() - t0)
            return out
        except MontageError as e:
            log.warning("%s", e)
            if n < total:
                log.warning("Helper «%s»: пробую запасной вариант %d/%d", name, n + 1, total)
    log.error("Helper «%s»: все варианты (%d) завершились ошибкой", name, total)
    return None
def run_critic(cfg, work):
    lines = [cfg.get("title") or ""] + [f"{i}. {n['text']}" for i, n in enumerate(cfg["news"], 1)]
    tf = work / "script.txt"
    tf.write_text("\n".join(lines), encoding="utf-8")
    outf = work / "critic.json"
    res = run_helper(cfg, "critic", {"text_file": tf, "out": outf}, out_file=outf, require=False)
    if res is None:
        log.warning("Критика сценария не выполнена — продолжаю без неё")
        return
    raw = res
    if outf.is_file() and outf.stat().st_size:
        raw = outf.read_text(encoding="utf-8", errors="replace")
    raw = raw.strip()
    verdict, issues = "", []
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            verdict = str(data.get("verdict") or "").lower()
            issues = data.get("issues") or []
            if isinstance(issues, str):
                issues = [issues]
    except ValueError:
        issues = [raw[:1500]] if raw else []
    log.info("Критика сценария: вердикт «%s», замечаний: %d", verdict or "не указан", len(issues))
    for it in issues:
        log.info("  • %s", it)
    if verdict in ("block", "fail", "reject") and cfg["critic"]["block_on_fail"]:
        raise MontageError("Критик сценария заблокировал выпуск (critic.block_on_fail=true). "
                           "Исправьте текст или запустите с --skip-critic.")


def tts_single(cfg, work, texts):
    tf = work / "tts_script.txt"
    tf.write_text("\n\n".join(texts), encoding="utf-8")
    tmp = work / "tts_full.wav"
    if run_helper(cfg, "tts", {"text_file": tf, "out": tmp}, out_file=tmp) is None:
        return False
    try:
        probe_duration(str(tmp), "озвучка")
    except MontageError as e:
        log.error("Helper tts вернул нечитаемый звук: %s", e)
        return False
    os.makedirs(os.path.dirname(cfg["voice"]), exist_ok=True)
    shutil.copyfile(str(tmp), cfg["voice"])
    if any("start" in n for n in cfg["news"]):
        log.warning("Озвучка сгенерирована заново: start/end из JSON могут с ней не совпасть")
    return True


def tts_per_news(cfg, work, texts):
    gap = max(0.0, float(cfg["tts"]["gap"]))
    parts, durs = [], []
    for i, text in enumerate(texts, 1):
        tf = work / f"tts_{i}.txt"
        tf.write_text(text, encoding="utf-8")
        wav = work / f"tts_{i}.wav"
        if run_helper(cfg, "tts", {"text_file": tf, "out": wav}, out_file=wav) is None:
            return False
        try:
            durs.append(probe_duration(str(wav), f"озвучка новости {i}"))
        except MontageError as e:
            log.error("Helper tts вернул нечитаемый звук: %s", e)
            return False
        parts.append(str(wav))
    n = len(parts)
    cmd = FF + ["-loglevel", "error"]
    for p in parts:
        cmd += ["-i", p]
    fc = []
    for i in range(n):
        pad = f",apad=pad_dur={gap:.3f}" if (gap > 0 and i < n - 1) else ""
        fc.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=s16:channel_layouts=mono{pad}[a{i}]")
    fc.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[out]")
    tmp = work / "tts_joined.wav"
    cmd += ["-filter_complex", ";".join(fc), "-map", "[out]", "-c:a", "pcm_s16le", str(tmp)]
    try:
        run(cmd, "склейка озвучки")
    except MontageError as e:
        log.error("%s", e)
        return False
    os.makedirs(os.path.dirname(cfg["voice"]), exist_ok=True)
    shutil.copyfile(str(tmp), cfg["voice"])
    t = 0.0
    for i, d in enumerate(durs):
        cfg["news"][i]["start"] = round(t, 3)
        cfg["news"][i]["end"] = round(t + d, 3)
        t += d + (gap if i < n - 1 else 0.0)
    cfg["_timing_source"] = "озвучка по одной новости (точные границы)"
    return True
def ensure_voice(cfg, work):
    voice, tts = cfg["voice"], cfg["tts"]
    exists = bool(voice) and os.path.isfile(voice)
    if exists and not (tts["enabled"] and tts["force"]):
        return
    if not tts["enabled"]:
        raise MontageError(f"Файл голоса не найден: {voice}. Положите WAV или включите "
                           "tts.enabled и настройте helpers.tts")
    if not voice:
        raise MontageError("Не указан путь voice — некуда сохранить озвучку")
    texts = [n["text"] for n in cfg["news"]]
    if not all(texts):
        raise MontageError("Для озвучки у каждой новости должен быть заполнен text")
    ok = False
    if tts["mode"] == "per_news":
        ok = tts_per_news(cfg, work, texts)
        if not ok:
            log.warning("Озвучка по одной новости не удалась — пробую одним куском")
    if not ok:
        ok = tts_single(cfg, work, texts)
    if ok:
        log.info("Озвучка сохранена: %s", voice)
        return
    if exists:
        log.warning("Новая озвучка не получена — использую существующий файл %s", voice)
        return
    raise MontageError("Озвучка не получена: все варианты helper-а tts завершились ошибкой "
                       "(подробности выше в логе)")


# ───────────────────────── тайминги ─────────────────────────

def parse_words(path):
    """Читает JSON от helper-а whisper; возвращает список (start, end, word)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    words = data.get("words") if isinstance(data, dict) else None
    if not words and isinstance(data, dict):
        parts = []
        for seg in data.get("segments") or []:
            parts.extend(seg.get("words") or [])
        words = parts
    out = []
    for w in words or []:
        if not isinstance(w, dict):
            continue
        s, e = w.get("start"), w.get("end")
        t = w.get("word") or w.get("text") or ""
        try:
            s, e = float(s), float(e)
        except (TypeError, ValueError):
            continue
        if t.strip() and e >= s:
            out.append((s, e, str(t).strip()))
    return out


def align_to_whisper(cfg, work, total):
    """Использует ТОЛЬКО словесные тайминги Groq Whisper (как ориентир), не его текст."""
    if not cfg["timing"].get("use_whisper", True):
        return False
    out = work / "whisper.json"
    res = run_helper(cfg, "whisper", {"audio": cfg["voice"], "out": out, "out2": work / "w.vtt"},
                     out_file=out, require=False)
    words = parse_words(out) if out.is_file() else []
    if not words and res:
        try:
            words = parse_words_text(res)
        except Exception:
            words = []
    if len(words) < 3:
        log.warning("Whisper: словесных таймингов не получил — границы считаю по длине текста")
        return False
    scale = total / max(words[-1][1], 1e-3)
    if abs(scale - 1) > 0.05:
        log.warning("Whisper: длительность голоса и тайминги расходятся в %.2f раза — масштабирую",
                    scale)
    words = [(s * scale, e * scale, t) for s, e, t in words]

    def norm(x):
        return re.sub(r"[^\w]+", "", x.lower().replace("ё", "е"))

    full = norm(" ".join(w[2] for w in words))
    if not full:
        return False
    news = cfg["news"]
    needs_bounds = any("start" not in n for n in news)
    if not needs_bounds:
        start_cursor = next(i for i, n in enumerate(news) if "start" not in n) if False else 0
    # префиксные длины текстов (в символах после нормализации)
    prefixes, acc = [0], 0
    for n in news:
        acc += max(len(norm(n["text"])), 1)
        prefixes.append(acc)
    total_chars = prefixes[-1]
    def pos_to_time(pos_chars):
            """Позиция в символах текста -> время в аудио по словесной шкале."""
            pos = max(0, min(pos_chars, total_chars))
            frac = pos / total_chars
            target = frac * sum(len(norm(w[2])) for w in words)
            run_sum = 0.0
            for s, e, t in words:
                L = len(norm(t)) or 1
                if run_sum + L >= target:
                    return min(e, total)
                run_sum += L
            return total

    starts = []
    for i, n in enumerate(news):
        if "start" in n:
            starts.append((n["start"], n["end"], "json"))
            continue
        a = pos_to_time(prefixes[i])
        b = pos_to_time(prefixes[i + 1])
        starts.append((a, b, "whisper"))

    # соседние границы: конец предыдущей = начало следующей (без дыр и наложений)
    segs = []
    for i, (a, b, src) in enumerate(starts):
        a = max(a, segs[-1][1] if segs else 0.0)
        segs.append([a, b, src])
    for i in range(len(segs) - 1):
        segs[i][1] = max(segs[i][1], segs[i + 1][0])
    segs[-1][1] = total
    for i, (a, b, src) in enumerate(segs):
        cfg["news"][i]["start"] = round(a, 3)
        cfg["news"][i]["end"] = round(b, 3)
        cfg["news"][i]["_src"] = src
    cfg["_timing_source"] = "Whisper (словесные тайминги) + длина текста"
    return True


def parse_words_text(res):
    m = re.findall(r"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s+([^\s|]+)", res)
    return [(float(a), float(b), c) for a, b, c in m]


def compute_timings(cfg, work, total):
    news = cfg["news"]
    if any("start" in n for n in news) and not any("start" not in n for n in news):
        cfg["_timing_source"] = "JSON (start/end)"
    elif not hasattr(cfg, "_timing_already") and align_to_whisper(cfg, work, total):
        pass
    else:
        if not any("start" in n for n in news):
            log.warning("Таймингов нет — делю голос (%.1f c) пропорционально длине текстов",
                        total)
            lens = [max(len(n["text"].strip()), 1) for n in news]
            s = sum(lens)
            t = 0.0
            for i, L in enumerate(lens):
                d = total * L / s
                news[i]["start"] = round(t, 3)
                t += d
                news[i]["end"] = round(t, 3)
            news[-1]["end"] = round(total, 3)
            cfg["_timing_source"] = "пропорционально длине текста"
    # валидация и подрезка под длительность голоса
    prev_end = 0.0
    for i, n in enumerate(news, 1):
        n["start"] = max(0.0, min(float(n["start"]), total))
        n["end"] = max(0.0, min(float(n["end"]), total))
        if n["end"] - n["start"] < 0.4:
            raise MontageError(f"Новость {i}: сегмент короче 0.4 c ({n['start']}–{n['end']}). "
                               "Проверьте тайминги.")
        if n["start"] < prev_end - 0.05:
            log.warning("Новость %d: start=%.2f перекрывает предыдущую (%.2f) — сдвигаю",
                        i, n["start"], prev_end)
            n["start"] = prev_end
        prev_end = n["end"]
    if news[-1]["end"] < total - 0.2:
        log.warning("Последний сегмент кончается на %.2f c, голос — %.2f c: продлеваю последний",
                    news[-1]["end"], total)
        news[-1]["end"] = round(total, 3)
    total_v = news[-1]["end"]
    log.info("Тайминги (%s):", cfg["_timing_source"])
    for i, n in enumerate(news, 1):
        log.info("  %d. %6.2f – %6.2f c (%.2f c)", i, n["start"], n["end"], n["end"] - n["start"])
    return total_v


# ───────────────────────── фото: анализ и кадрирование ─────────────────────────
def analyze_image(path, min_w):
    """Размер, ориентация, предупреждения."""
    iw, ih = probe_image(path)
    orient = "вертикальное" if ih > iw else ("горизонтальное" if iw > ih else "квадратное")
    name = os.path.basename(path)
    if max(iw, ih) < 720:
        log.warning("Фото %s: %dx%d — меньше 720 px по большей стороне, качество будет низким",
                    name, iw, ih)
    if iw < 720 and ih < iw:
        log.warning("Фото %s: ширина %d px < 720", name, iw)
    # высота при заполнении 9:16 из ширины
    need_h = iw * H / W
    if ih < need_h * 0.80:
        log.warning("Фото %s: %dx%d (%.2f:1, %s) — для вертикали придётся сильно резать по "
                    "бокам; после кропа высота %.0f px", name, iw, ih, iw / ih, orient, ih)
    if iw / ih > 2.2:
        log.warning("Фото %s: очень широкое (%.2f:1) — вертикальный кроп потеряет большую часть "
                    "кадра, центр объекта может не найтись", name, iw / ih)
    if iw / ih < 0.4:
        log.warning("Фото %s: очень узкое (%.2f:1) — при заполнении кадра придётся резать сверху "
                    "и снизу, композиция может пострадать", name, iw / ih)
    return {"path": path, "w": iw, "h": ih, "ratio": iw / ih, "orient": orient}


def crop_rect(iw, ih):
    """Максимальный кроп 9:16 из картинки (без искажения пропорций)."""
    if iw / ih > AR:
        ch = ih
        cw = int(round(ih * AR)) & ~1
    else:
        cw = iw & ~1
        ch = int(round(iw / AR)) & ~1
    cw = min(cw, iw) & ~1
    ch = min(ch, ih) & ~1
    return cw, ch


def subject_center(path, iw, ih, cw, ch):
    """Ищет центр объекта: градиентная энергия в уменьшенном кадре, взвешенная гауссом
    по горизонтали (приоритет центру). Возвращает (px, py) в пикселях исходника."""
    aw = 160
    ah = max(2, int(round(aw * ih / iw)))
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1",
           "-vf", f"scale={aw}:{ah}:flags=area,format=gray",
           "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return iw / 2, ih / 2
    px = p.stdout
    if p.returncode != 0 or len(px) != aw * ah:
        return iw / 2, ih / 2
    col = [0.0] * aw
    row = [0.0] * ah
    for y in range(ah):
        base = y * aw
        for x in range(aw):
            i = base + x
            v = px[i]
            if x + 1 < aw:
                col[x] += abs(v - px[i + 1])
            if y + 1 < ah:
                row[y] += abs(v - px[i + aw])
    sigma = aw * 0.30
    for x in range(aw):
        d = (x - aw / 2) / sigma
        col[x] *= math.exp(-0.5 * d * d)
    # окно по ширине кропа (в аналитических пикселях)
    win = max(2, min(aw, int(round(aw * cw / iw))))
    def best_window(profile, n, win):
        s = sum(profile[:win])
        best, best_i = s, 0
        for i in range(1, n - win + 1):
            s += profile[i + win - 1] - profile[i - 1]
            if s > best:
                best, best_i = s, i
        return best_i + win / 2
    cx_a = best_window(col, aw, win)
    win_y = max(2, min(ah, int(round(ah * ch / ih))))
    cy_a = best_window(row, ah, win_y)
    return cx_a * iw / aw, cy_a * ih / ah


def build_segment(cfg, work, idx, n, info, seg_plan, font, font_size_banner, font_size_sub):
    """Рендер одного сегмента (одного фото) в 1080x1920 mp4."""
    iw, ih = info["w"], info["h"]
    cw, ch = crop_rect(iw, ih)
    ss = cfg["supersample"]
    outw, outh = W * ss, H * ss

    fx = n.get("focus_x")
    fy = n.get("focus_y")
    if fx is None or fy is None:
        ax, ay = subject_center(info["path"], iw, ih, cw, ch)
        if fx is None:
            fx = ax / cw if False else (ax - 0) / iw
        if fy is None:
            fy = ay / ih
    fx = min(max(fx, 0.0), 1.0)
    fy = min(max(fy, 0.0), 1.0)
    base_w = max(outw, int(math.ceil(outh * iw / ih)))
    base_h = max(outh, int(math.ceil(outw * ih / iw)))
    # масштабируем исходник до (base_w, base_h)
    scale_w = base_w
    scale_h = int(round(base_w * ih / iw)) & ~1
    if scale_h < outh:
        scale_h = int(math.ceil(outh / 2.0)) * 2
        scale_w = int(math.ceil(scale_h * iw / ih / 2.0)) * 2
    step = 2
    max_x = max(0, scale_w - outw)
    max_y = max(0, scale_h - outh)
    cx0 = int(round((scale_w * fx - outw / 2) / step)) * step
    cy0 = int(round((scale_h * fy - outh / 2) / step)) * step
    cx0 = min(max(cx0, 0), max_x) // step * step
    cy0 = min(max(cy0, 0), max_y) // step * step

    motion = (n.get("motion") or cfg["motion"] or "auto").lower()
    if motion == "auto":
        motion = "zoom_in"
    zmax = cfg["max_zoom"]
    nf = max(1, int(round(seg_plan["dur"] * cfg["fps"])))

    def expr_for(tag, N):
        L = f"{N}/({N}-1)" if N > 1 else "1"
        if tag == "none" or zmax <= 1.001:
            return "1", f"'clip({cx0}-iw/2.5,0,{max_x})'", f"'clip({cy0}-ih/2.5,0,{max_y})'"
        if tag == "zoom_in":
            z = f"'min({zmax},1+({zmax}-1)*on/{L})'"
        elif tag == "zoom_out":
            z = f"'max(1.0,{zmax}-({zmax}-1)*on/{L})'"
        else:
            z = f"'{zmax}'"
        zf = "max(1.0,zoom)"
        if tag == "pan_left":
            return z, f"'clip(({max_x})-({max_x})*on/{L},0,{max_x})'", f"'clip({cy0}-ih/2.5,0,{max_y})'"
        if tag == "pan_right":
            return z, f"'clip(({max_x})*on/{L},0,{max_x})'", f"'clip({cy0}-ih/2.5,0,{max_y})'"
        if tag == "pan_up":
            return z, f"'clip({cx0}-iw/2.5,0,{max_x})'", f"'clip(({max_y})-({max_y})*on/{L},0,{max_y})'"
        if tag == "pan_down":
            return z, f"'clip({cx0}-iw/2.5,0,{max_x})'", f"'clip(({max_y})*on/{L},0,{max_y})'"
        # zoom_*
        zq = z
        return (zq,
                f"'clip({cx0}-iw/2.5 - iw/(2*{zf}) + iw/{zf}*({fx})-out_w/2, 0, {max_x})'" if False else
                f"'max(0,min(iw-iw/{zf},{cx0}-ih/2.5 + 0))'",
                f"'max(0,min(ih-ih/{zf},{cy0}-ih/2.5))'")

    # Проще и надёжнее: при зуме центрируем на найденном объекте, при панорамах — линейно.
    if motion.startswith("zoom") or motion == "none":
        if zmax <= 1.001 or motion == "none":
            zexpr = "1"
        elif motion == "zoom_in":
            zexpr = f"'min({zmax},1+({zmax}-1)*on/{nf if nf > 1 else 1}*{nf if nf>1 else 1}/max(1,{nf-1}))'"
        else:
            zexpr = f"'max(1,{zmax}-({zmax}-1)*on/max(1,{nf-1}))'"
        target_cx = min(max(cx0 + outw / 2, outw / 2), scale_w - outw / 2) if scale_w >= outw else scale_w / 2
        target_cy = min(max(cy0 + outh / 2, outh / 2), scale_h - outh / 2) if scale_h >= outh else scale_h / 2
        xexpr = f"'max(0,min(iw-iw/zoom,({target_cx:.1f})-iw/(2*zoom)))'"
        yexpr = f"'max(0,min(ih-ih/zoom,({target_cy:.1f})-ih/(2*zoom)))'"
    elif motion == "pan_left":
        zexpr = f"'{zmax}'"
        xexpr = f"'max(0,min(iw-iw/zoom,({max_x})-({max_x})*on/max(1,{nf-1})))'"
        yexpr = f"'max(0,min(ih-ih/zoom,({max_y:g})*0+({scale_h-outh})*0+({cy0})))'" if False else \
                f"'max(0,min(ih-ih/zoom,({cy0})))'"
        xexpr = f"'max(0,min(iw-iw/zoom, iw*{max_x and 1 or 0} + ({max_x})*(1-on/max(1,{nf-1}))))'"
    elif motion == "pan_right":
        zexpr = f"'{zmax}'"
        yexpr = f"'max(0,min(ih-ih/zoom,({cy0})))'"
        xexpr = f"'max(0,min(iw-iw/zoom, ({max_x})*on/max(1,{nf-1})))'"
    elif motion == "pan_up":
        zexpr = f"'{zmax}'"
        xexpr = f"'max(0,min(iw-iw/zoom,({cx0})))'"
        yexpr = f"'max(0,min(ih-ih/zoom, ({max_y})*(1-on/max(1,{nf-1}))))'"
    else:  # pan_down
        zexpr = f"'{zmax}'"
        xexpr = f"'max(0,min(iw-iw/zoom,({cx0})))'"
        yexpr = f"'max(0,min(ih-ih/zoom, ({max_y})*on/max(1,{nf-1})))'"
# перенос осей zoompan (iw/ih там — размер входа zoompan = масштабированное фото)
    # IGAS 20.12.2026: NEVER stretch, NEVER crop-fill, NEVER shake/zoompan.
    # Fit whole image inside 1080x1920 preserving aspect; horizontal gets
    # blurred background pad top/bottom (vertical: sides). Static frame.
    vf = (
        f"split=2[bg][fg];"
        f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={W}:{H},boxblur=40:5,eq=brightness=-0.08[bg2];"
        f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fg2];"
        f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p,"
        f"trim=end_frame={nf},setpts=PTS-STARTPTS"
    )
    out = work / f"seg{idx}.mp4"
    cmd = FF + ["-loglevel", "error", "-loop", "1", "-framerate", str(cfg["fps"]),
                "-i", info["path"], "-vf", vf, "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-pix_fmt", "yuv420p", "-r", str(cfg["fps"]), "-t", f"{seg_plan['dur']:.3f}",
                str(out)]
    run(cmd, f"рендер сегмента {idx}")
    return out


def plan_segment_durations(news, total_v, fps):
    """Длительности фото-сегментов: сегмент = (начало, конец) новости, разбитый на фото.
    Возвращает список планов для каждого фото."""
    plans = []
    k = 0
    for ni, n in enumerate(news):
        a, b = n["start"], n["end"]
        imgs = n["images"]
        m = len(imgs)
        dur = b - a
        per = dur / m
        for j, img in enumerate(imgs):
            k += 1
            plans.append({"idx": k, "news": ni + 1, "img": img,
                          "start": a + per * j, "end": a + per * (j + 1), "dur": per,
                          "motion": n.get("motion"), "focus_x": n.get("focus_x"),
                          "focus_y": n.get("focus_y"), "text": n.get("text", ""),
                          "label": n.get("label", ""), "metric_value": n.get("metric_value"),
                          "metric_label": n.get("metric_label", ""),
                          "metric_suffix": n.get("metric_suffix", ""),
                          "progress": n.get("progress")})
    return plans


def build_captions(cfg, plans, font, font_size):
    """Фразы для опциональных субтитров (2/3 высоты) из текстов новостей и длительности сегмента."""
    sub = cfg["subtitles"]
    if not sub.get("enabled"):
        return []
    caps = []
    for p in plans:
        text = p["text"].strip()
        if not text:
            continue
        words = text.split()
        # группируем по max_chars
        chunks, cur = [], ""
        for w in words:
            cand = (cur + " " + w).strip()
            if len(cand) <= sub["max_chars"]:
                cur = cand
            else:
                if cur:
                    chunks.append(cur)
                cur = w
        if cur:
            chunks.append(cur)
        if not chunks:
            continue
        dur = p["dur"] / len(chunks)
        t = p["start"]
        for c in chunks:
            caps.append({"text": c, "start": t, "end": t + dur})
            t += dur
    return caps


# ───────────────────────── сборка видео ─────────────────────────

def build_video(cfg, work, plans, total_v, voice_dur, font):
    fps = cfg["fps"]
    xf = cfg["crossfade"]
    D = total_v
    outs = []
    for p in plans:
        info = {"path": p["img"]}
        info.update(analyze_image(p["img"], cfg["min_photo_width"]))
        p["info"] = info
        outs.append(build_segment(cfg, work, p["idx"], p, info, p, font,
                                   int(cfg["banner"]["font_size"]),
                                   int(cfg["subtitles"]["font_size"])))

    # посчитаем смещения xfade
    total_n = len(outs)
    eff = xf if total_n > 1 else 0.0
    # сегменты имеют длительности p["dur"]; суммарное видео = sum(dur) - (n-1)*xf
    # но нужно точно совпасть с 😧 растянем/сожмём пропорционально
    dur_blocks = [p["dur"] for p in plans]
    covered = sum(dur_blocks) - (total_n - 1) * eff
    scale = D / covered if covered > 0 else 1.0
    if abs(scale - 1) > 0.002:
        for p in plans:
            p["dur"] *= scale
        # перерисуем (пересчёт длительностей)
        for i, p in enumerate(plans):
            p["dur"] = p["dur"]
    return outs
def measure_voice_loudnorm(voice, audio):
    """Первый проход loudnorm: измеряем голос, чтобы второй был линейным
    (один gain, без динамического качания/искажения, жалоба IGAS 20.12.2026)."""
    try:
        out = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", voice, "-map", "a:0",
                   "-af", (f"aresample=48000:resampler=soxr:precision=28,"
                           f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                           f"loudnorm=I={audio['voice_lufs']}:TP={audio['true_peak']}:LRA=11:print_format=json"),
                   "-f", "null", "-"], "измерение громкости голоса")
        m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", out, re.S)
        if not m:
            return ""
        d = json.loads(m.group(0))
        return (f":measured_I={d['input_i']}:measured_LRA={d['input_lra']}"
                f":measured_TP={d['input_tp']}:measured_thresh={d['input_thresh']}"
                f":offset={d['target_offset']}:linear=true")
    except Exception:
        return ""



# ───────────────── анимированная графика (без субтитров) ─────────────────

def _seg_starts(plans, xf):
    starts, acc = [], 0.0
    for i, pl in enumerate(plans):
        starts.append(acc)
        acc += pl["dur"] - (xf if i < len(plans) - 1 else 0.0)
    return starts


def build_graphics_filters(cfg, work, plans, font, xf):
    """Нумерованные плашки, счётчики, прогресс-бары, HUD, вспышки с блюром.
    Возвращает (flash_filters, overlay_filters). Субтитров здесь нет."""
    g = cfg.get("graphics") or {}
    if not g.get("enabled", True):
        return [], []
    starts = _seg_starts(plans, xf)
    accent = g.get("accent", "0x00E676")
    accent2 = g.get("accent2", "0xFFD600")
    flash, over = [], []
    # вспышка + блюр на переходах
    if g.get("flash_blur", True) and len(plans) > 1:
        terms = "+".join(
            f"0.38*exp(-((t-{t:.3f})/0.09)*((t-{t:.3f})/0.09))" for t in starts[1:])
        flash.append(f"eq=brightness='{terms}':eval=frame")
        en = "+".join(f"between(t,{t-0.13:.3f},{t+0.13:.3f})" for t in starts[1:])
        flash.append(f"gblur=sigma=14:enable='{en}'")
    gdir = work / "gfx"
    gdir.mkdir(exist_ok=True)
    total_news = max((pl.get("news", 1) for pl in plans), default=1)
    seen_news = set()
    for i, pl in enumerate(plans):
        st, en_t = starts[i], starts[i] + pl["dur"]
        en = f"between(t,{st:.3f},{en_t:.3f})"
        # нумерованная плашка раздела (один раз на новость), въезд слева
        if g.get("numbered_plates", True) and pl.get("news") not in seen_news:
            seen_news.add(pl.get("news"))
            label = (pl.get("label") or "").strip().upper()
            txt = f"{pl.get('news', i+1):02d} · {label}" if label else f"{pl.get('news', i+1):02d}"
            tf = gdir / f"plate{i}.txt"
            tf.write_text(txt, encoding="utf-8")
            # Слово IGAS 21.12.2026 21:28: плашка под видео, в нижней размытой зоне
            # кадра 1080x1920 (y≈1320), не на лице и над прогресс-баром/описанием TikTok.
            y = min(max(int(g.get("plate_y", 1320)), 1300), 1400)
            pfs = 54
            try:
                from PIL import ImageFont
                while pfs > 30 and ImageFont.truetype(str(font), pfs).getlength(txt) > 720:
                    pfs -= 2
            except Exception:
                pass
            over.append(
                f"drawtext=fontfile={font}:textfile={tf}:expansion=none:fontsize={pfs}:"
                f"fontcolor=white:x='if(lt(t-{st:.3f},0.35),-520+600*((t-{st:.3f})/0.35),80)':"
                f"y={y}:box=1:boxcolor=black@0.55:boxborderw=18:enable='{en}'")
            over.append(
                f"drawbox=x=80:y={y+92}:w='min(420,420*max(0,(t-{st:.3f})/0.5))':h=8:"
                f"color={accent}:t=fill:enable='{en}'")
        # анимированный счётчик метрики
        mv = pl.get("metric_value")
        if g.get("counters", True) and mv is not None:
            try:
                mv = float(mv)
            except (TypeError, ValueError):
                mv = None
            if mv is not None:
                cy = int(g.get("counter_y", 1420))
                suffix = str(pl.get("metric_suffix") or "").replace("%", "\\\\%")
                expr = f"min({mv:g},{mv:g}*max(0,min(1,(t-{st:.3f})/1.2)))"
                over.append(
                    f"drawtext=fontfile={font}:text='%{{eif\\:{expr}\\:d}}{suffix}':"
                    f"fontsize=118:fontcolor={accent2}:x=110:y={cy}:"
                    f"box=1:boxcolor=black@0.5:boxborderw=20:enable='{en}'")
                ml = (pl.get("metric_label") or "").strip().upper()
                if ml:
                    mf = gdir / f"metric{i}.txt"
                    mf.write_text(ml, encoding="utf-8")
                    over.append(
                        f"drawtext=fontfile={font}:textfile={mf}:expansion=none:fontsize=44:"
                        f"fontcolor=white:x=110:y={cy-72}:box=1:boxcolor=black@0.5:"
                        f"boxborderw=14:enable='{en}'")
        # прогресс-бар
        if g.get("progress_bars", True):
            prog = pl.get("progress")
            try:
                prog = float(prog) if prog is not None else pl.get("news", i+1) / total_news
            except (TypeError, ValueError):
                prog = pl.get("news", i+1) / total_news
            prog = min(max(prog, 0.0), 1.0)
            py = int(g.get("progress_y", 1580))
            over.append(f"drawbox=x=90:y={py}:w=900:h=18:color=white@0.28:t=fill:enable='{en}'")
            over.append(
                f"drawbox=x=90:y={py}:w='900*{prog:.3f}*min(1,max(0,(t-{st:.3f})/1.2))':"
                f"h=18:color={accent}:t=fill:enable='{en}'")
        # HUD-уголки + сканирующая линия
        if g.get("hud", True):
            for (cx, cy, dx, dy) in ((80, 560, 1, 1), (W-80, 560, -1, 1),
                                     (80, H-420, 1, -1), (W-80, H-420, -1, -1)):
                over.append(f"drawbox=x={cx if dx>0 else cx-90}:y={cy}:w=90:h=6:"
                            f"color={accent}@0.85:t=fill:enable='{en}'")
                over.append(f"drawbox=x={cx if dx>0 else cx-6}:y={cy if dy>0 else cy-90}:w=6:h=90:"
                            f"color={accent}@0.85:t=fill:enable='{en}'")
            over.append(
                f"drawbox=x='90+900*mod(t-{st:.3f},2.4)/2.4':y={int(g.get('progress_y',1580))-26}:"
                f"w=4:h=70:color={accent2}@0.8:t=fill:enable='{en}'")
    return flash, over


FREE_FX = Path(__file__).resolve().parent / "assets" / "free-fx"

def bundled_music():
    """Готовая бесплатная музыка Mixkit (лицензия в assets/free-fx/LICENSES.md)."""
    f = FREE_FX / "music-news-bass.mp3"
    return str(f) if f.is_file() else None

def make_sfx(cfg, work, plans, total_v, xf):
    """Whoosh на переходах + клики счётчика/плашки, синтезируются ffmpeg. None если выкл."""
    g = cfg.get("graphics") or {}
    if not g.get("enabled", True) or not g.get("sfx", True):
        return None
    starts = _seg_starts(plans, xf)
    whoosh_t = starts[1:]
    click_t = []
    for i, pl in enumerate(plans):
        click_t.append(starts[i] + 0.06)
        if pl.get("metric_value") is not None:
            click_t += [starts[i] + 0.2 * k for k in range(1, 6)]
    def pulse(times, width, amp):
        if not times:
            return "0"
        return "+".join(
            f"{amp}*exp(-((t-{t:.3f})/{width})*((t-{t:.3f})/{width}))" for t in times)
    out = work / "sfx.wav"
    # Готовые whoosh Mixkit (бесплатно, без атрибуции), по кругу на переходах;
    # клики счётчика синтезируются. Нет файлов — старый синтез whoosh.
    whoosh_files = [FREE_FX / f"whoosh{i}.mp3" for i in (1, 2, 3)]
    whoosh_files = [f for f in whoosh_files if f.is_file()]
    inputs = ["-f", "lavfi", "-i",
              f"sine=frequency=1600:duration={total_v:.3f}:sample_rate=48000"]
    parts = [f"[0:a]volume='{pulse(click_t,0.016,0.18)}':eval=frame,"
             f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[c]"]
    labels = ["[c]"]
    if whoosh_files and whoosh_t:
        for k, t in enumerate(whoosh_t):
            inputs += ["-i", str(whoosh_files[k % len(whoosh_files)])]
            delay = max(0, int((t - 0.25) * 1000))
            parts.append(
                f"[{k+1}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:0.9,asetpts=PTS-STARTPTS,volume=0.45,"
                f"afade=t=out:st=0.65:d=0.25,adelay={delay}|{delay}[w{k}]")
            labels.append(f"[w{k}]")
    elif whoosh_t:
        inputs = ["-f", "lavfi", "-i",
                  f"anoisesrc=color=pink:duration={total_v:.3f}:sample_rate=48000"] + inputs
        parts = [f"[0:a]bandpass=f=750:w=700,volume='{pulse(whoosh_t,0.13,0.55)}':eval=frame,"
                 f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[w]",
                 f"[1:a]volume='{pulse(click_t,0.016,0.18)}':eval=frame,"
                 f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[c]"]
        labels = ["[w]", "[c]"]
    parts.append("".join(labels) +
                 f"amix=inputs={len(labels)}:duration=longest:normalize=0,"
                 f"atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS[sfx]")
    run(FF + ["-loglevel", "error"] + inputs +
        ["-filter_complex", ";".join(parts), "-map", "[sfx]",
         "-t", f"{total_v:.3f}", str(out)], "whoosh Mixkit + клики")
    return out


def assemble(cfg, work, plans, total_v, font, amix_info, voice_dur):
    """Финальная сборка: xfade, плашка, субтитры, звук, кодирование."""
    fps = cfg["fps"]
    xf = cfg["crossfade"] if len(plans) > 1 else 0.0
    # 1) считаем реальные длительности сегментов, чтобы total = total_v
    raw_durs = [p["dur"] for p in plans]
    # перерисовываем сегменты под скорректированные длительности
    covered = sum(raw_durs) - (len(plans) - 1) * xf
    k = total_v / covered if covered > 0 else 1.0
    for p in plans:
        p["dur"] = p["dur"] * k
    # 2) рендер сегментов заново с точными длительностями
    seg_files = []
    for p in plans:
        seg_files.append(build_segment(cfg, work, p["idx"], p, p["info"], p, font,
                                       int(cfg["banner"]["font_size"]),
                                       int(cfg["subtitles"]["font_size"])))
    # 3) video filter graph: xfade + плашка + субтитры + fade
    n = len(seg_files)
    parts = []
    for i in range(n):
        parts.append(f"[{i}:v]fps={fps},settb=AVTB,format=yuv420p,setsar=1,setpts=PTS-STARTPTS[v{i}]")
    if n == 1:
        vcur = "v0"
    else:
        # смещения: накопленная длина после каждого xfade
        acc = 0.0
        prev = "v0"
        for i in range(1, n):
            acc += plans[i - 1]["dur"] - xf
            label = f"x{i}"
            parts.append(f"[{prev}][v{i}]xfade=transition=fade:duration={xf:.3f}:"
                         f"offset={acc:.3f}[{label}]")
            prev = label
        vcur = prev

    # overlay-плашка (drawtext) — по центру сверху в безопасной зоне
    overlay_filters = []
    banner = cfg["banner"]
    safe = cfg["safe"]
    title = (cfg.get("title") or "").strip()
    title_files = []
    if banner.get("enabled") and title:
        # Безопасная зона TikTok (слово IGAS 21.12.2026): верхняя плашка
        # верх подложки не выше y=300 px (ниже поиска TikTok, скрин 20:19), по бокам
        # минимум 80 px, текст целиком внутри, максимум 2 строки.
        # Ограничения жёсткие и перекрывают значения из конфига.
        pad = int(banner.get("pad", 24))
        max_text_w = int((W - 2 * 80 - 2 * pad) * 0.94)
        words = title.replace("\n", " ").split()
        fs = int(banner["font_size"])

        def text_width(s, size):
            try:
                from PIL import ImageFont
                return ImageFont.truetype(str(font), size).getlength(s)
            except Exception:
                return len(s) * size * 0.62

        def wrap2(size):
            lines, cur = [], ""
            for wd in words:
                cand = f"{cur} {wd}".strip()
                if cur and text_width(cand, size) > max_text_w:
                    lines.append(cur)
                    cur = wd
                else:
                    cur = cand
            if cur:
                lines.append(cur)
            return lines

        lines = wrap2(fs)
        while (len(lines) > 2 or max(text_width(l, fs) for l in lines) > max_text_w) and fs > 28:
            fs -= 2
            lines = wrap2(fs)
        title = "\n".join(lines[:2])
        tf = work / "title.txt"
        tf.write_text(title, encoding="utf-8")
        y = banner.get("y")
        if y is None:
            y = int(safe["top"])
        # y — верх текста; верх подложки (y - pad) не выше 300 px.
        y = max(int(y), 300 + pad)
        # контрастная плашка-подложка: рисуем box у drawtext
        eps = banner.get("box_opacity", 0.92)
        bc = banner.get("box_color", "0xB00020")
        overlay_filters.append(
            f"drawtext=fontfile={font}:textfile={tf}:expansion=none:"
            f"fontsize={fs}:fontcolor={banner.get('text_color','white')}:"
            f"x=(w-text_w)/2:y={y}:box=1:boxcolor={bc}@{eps}:boxborderw={banner.get('pad',24)}"
        )

    # субтитры (опционально) на уровне 2/3 высоты, по центру
    sub = cfg["subtitles"]
    caps = build_captions(cfg, plans, font, int(sub.get("font_size", 38)))
    if caps:
        cap_dir = work / "caps"
        cap_dir.mkdir(exist_ok=True)
        for j, c in enumerate(caps):
            cf = cap_dir / f"c{j}.txt"
            cf.write_text(c["text"], encoding="utf-8")
            y = int(H * float(sub.get("y_frac", 0.6667)))
            fs = int(sub.get("font_size", 38))
            tc = sub.get("text_color", "white")
            bc = sub.get("box_color", "black")
            eps = sub.get("box_opacity", 0.45)
            overlay_filters.append(
                f"drawtext=fontfile={font}:textfile={cf}:expansion=none:"
                f"fontsize={fs}:fontcolor={tc}:"
                f"x=(w-text_w)/2:y={y}:"
                f"enable='between(t,{c['start']:.3f},{c['end']:.3f})':"
                f"box=1:boxcolor={bc}@{eps}:boxborderw=10"
            )

    # анимированная графика (без субтитров): вспышки первыми, плашки/счётчики/HUD поверх
    _flash, _gfx = build_graphics_filters(cfg, work, plans, font, xf)
    overlay_filters = _flash + overlay_filters + _gfx

    # fade in/out
    overlay_filters.append(f"fade=t=in:st=0:d={cfg['fade_in']:.3f}")
    overlay_filters.append(f"fade=t=out:st={max(0.0, total_v - cfg['fade_out']):.3f}:"
                           f"d={cfg['fade_out']:.3f}")
    if overlay_filters:
        parts.append(f"[{vcur}]" + ",".join(overlay_filters) + "[vout]")
        vfinal = "vout"
    else:
        vfinal = vcur

    # 4) аудио: голос + музыка + ducking + fade + mix
    audio = cfg["audio"]
    voice = cfg["voice"]
    music = cfg["music"]
    if not music and cfg["audio"].get("music_enabled", True):
        music = bundled_music()  # готовая бесплатная музыка тихо под голос
    if music and cfg["audio"].get("music_rel_db", 0) <= -50:
        music = None  # тишина-заглушка: без sidechain/amix, голос не трогаем
    amix_norm = "normalize=0" if amix_info.get("amix_normalize") else ""
# нормализация голоса (однопроходный loudnorm; для точности можно двухпроходный)
    vf_a = (f"[a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"loudnorm=I={audio['voice_lufs']}:TP={audio['true_peak']}:LRA=7:"
            f"print_format=none,atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS") if False else None

    # входы: 0..n-1 — видео сегменты; n — голос; n+1 — музыка (если есть)
    cmd = FF + ["-loglevel", "error"]
    for sf in seg_files:
        cmd += ["-i", str(sf)]
    cmd += ["-i", voice]
    if music:
        cmd += ["-stream_loop", "-1", "-i", music]
    sfx_file = make_sfx(cfg, work, plans, total_v, xf)
    if sfx_file:
        cmd += ["-i", str(sfx_file)]

    voice_idx = n
    music_idx = n + 1 if music else None
    sfx_idx = n + 1 + (1 if music else 0) if sfx_file else None

    af = []
    # голосовая цепочка
    measured = measure_voice_loudnorm(voice, audio)
    af_g = (f"[{voice_idx}:a]aresample=48000:resampler=soxr:precision=28,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"loudnorm=I={audio['voice_lufs']}:TP={audio['true_peak']}:LRA=11{measured}:print_format=none,"
            f"atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS[voice]")
    af.append(af_g)
    # для ducking нужна sidechain копия голоса (та же нормализованная);
    # без музыки asplit не нужен: второй выход остался бы неподключённым
    if music and audio.get("duck", True):
        af.append("[voice]asplit=2[voice_mix][voice_sc]")
    else:
        af.append("[voice]anull[voice_mix]")
    if music:
        m_fade_in = audio.get("music_fade_in", 1.0)
        m_fade_out = audio.get("music_fade_out", 1.5)
        m_fade_out_st = max(0.0, total_v - m_fade_out)
        m_g = (f"[{music_idx}:a]aresample=48000:resampler=soxr:precision=28,aformat=sample_fmts=fltp:channel_layouts=stereo,"
               f"atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS,"
               f"volume={audio['music_rel_db']}dB,"
               f"afade=t=in:st=0:d={m_fade_in:.3f},"
               f"afade=t=out:st={m_fade_out_st:.3f}:d={m_fade_out:.3f}")
        if audio.get("duck", True):
            m_g += (f"[music_raw];[music_raw][voice_sc]sidechaincompress="
                    f"threshold={audio['duck_threshold']}:ratio={audio['duck_ratio']}:"
                    f"attack={audio['duck_attack']}:release={audio['duck_release']}:"
                    f"makeup=1[ducked]")
            af.append(m_g)
            af.append(f"[voice_mix][ducked]amix=inputs=2:duration=first:dropout_transition=0"
                      f":{amix_norm}[amixed]")
        else:
            m_g += "[music_only]"
            af.append(m_g)
            af.append(f"[voice_mix][music_only]amix=inputs=2:duration=first:dropout_transition=0"
                      f":{amix_norm}[amixed]")
        af.append(f"[amixed]alimiter=limit={10 ** (audio['true_peak'] / 20):.4f}:level=false:latency=true,"
                  f"atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS[apre]")
    else:
        af.append(f"[voice_mix]alimiter=limit={10 ** (audio['true_peak'] / 20):.4f}:level=false:latency=true,"
                  f"atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS[apre]")

    if sfx_idx is not None:
        af.append(f"[{sfx_idx}:a]aresample=48000:resampler=soxr:precision=28,"
                  f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                  f"atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS[sfxin]")
        af.append(f"[apre][sfxin]amix=inputs=2:duration=first:dropout_transition=0"
                  f":{amix_norm},alimiter=limit={10 ** (audio['true_peak'] / 20):.4f}:"
                  f"level=false:latency=true,atrim=0:{total_v:.3f},asetpts=PTS-STARTPTS[aout]")
    else:
        af.append("[apre]anull[aout]")
    afinal = "aout"

    filtergraph = ";".join(parts + af)
    cmd += ["-filter_complex", filtergraph, "-map", f"[{vfinal}]", "-map", f"[{afinal}]",
            "-c:v", "libx264", "-preset", cfg.get("x264_preset", "medium"),
            "-b:v", cfg["video_bitrate"], "-maxrate", cfg["video_bitrate"],
            "-bufsize", str(int(parse_bitrate(cfg["video_bitrate"]) * 2)),
            "-pix_fmt", "yuv420p", "-r", str(fps),
            "-c:a", "aac", "-b:a", audio.get("aac_bitrate", "192k"), "-ar", "48000",
            "-movflags", "+faststart", "-t", f"{total_v:.3f}", cfg["output"]]
    out_dir = os.path.dirname(cfg["output"])
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    run(cmd, "финальная сборка видео")
    return cfg["output"]


# ───────────────────────── проверка и контактный лист ─────────────────────────

def measure_loudness(path, what):
    """ebur128 с true peak. Возвращает (integrated, true_peak_db)."""
    out = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", path, "-map", "a:0",
               "-af", "ebur128=peak=true", "-f", "null", "-"], what)
    # берём последний блок Summary
    i_vals = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", out)
    tp_vals = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", out)
    i = float(i_vals[-1]) if i_vals else None
    tp = float(tp_vals[-1]) if tp_vals else None
    return i, tp
def volumedetect(path):
    out = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", path, "-map", "a:0",
               "-af", "volumedetect", "-f", "null", "-"], "volumedetect")
    m = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", out)
    mean = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", out)
    return (float(m.group(1)) if m else None, float(mean.group(1)) if mean else None)


def verify_output(cfg, plans, total_v, voice_dur, problems):
    out = cfg["output"]
    log.info("Проверка результата: %s", out)
    if not os.path.isfile(out):
        problems.append("Файл результата не создан")
        return
    dur = probe_duration(out, "итоговое видео")
    if abs(dur - total_v) > 0.35:
        problems.append(f"Длительность {dur:.2f} c отличается от голоса {total_v:.2f} c")
    out2 = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate,codec_name,bit_rate",
                "-of", "json", out], "ffprobe видео")
    try:
        v = json.loads(out2)["streams"][0]
    except Exception:
        v = {}
    w, h = int(v.get("width", 0)), int(v.get("height", 0))
    if (w, h) != (W, H):
        problems.append(f"Разрешение {w}x{h}, ожидалось {W}x{H}")
    if v.get("codec_name") != "h264":
        problems.append(f"Видеокодек {v.get('codec_name')}, ожидался h264")
    rate = v.get("r_frame_rate", "0/1")
    try:
        num, den = rate.split("/")
        fpsv = float(num) / float(den)
        if abs(fpsv - cfg["fps"]) > 0.1:
            problems.append(f"FPS {fpsv:.2f}, ожидалось {cfg['fps']}")
    except Exception:
        pass
    br = v.get("bit_rate")
    if br:
        mbps = int(br) / 1e6
        if not 7.5 <= mbps <= 13.0:
            log.warning("Видео-битрейт %.2f Мбит/с вне 8–12 (близко к границе)", mbps)
    a = run(["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,sample_rate,channels", "-of", "json", out],
            "ffprobe аудио")
    try:
        ast = json.loads(a)["streams"][0]
        if ast.get("codec_name") != "aac":
            problems.append(f"Аудиокодек {ast.get('codec_name')}, ожидался aac")
    except Exception:
        problems.append("В файле нет аудиодорожки")
    i, tp = measure_loudness(out, "измерение громкости")
    maxv, meanv = volumedetect(out)
    log.info("Итог: %.2f c, %dx%d, %s, аудио LUFS=%.1f, TP=%.1f dBFS, max_volume=%.1f dB",
             dur, w, h, v.get("codec_name"), i if i is not None else float("nan"),
             tp if tp is not None else float("nan"),
             maxv if maxv is not None else float("nan"))
    if tp is not None and tp > -0.1:
        problems.append(f"True peak {tp:.1f} dBFS — аудио клиппит")
    if maxv is not None and maxv > -0.1:
        problems.append(f"max_volume {maxv:.1f} dB — возможен клиппинг")
    log.info("Голос диктора: %.2f c; сегментов: %d", voice_dur, len(plans))
    return dur
def contact_sheet(cfg, plans, total_v):
    """Контактный лист: по одному кадру из середины каждого сегмента (плюс старт/конец)."""
    out = cfg["output"]
    sheet = str(Path(out).with_suffix("")) + "_contact.jpg"
    mids = []
    for p in plans:
        m = (p["start"] + p["end"]) / 2
        mids.append(max(0.0, min(total_v - 0.05, m)))
    # одиночные кадры, потом hstack
    tmpdir = Path(cfg["work_dir"]) / "sheet"
    tmpdir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i, t in enumerate(mids):
        f = tmpdir / f"f{i}.png"
        run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", out,
             "-frames:v", "1", "-vf", f"scale={W // 3}:{H // 3}:flags=lanczos", str(f)],
            f"кадр контактного листа {i + 1}")
        frames.append(str(f))
    cols = min(len(frames), 5)
    rows = int(math.ceil(len(frames) / cols))
    cmd = FF + ["-loglevel", "error"]
    for f in frames:
        cmd += ["-i", f]
    fc_rows = []
    idxs = []
    for i in range(len(frames)):
        idxs.append(f"[{i}:v]setsar=1[r{i}]")
    # сначала в строки, потом строки в столбец
    row_labels = []
    for r in range(rows):
        row_idxs = idxs[r * cols:(r + 1) * cols]
        if len(row_idxs) == 1:
            fc_rows.append(f"[r{r * cols}]null[ro{r}]")
        else:
            fc_rows.append("".join(row_idxs) + f"hstack=inputs={len(row_idxs)}[ro{r}]")
        row_labels.append(f"[ro{r}]")
    if rows == 1:
        fc_rows.append(f"{row_labels[0]}null[vout]" if False else f"{row_labels[0]}copy[vout]")
    else:
        fc_rows.append("".join(row_labels) + f"vstack=inputs={rows}[vout]")
    fc = ";".join(idxs + fc_rows)
    # проще: используем -filter_complex с полным графом
    cmd = FF + ["-loglevel", "error", "-filter_complex", fc] + \
          sum([["-i", f] for f in frames], []) if False else None
    # Раздельные команды ниже — проще и надёжнее, т.к. hstack/vstack разные размеры не любит
    run(["ffmpeg", "-y", "-loglevel", "error"] + sum([["-i", f] for f in frames], []) +
        ["-filter_complex", fc, "-map", "[vout]", "-frames:v", "1", "-q:v", "3", sheet],
        "сборка контактного листа")
    log.info("Контактный лист: %s", sheet)
    return sheet


# ───────────────────────── Kaggle апскейл (опционально) ─────────────────────────

def maybe_upscale(cfg, work):
    up = cfg["upscale"]
    if not up.get("enabled"):
        return
    min_w = int(up.get("min_crop_width", 720))
    need = []
    for i, n in enumerate(cfg["news"], 1):
        for img in n["images"]:
            iw, ih = probe_image(img)
            cw, ch = crop_rect(iw, ih)
            if cw < min_w or max(iw, ih) < 720:
                need.append((i, img, iw, ih))
    if not need:
        log.info("Апскейл не нужен: все фото достаточно большие")
        return
    updir = work / "upscaled"
    updir.mkdir(parents=True, exist_ok=True)
    log.info("Апскейл через Kaggle: %d фото", len(need))
    subst = {"out_dir": updir}
    for i, (ni, img, iw, ih) in enumerate(need, 1):
        subst[f"img{i}"] = img
    if run_helper(cfg, "upscale", subst, require=False,
                  timeout=cfg["helpers"].get("upscale_timeout_sec", 2400)) is None:
        log.warning("Kaggle-апскейл не выполнен — продолжаю с оригинальными фото")
        return
    replaced = 0
    for ni, img, iw, ih in need:
        cand = updir / (Path(img).stem + "_x2.png")
        if cand.is_file():
            nwi, nhi = probe_image(str(cand))
            if nwi > iw:
                for j, n in enumerate(cfg["news"]):
                    n["images"] = [str(cand) if x == img else x for x in n["images"]]
                log.info("Апскейл: %s %dx%d -> %s %dx%d", os.path.basename(img), iw, ih,
                         cand.name, nwi, nhi)
                replaced += 1
        else:
            log.warning("Апскейл: файл не найден: %s", cand.name)
    if not replaced:
        log.warning("Kaggle-апскейл: ни одно фото не улучшено — использую оригиналы")
# ───────────────────────── публикация ─────────────────────────

def publish(cfg, total_v):
    pub = cfg["publish"]
    if not pub.get("enabled"):
        return
    caption = pub.get("caption") or cfg.get("title") or "Новости"
    log.info("Публикация: %s", cfg["output"])
    host_out = run_helper(cfg, "host", {"file": cfg["output"], "name": os.path.basename(cfg["output"]),
                                        "caption": caption, "text_file": cfg.get("_caption_file", "")},
                          require=False)
    url = ""
    if host_out:
        for cand in re.findall(r"https?://[^\s\"']+", host_out):
            if cand.endswith((".mp4", ".mp3", ".jpg", ".png")) or "mp4" in cand.lower() or "media" in cand.lower():
                url = cand
                break
        if not url:
            lines = [ln.strip() for ln in host_out.strip().splitlines() if ln.strip()]
            if lines:
                url = lines[-1]
    if not url:
        log.error("Публикация: helper host не вернул публичную ссылку — пост не создан")
        return
    log.info("Публичная ссылка: %s", url)
    capf = Path(cfg["work_dir"]) / "caption.txt"
    capf.write_text(caption, encoding="utf-8")
    res = run_helper(cfg, "buffer", {"url": url, "caption": caption, "text_file": capf,
                                     "file": cfg["output"]}, require=False)
    if res:
        log.info("Buffer: %s", res.strip()[:500] if res else "OK")
    else:
        log.error("Buffer: публикация не удалась (подробности выше)")


# ───────────────────────── main ─────────────────────────

def setup_logging(debug):
    root = logging.getLogger("montage")
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    root.handlers.clear()
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    h.setLevel(logging.DEBUG if debug else logging.INFO)
    root.addHandler(h)
    root.propagate = False


def main():
    ap = argparse.ArgumentParser(description="Монтаж вертикальных новостных роликов 1080x1920")
    ap.add_argument("config", help="путь к JSON-конфигу")
    ap.add_argument("--dry-run", action="store_true", help="проверить конфиг и фото, ничего не рендерить")
    ap.add_argument("--debug", action="store_true", help="подробный лог, включая команды ffmpeg")
    ap.add_argument("--skip-critic", action="store_true", help="не вызывать критика сценария")
    ap.add_argument("--no-publish", action="store_true", help="не публиковать")
    ap.add_argument("--clean", action="store_true", help="очистить рабочий каталог перед работой")
    args = ap.parse_args()

    setup_logging(args.debug)
    cfg = None
    report_lines = []
    problems = []
    try:
        cfg = load_config(args.config)
        info = preflight()
        log.info("ffmpeg ok, amix normalize=%s", info["amix_normalize"])
        work = Path(cfg["work_dir"] or (Path(cfg["output"]).parent / "work"))
        work.mkdir(parents=True, exist_ok=True)
        if args.clean:
            for child in work.iterdir():
                if child.is_file() or child.name in ("seg1.mp4",):
                    try:
                        child.unlink()
                    except OSError:
                        pass
        cfg["work_dir"] = str(work)

        font = find_font(cfg["font"])
        log.info("Шрифт: %s", font)

        # 1) фото: анализ и предупреждения (до любых API)
        log.info("Фото:")
        for i, n in enumerate(cfg["news"], 1):
            for img in n["images"]:
                inf = analyze_image(img, cfg["min_photo_width"])
                n.setdefault("_info", []).append(inf)
                log.info("  Новость %d: %s — %dx%d (%.2f:1, %s)", i, os.path.basename(img),
                         inf["w"], inf["h"], inf["ratio"], inf["orient"])

        if args.dry_run:
            log.info("DRY-RUN: конфиг и фото в порядке, рендер не запускался")
            return 0
# 2) критика сценария (дешёвый API) — до озвучки и рендера
        if cfg["critic"].get("enabled") and not args.skip_critic:
            run_critic(cfg, work)
        else:
            log.info("Критика сценария: выключена/пропущена")

        # 3) озвучка (если включена TTS и голоса нет или force)
        ensure_voice(cfg, work)
        voice_dur = probe_duration(cfg["voice"], "голос диктора")
        log.info("Голос: %s, %.2f c", cfg["voice"], voice_dur)

        # 4) тайминги
        total_v = compute_timings(cfg, work, voice_dur)
        # 5) апскейл (опционально, Kaggle)
        maybe_upscale(cfg, work)
        # 6) план сегментов (фото каждой новости)
        for n in cfg["news"]:
            n.pop("_info", None) if False else None
        plans = plan_segment_durations(cfg["news"], total_v, cfg["fps"])
        for p in plans:
            p["info"] = analyze_image(p["img"], cfg["min_photo_width"])
        # 7) сборка
        log.info("Сегменты (%d):", len(plans))
        for p in plans:
            log.info("  #%d новость %d: %s — %.2f–%.2f c (%.2f c)", p["idx"], p["news"],
                     os.path.basename(p["img"]), p["start"], p["end"], p["dur"])
        assemble(cfg, work, plans, total_v, font, info, voice_dur)
        # 😍 проверка и контактный лист
        verify_output(cfg, plans, total_v, voice_dur, problems)
        sheet = ""
        try:
            sheet = contact_sheet(cfg, plans, total_v)
        except MontageError as e:
            log.warning("Контактный лист не собран: %s", e)
        # 9) публикация (опционально)
        if cfg["publish"].get("enabled") and not args.no_publish:
            publish(cfg, total_v)
        # 10) итог
        log.info("Готово: %s", cfg["output"])
        if problems:
            for pr in problems:
                log.error("ПРОБЛЕМА: %s", pr)
            log.error("Ролик создан, но проверка не пройдена. Исправьте замечания выше.")
            return 2
        log.info("Проверка пройдена.")
        return 0
    except MontageError as e:
        log.error("%s", e)
        return 1
    except KeyboardInterrupt:
        log.error("Прервано пользователем")
        return 1
    except Exception as e:  # последний рубеж — без трейсбека
        log.error("Неожиданная ошибка: %s: %s", type(e).__name__, e)
        if args.debug:
            import traceback
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())