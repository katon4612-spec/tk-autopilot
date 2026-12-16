"""配乐裂变：同一条成片，换上不同的背景音乐，批量生成多个版本，并可按账号、日期分开加入发布队列。

- 画面不重新编码（直接复制视频流），只处理声音，几十条一两分钟就好。
- 每首音乐：按视频长度裁剪（太短就循环）、可跳过前奏、结尾淡出、统一响度。
- 注意：画面完全相同的视频，同一个账号发多条容易被平台判为重复内容而限流，
  所以加入队列时默认每个账号只放 1 条（per_account 可以改）。
"""
import pathlib, subprocess

from . import core, editor
from .core import log


def music_folder(cfg, folder=None):
    v = folder or (cfg.get("variants") or {}).get("music_dir") or "music/变体"
    p = pathlib.Path(v)
    if not p.is_absolute():
        p = core.DATA / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def duration(cfg, path):
    r = core.run([core.tool(cfg, "ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of",
                  "default=nw=1:nk=1", str(path)], text=True, encoding="utf-8", errors="replace")
    try:
        return float(r.stdout.strip())
    except ValueError:
        raise RuntimeError(f"读不出时长：{path.name}")


def make(video, n=None, folder=None, intro=None, fade=None, loudness=None):
    cfg = core.load_cfg()
    vc = cfg.get("variants") or {}
    intro = vc.get("skip_intro", 0) if intro is None else intro
    fade = vc.get("fade_out", 0.5) if fade is None else fade
    loudness = vc.get("loudness", -14) if loudness is None else loudness
    out_dir = core.output_dir(cfg)
    src = pathlib.Path(video)
    if not src.is_absolute():
        src = out_dir / video
    if not src.exists():
        raise RuntimeError(f"找不到视频：{src}")
    mdir = music_folder(cfg, folder)
    songs = sorted(p for p in mdir.iterdir() if p.suffix.lower() in editor.AUDIO_EXT)
    if not songs:
        raise RuntimeError(f"配乐文件夹里没有音乐：{mdir}")
    if n:
        songs = songs[:n]
    from . import music
    credits = music.load_credits(cfg, folder)
    dur = duration(cfg, src)
    log(f"配乐裂变：{src.name}（{dur:.1f} 秒）× {len(songs)} 首音乐")
    made = []
    for i, song in enumerate(songs, 1):
        out = out_dir / f"{src.stem}_配乐{i:02d}.mp4"
        af = (f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,loudnorm=I={loudness}:TP=-1.5:LRA=11,"
              f"afade=t=out:st={max(dur - fade, 0):.3f}:d={fade},aresample=48000")
        args = [core.tool(cfg, "ffmpeg"), "-y", "-v", "error", "-i", str(src),
                "-stream_loop", "-1", "-ss", f"{intro}", "-i", str(song),
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", af,
                "-c:a", "aac", "-b:a", "192k", "-t", f"{dur:.3f}", "-movflags", "+faststart", str(out)]
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=core.NOWIN)
        if r.returncode != 0 or not out.exists():
            log(f"  [{i}/{len(songs)}] {song.name} 失败：{(r.stderr or '')[-200:]}")
            continue
        made.append({"file": out.name, "music": song.name, "credit": music.credit_line(credits.get(song.name))})
        log(f"  [{i}/{len(songs)}] {out.name} ← {song.name}")
    core.write_json(editor.PLANS / f"{src.stem}_配乐裂变.json", {"source": src.name, "variants": made})
    log(f"生成完成：{len(made)} 条")
    return {"source": src.name, "made": made}


def queue(source, files, per_account=1, credits=None):
    """按账号轮流分配；每个账号最多 per_account 条同画面版本（0 = 不限）。
    每个账号的每日上限照常生效，所以同一账号的几条会自然排到不同日期。"""
    from . import pipeline, publisher
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    accs = [a for a in cfg.get("accounts", []) if a.get("enabled")]
    if not accs:
        raise RuntimeError("没有启用的账号")
    count = {a["name"]: 0 for a in accs}
    q = publisher.load_queue()
    for it in q:          # 之前已经放过的同画面版本也算上
        if it.get("source") == source and it.get("account") in count:
            count[it["account"]] += 1
    n, skipped, k = 0, 0, 0
    for f in files:
        room = [a for a in accs if not per_account or count[a["name"]] < per_account]
        if not room:
            skipped += 1
            continue
        acc = min(room, key=lambda a: count[a["name"]])
        cap, pin = pipeline.caption_for(cfg, preset, acc["name"], k)
        line = (credits or {}).get(f)
        if line:   # CC BY 授权要求署名
            cap = (cap.rstrip() + "\n\n" + line) if cap else line
        k += 1
        if publisher.add_to_queue([f], acc["name"], cap, pin):
            q = publisher.load_queue()
            for it in q:
                if it["file"] == f:
                    it["source"] = source
            core.write_json(publisher.QUEUE_FILE, q)
            count[acc["name"]] += 1
            n += 1
    log(f"加入队列 {n} 条" + (f"，{skipped} 条没放（每个账号最多 {per_account} 条同画面版本）" if skipped else ""))
    return {"queued": n, "skipped": skipped}
