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
        p = core.tdata() / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def used_file():
    """每首歌配过哪些视频（按题材分开）"""
    return core.tdata() / "music_used.json"


def songs_in(cfg, folder=None):
    mdir = music_folder(cfg, folder)
    return sorted(p for p in mdir.iterdir() if p.suffix.lower() in editor.AUDIO_EXT)


def unused_songs(cfg, folder=None):
    used = core.read_json(used_file(), {})
    return [p for p in songs_in(cfg, folder) if not used.get(p.name)]


def duration(cfg, path):
    r = core.run([core.tool(cfg, "ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of",
                  "default=nw=1:nk=1", str(path)], text=True, encoding="utf-8", errors="replace")
    try:
        return float(r.stdout.strip())
    except ValueError:
        raise RuntimeError(f"读不出时长：{path.name}")


def make(video, n=None, folder=None, intro=None, fade=None, loudness=None, unused_first=False):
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
    songs = songs_in(cfg, folder)
    if not songs:
        raise RuntimeError(f"配乐文件夹里没有音乐：{music_folder(cfg, folder)}")
    used = core.read_json(used_file(), {})
    if unused_first:      # 没用过的排前面，用得少的其次
        songs.sort(key=lambda p: len(used.get(p.name) or []))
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
    for m in made:
        used.setdefault(m["music"], [])
        if src.name not in used[m["music"]]:
            used[m["music"]].append(src.name)
    core.write_json(used_file(), used)
    log(f"生成完成：{len(made)} 条")
    return {"source": src.name, "made": made}


def ensure_music(cfg, need):
    """没用过的歌少于 need 首时，按设置里的关键词从免版权曲库补下载。"""
    have = len(unused_songs(cfg))
    if have >= need:
        return have
    mf = cfg.get("music_fetch") or {}
    kw = core.load_preset(cfg).get("music_keywords") or mf.get("keywords") or "happy ukulele, cute, playful, upbeat"
    want = need - have + int(mf.get("extra", 5))
    log(f"没用过的歌只剩 {have} 首，需要 {need} 首，自动下载 {want} 首（关键词：{kw}）")
    from . import music
    music.fetch(kw, want, cc0_only=bool(mf.get("cc0_only")))
    return len(unused_songs(cfg))


def daily(videos, auto_queue=True):
    """每日流水线的「配乐裂变」步骤：每条新成片按账号数生成配乐版本并入队。
    原片（原曲）算其中一个版本；每个账号最多 per_account 条同画面。返回已经处理（入队）的原片。"""
    cfg = core.load_cfg()
    vc = cfg.get("variants") or {}
    per = int(vc.get("per_account", 1)) or 1
    accs = core.topic_accounts(cfg)
    total = int(vc.get("per_video") or 0) or max(len(accs) * per, 1)
    keep = vc.get("include_original", True)
    need = total - (1 if keep else 0)
    done = []
    for v in videos:
        files, credits = ([v] if keep else []), {}
        if need > 0:
            if vc.get("auto_fetch", True):
                try:
                    ensure_music(cfg, need)
                except Exception as e:
                    log(f"自动下载音乐失败：{e}")
            if not unused_songs(cfg):
                log("没有没用过的歌了，这条只用原曲")
            else:
                r = make(v, need, unused_first=True)
                files += [m["file"] for m in r["made"]]
                credits = {m["file"]: m["credit"] for m in r["made"] if m.get("credit")}
        if auto_queue and accs and files:
            queue(v, files, per, credits)
            done.append(v)
    return done


def queue(source, files, per_account=1, credits=None):
    """按账号轮流分配；每个账号最多 per_account 条同画面版本（0 = 不限）。
    每个账号的每日上限照常生效，所以同一账号的几条会自然排到不同日期。"""
    from . import pipeline, publisher
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    accs = core.topic_accounts(cfg)
    if not accs:
        raise RuntimeError(f"没有绑定题材「{core.active_topic()}」的启用账号")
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
        load = {a["name"]: sum(1 for it in publisher.load_queue() if it.get("account") == a["name"]) for a in room}
        acc = min(room, key=lambda a: (count[a["name"]], load[a["name"]]))   # 同画面少的优先，再看谁队列短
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
