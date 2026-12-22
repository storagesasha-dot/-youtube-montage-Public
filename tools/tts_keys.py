#!/usr/bin/env python3
"""Midnight Scary Stories TTS: story split into N chunks, voiced in parallel,
each chunk on its OWN Gemini key. Keys 1-4 = GitHub secrets
GEMINI_API_KEY_1..4; locally the four vault connectors
custom.google-gemini / -2 / -3 / -4 (Gemini 4 is horror-voice only).
Uses whichever keys exist (min 1): a missing secret reduces parallelism,
it does not break the run. On 429/5xx a chunk rotates to the next key.
Voice: Puck, hushed horror storyteller, almost a whisper.
Usage: python3 tts_4keys.py story.txt voice.wav [--dry-run]
"""
import base64, json, os, re, sys, time, urllib.error, urllib.request, wave
from concurrent.futures import ThreadPoolExecutor

ENV_KEYS = [os.environ.get(f"GEMINI_API_KEY_{i}", "") for i in (1, 2, 3, 4)]
CONNS = ["custom.google-gemini", "custom.google-gemini-2",
         "custom.google-gemini-3", "custom.google-gemini-4"]
# In Actions (CI=true) only secrets count; locally all 4 connectors exist.
if os.environ.get("CI"):
    AVAILABLE = [i for i in (0,1,2) if ENV_KEYS[i]]  # news lane: Gemini keys 1-3 only
else:
    AVAILABLE = [3, 0, 1, 2]  # key4 horror lane first
URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
       "gemini-3.1-flash-tts-preview:generateContent")
STYLE = os.environ.get("TTS_STYLE",
  "Прочитай этот новостной текст вслух живым энергичным голосом "
  "гонзо-журналиста, по-русски, с естественными паузами.\n\n")
# NOTE: horror/scary wording in the style prompt makes Gemini TTS return
# finishReason=SAFETY with no audio (verified 2026-12-22). Keep it neutral;
                 # suspense comes from pauses, voice and music. On SAFETY we retry plain.

def split_n(text, n=None, max_chars=900):
    paras=[p.strip() for p in text.split("\n\n") if p.strip()]
    units=[]
    for para in paras:
        if len(para)<=max_chars: units.append(para)
        else: units += [x.strip() for x in re.split(r"(?<=[.!?])\s+", para) if x.strip()]
    chunks,cur=[],""
    for u in units:
        if cur and len(cur)+2+len(u)>max_chars:
            chunks.append(cur); cur=u
        else: cur=(cur+"\n\n"+u) if cur else u
    if cur: chunks.append(cur)
    return chunks

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        raise RuntimeError("redirect refused")

def tts_chunk(idx, text, out_pcm, errors, plain=False):
    body = json.dumps({"contents": [{"parts": [{"text": ("" if plain else STYLE) + text}]}],
        "generationConfig": {"responseModalities": ["AUDIO"],
        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig":
        {"voiceName": "Puck"}}}}}).encode()
    order = AVAILABLE[idx % len(AVAILABLE):] + AVAILABLE[:idx % len(AVAILABLE)]
    for attempt in range(3):
     for k in order:
         req = urllib.request.Request(URL, data=body,
             headers={"Content-Type": "application/json"}, method="POST")
         if ENV_KEYS[k]:
             req.add_header("x-goog-api-key", ENV_KEYS[k])
         else:
             sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
             from dynamic_credentials import add_surrogate_to_request
             add_surrogate_to_request(req, CONNS[k],
                 allowed_hosts=["generativelanguage.googleapis.com"])
         try:
             with urllib.request.build_opener(NoRedirect()).open(
                     req, timeout=300) as r:
                 data = json.loads(r.read().decode())
             cand = data.get("candidates", [{}])[0]
             if cand.get("finishReason") == "SAFETY" and not plain:
                 print(f"chunk{idx+1} SAFETY via key{k+1}, retry plain", flush=True)
                 return tts_chunk(idx, text, out_pcm, errors, plain=True)
             for part in cand.get("content", {}).get("parts", []):
                 if "inlineData" in part:
                     out_pcm[idx] = base64.b64decode(part["inlineData"]["data"])
                     print(f"chunk{idx+1} OK via key{k+1} ({len(text)} chars)",
                           flush=True)
                     return
             errors[idx] = "empty audio"
         except urllib.error.HTTPError as e:
             errors[idx] = (f"{e.code} via key{k+1}: "
                            f"{e.read().decode('utf-8', 'replace')[:200]}")
             print(f"chunk{idx+1} {errors[idx]}", flush=True)
             if e.code not in (429, 500, 502, 503):
                 return
         except Exception as e:
             errors[idx] = str(e)
             print(f"chunk{idx+1} err {e}", flush=True)

     if attempt < 2:
         wait = 25 * (attempt + 1)
         print(f"chunk{idx+1} retry round in {wait}s (quota/safety)", flush=True)
         time.sleep(wait)

def main():
    present=[f"GEMINI_API_KEY_{i+1}" for i in range(4) if ENV_KEYS[i]]
    print("secrets present:", ", ".join(present) if present else "NONE", flush=True)
    if not AVAILABLE:
        raise SystemExit("No GEMINI_API_KEY_1..4 secrets set in this repo. "
                         "Settings -> Secrets and variables -> Actions -> "
                         "New repository secret (names exactly GEMINI_API_KEY_1 .. _4).")
    story, out = sys.argv[1], sys.argv[2]
    chunks = split_n(open(story).read())
    for i, c in enumerate(chunks):
        print(f"chunk{i+1}: {len(c)} chars -> primary key{AVAILABLE[i % len(AVAILABLE)]+1}")
    if "--dry-run" in sys.argv:
        return
    pcm, errors = [None] * len(chunks), [None] * len(chunks)
    with ThreadPoolExecutor(max_workers=len(AVAILABLE)) as ex:
        list(ex.map(lambda i: tts_chunk(i, chunks[i], pcm, errors), range(len(chunks))))
    if any(p is None for p in pcm):
        raise SystemExit(f"TTS failed: {errors}")
    silence = b"\x00\x00" * int(24000 * 0.6)
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(silence.join(pcm))
    secs = sum(len(p) for p in pcm) / 48000
    print(f"OK {out} ~{secs:.0f}s voice, {len(chunks)} keys in parallel")

if __name__ == "__main__":
    main()
