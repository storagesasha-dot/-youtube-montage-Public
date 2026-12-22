#!/usr/bin/env python3
"""News TTS on GitHub Actions: Gemini 3.1 Flash TTS, voice Puck, gonzo.
Keys from env secrets GEMINI_API_KEY_1..3, chunks in parallel, rotation on 429/5xx.
Usage: python3 tools/tts_news.py input/script.txt input/voice.wav
"""
import base64, json, os, re, sys, urllib.request, urllib.error, wave
from concurrent.futures import ThreadPoolExecutor
MODEL="gemini-3.1-flash-tts-preview"; VOICE="Puck"
PROMPT=("# AUDIO PROFILE: Gonzo news anchor\n## DIRECTOR'S NOTES\n"
"Style: a real living man talking to a friend, not an announcer and not a robot. "
"Natural pauses, varied intonation, a smile and irony in the voice, black-humor gonzo energy, clear diction. "
"Pace: lively conversational tempo, never monotone. Accent: Russian.\n## TRANSCRIPT\n")
def keys():
    ks=[os.environ.get(f"GEMINI_API_KEY_{i}","").strip() for i in (1,2,3)]
    ks=[k for k in ks if k]
    print("secrets present:",len(ks),file=sys.stderr)
    if not ks: raise SystemExit("no GEMINI_API_KEY_1..3 secrets")
    return ks
def chunk(text,n):
    s=re.split(r'(?<=[.!?])\s+',text.strip()); out=[""]*n
    for i,x in enumerate(s): out[i%n]=(out[i%n]+" "+x).strip()
    return [x for x in out if x]
def synth(args):
    text,ks,start=args; body=json.dumps({"contents":[{"parts":[{"text":PROMPT+text}]}],
      "generationConfig":{"responseModalities":["AUDIO"],
      "speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":VOICE}}}}}).encode()
    url=f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    err=None
    for j in range(len(ks)):
        k=ks[(start+j)%len(ks)]
        req=urllib.request.Request(url,data=body,headers={"Content-Type":"application/json","x-goog-api-key":k},method="POST")
        try:
            with urllib.request.urlopen(req,timeout=180) as r: data=json.loads(r.read())
            for p in data["candidates"][0]["content"]["parts"]:
                if "inlineData" in p: return base64.b64decode(p["inlineData"]["data"])
            raise SystemExit("empty audio")
        except urllib.error.HTTPError as e:
            err=f"TTS {e.code}: {e.read().decode('utf8','replace')[:200]}"
            if e.code not in (429,500,502,503): raise SystemExit(err)
    raise SystemExit(err or "all keys failed")
def main():
    text=open(sys.argv[1],encoding="utf8").read().strip(); ks=keys()
    parts=chunk(text,min(len(ks),3))
    with ThreadPoolExecutor(max_workers=len(parts)) as ex:
        pcms=list(ex.map(synth,[(p,ks,i) for i,p in enumerate(parts)]))
    with wave.open(sys.argv[2],"wb") as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000)
        for p in pcms: w.writeframes(p)
    print(sys.argv[2])
if __name__=="__main__": main()
