#!/usr/bin/env python3
"""План вертикальной сборки видео по ffprobe: размеры, длительность, фильтр.
tool.py plan video.mp4 | --selftest"""
import sys,subprocess,json
def plan(w,h,dur):
    kind="вертикальное" if h>w else "горизонтальное -> блюр-фон" if w>h else "квадрат -> блюр-фон"
    trim="обрезать до 60с (IG/Threads)" if dur>60 else "длительность ок"
    vf="scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2"
    return kind,trim,vf
def probe(path):
    r=subprocess.run(["ffprobe","-v","quiet","-print_format","json","-show_streams","-show_format",path],capture_output=True,text=True)
    d=json.loads(r.stdout); v=[s for s in d["streams"] if s["codec_type"]=="video"][0]
    return v["width"],v["height"],float(d["format"]["duration"])
if __name__=="__main__":
    if "--selftest" in sys.argv:
        assert plan(720,1280,30)[0]=="вертикальное"; assert "блюр" in plan(1920,1080,90)[0]; assert "60" in plan(1920,1080,90)[1]
        print("selftest OK vertical/blur/trim"); raise SystemExit
    w,h,d=probe(sys.argv[2]); k,t,vf=plan(w,h,d); print(f"{w}x{h} {d:.1f}s {k}; {t}\nffmpeg -vf {vf}")
