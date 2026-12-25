"""配乐裂变：同一条成片，换上不同的背景音乐，批量生成多个版本，并可按账号、日期分开加入发布队列。

- 画面不重新编码（直接复制视频流），只处理声音，几十条一两分钟就好。
- 每首音乐：按视频长度裁剪（太短就循环）、可跳过前奏、结尾淡出、统一响度。
- 注意：画面完全相同的视频，同一个账号发多条容易被平台判为重复内容而限流，
  所以加入队列时默认每个账号只放 1 条（per_account 可以改）。
"""
import pathlib, subprocess

from . import core, editor, shrink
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


PACES = {"fast": (0.8, 1.8), "mid": (1.2, 3.0), "slow": (2.0, 4.0)}


def probe_size(cfg, path):
    r = core.run([core.tool(cfg, "ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                  "stream=width,height", "-of", "csv=p=0:s=x", str(path)], text=True, encoding="utf-8", errors="replace")
    try:
        w, h = (int(x) for x in r.stdout.strip().split("x")[:2])
        return w - w % 2, h - h % 2
    except ValueError:
        return 1080, 1920


def pick_segments(lengths, dur, rng, order="random"):
    """给每个镜头在原视频里挑一段：尽量不重叠，随机位置；order=time 时按原视频先后排"""
    chosen = []
    for L in lengths:
        L = min(L, dur)
        best, best_ov = 0.0, None
        for _ in range(80):
            st = float(rng.uniform(0, max(dur - L, 0)))
            ov = sum(max(0.0, min(st + L, b + bl) - max(st, b)) for b, bl in chosen)
            if best_ov is None or ov < best_ov:
                best, best_ov = st, ov
            if ov == 0:
                break
        chosen.append((round(best, 3), L))
    if order == "time":
        starts = sorted(c[0] for c in chosen)
        chosen = [(st, L) for st, (_, L) in zip(starts, chosen)]
    return chosen


def make_beat(video, n=None, folder=None, intro=None, seconds=15.0, pace="mid", order="random",
              loudness=None, fade=None, unused_first=False):
    """卡点重剪：每首歌检测节拍，按节拍把原视频切成镜头重新拼（每首歌切点、片段、顺序都不同），时长 seconds 秒"""
    import numpy as np
    from . import beats, music
    cfg = core.load_cfg()
    vc = cfg.get("variants") or {}
    intro = vc.get("skip_intro", 0) if intro is None else intro
    fade = vc.get("fade_out", 0.6) if fade is None else fade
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
    if unused_first:
        songs.sort(key=lambda p: len(used.get(p.name) or []))
    if n:
        songs = songs[:n]
    lo, hi = PACES.get(pace, PACES["mid"])
    dur = duration(cfg, src)
    if dur < 2:
        raise RuntimeError("原视频太短（不到 2 秒），没法重剪")
    W, H = probe_size(cfg, src)
    credits = music.load_credits(cfg, folder)
    crf = str(editor.edit_cfg(cfg, core.load_preset(cfg)).get("crf", 18))
    log(f"卡点重剪：{src.name}（{dur:.1f} 秒）× {len(songs)} 首音乐，每条 {seconds:g} 秒，镜头 {lo:g}~{hi:g} 秒")
    made = []
    for i, song in enumerate(songs, 1):
        rng = np.random.default_rng()
        try:
            info = beats.analyze(cfg, song, intro, seconds + 20)
        except Exception as e:
            log(f"  [{i}/{len(songs)}] {song.name} 节拍检测失败：{e}")
            continue
        if not info["beats"]:
            log(f"  [{i}/{len(songs)}] {song.name} 没检测到节拍，跳过")
            continue
        b0 = info["beats"][0]                                   # 从第一拍开始，画面一出来就在拍子上
        T = min(float(seconds), info["length"] - b0)
        if T < 3:
            log(f"  [{i}/{len(songs)}] {song.name} 太短，跳过")
            continue
        if T < seconds - 0.5:
            log(f"  [{i}/{len(songs)}] {song.name} 只剩 {T:.1f} 秒，这条按 {T:.1f} 秒做")
        rel = {"beats": [x - b0 for x in info["beats"] if x >= b0],
               "strength": [s for x, s in zip(info["beats"], info["strength"]) if x >= b0]}
        cuts = beats.cut_points(rel, T, lo, hi, rng)
        lengths = [round(b - a, 3) for a, b in zip(cuts, cuts[1:])]
        segs = pick_segments(lengths, dur, rng, order)
        out = out_dir / f"{src.stem}_卡点{i:02d}.mp4"
        args = [core.tool(cfg, "ffmpeg"), "-y", "-v", "error"]
        for st, L in segs:
            args += ["-ss", f"{st:.3f}", "-t", f"{L + 0.5:.3f}", "-i", str(src)]
        args += ["-ss", f"{intro + b0:.3f}", "-t", f"{T:.3f}", "-i", str(song)]
        fc = []
        for k, ((st, L), want) in enumerate(zip(segs, lengths)):
            fc.append(f"[{k}:v]setpts=PTS-STARTPTS,fps=30,scale={W}:{H}:force_original_aspect_ratio=increase,"
                      f"crop={W}:{H},setsar=1,tpad=stop_mode=clone:stop_duration=1,trim=duration={want:.3f},"
                      f"setpts=PTS-STARTPTS[v{k}]")
        fc.append("".join(f"[v{k}]" for k in range(len(segs))) + f"concat=n={len(segs)}:v=1:a=0[v]")
        a = len(segs)
        fc.append(f"[{a}:a]asetpts=PTS-STARTPTS,loudnorm=I={loudness}:TP=-1.5:LRA=11,"
                  f"afade=t=out:st={max(T - fade, 0):.3f}:d={fade},aresample=48000[a]")
        args += ["-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", crf, *shrink.rate_args(cfg), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-t", f"{T:.3f}",
                 "-movflags", "+faststart", str(out)]
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=core.NOWIN)
        if r.returncode != 0 or not out.exists():
            log(f"  [{i}/{len(songs)}] {song.name} 渲染失败：{(r.stderr or '')[-300:]}")
            continue
        core.write_json(editor.PLANS / f"{out.stem}.json", {"source": src.name, "music": song.name, "bpm": info["bpm"],
                                                          "music_start": round(intro + b0, 3), "cuts": cuts,
                                                          "segments": [{"start": st, "len": L} for st, L in segs]})
        made.append({"file": out.name, "music": song.name, "credit": music.credit_line(credits.get(song.name))})
        log(f"  [{i}/{len(songs)}] {out.name} ← {song.name}（{info['bpm']:g} BPM，{len(segs)} 个镜头）")
    core.write_json(editor.PLANS / f"{src.stem}_卡点裂变.json", {"source": src.name, "variants": made})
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
                if vc.get("mode") == "beat":     # 卡点重剪：每首歌按节拍重新剪画面
                    r = make_beat(v, need, seconds=float(vc.get("seconds", 15)), pace=vc.get("pace", "mid"),
                                  order=vc.get("order", "random"), unused_first=True)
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
