"""自动剪辑：按题材预设里的模板（默认 13.7 秒 6 镜头卡点），从素材库自动挑镜头、渲染成片。

挑镜头的办法（全自动，不用 AI；想更准可以让 AI 智能体看分镜图再筛，见 AGENTS.md）：
1. 候选素材：已分析、清晰度够（短边 ≥ min_short_side）、外观分够、没标「已用/不要」。
2. 同一条视频的素材尽量来自同一个博主（同一家店/同一窝，场景统一）。
3. 每个位置有自己的「动作要求」：hook/burst/crowd 要大动作，freeze 要几乎不动，calm/ending 要平静。
   在每个素材里滑窗找最合适的一段，避开原片转场，保证每个镜头是一段完整动作。
4. 渲染：放大、倒放镜像叠层、调色锐化、配乐淡出（参数都在预设的 effects 里）。
每条成片会生成一张分镜图（data/plans/<成片名>.jpg）和镜头清单（.json），方便人或 AI 检查。
"""
import pathlib, random, subprocess

import numpy as np

from . import core, materials, shrink
from .core import log

PLANS = core.DATA / "plans"
AUDIO_EXT = (".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg")
ORDER = ["freeze", "hook", "crowd", "burst", "ending", "calm"]   # 难找的位置先挑


def edit_cfg(cfg, preset=None):
    """剪辑设置：设置页的 edit 叠上题材预设里的 edit（比如男装题材用全部素材、允许重复用、不看颜色）"""
    preset = preset if preset is not None else core.load_preset(cfg)
    return {**(cfg.get("edit") or {}), **(preset.get("edit") or {})}


def template(cfg, preset):
    name = edit_cfg(cfg, preset).get("template") or next(iter(preset.get("templates") or {}), "beat6")
    t = (preset.get("templates") or {}).get(name)
    if not t:
        raise RuntimeError(f"题材预设里没有剪辑模板 {name}")
    return t


def pick_music(cfg):
    d = core.music_dir(cfg)
    want = (cfg.get("edit") or {}).get("music")
    if want:
        p = pathlib.Path(want)
        p = p if p.is_absolute() else d / want
        if p.exists():
            return p
        log(f"  找不到配乐 {want}")
    files = sorted(p for p in d.iterdir() if p.suffix.lower() in AUDIO_EXT)
    if files:
        return random.choice(files)          # 固定配乐有多首就随机挑；只有一首（比如小猪的原曲）就一直用它
    return free_music(cfg)


def free_music(cfg, min_len=16):
    """题材自己的配乐文件夹是空的：从下载好的免版权曲库里随机挑一首 CC0/公有领域的（不用署名）；
    一首都没有就按题材的配乐关键词自动下载几首。（CC BY 的歌要署名，只在配乐裂变里用，那里会自动加署名）"""
    from . import music, variants
    credits = music.load_credits(cfg)

    def ok_songs():
        out = []
        for p in variants.songs_in(cfg):
            if (credits.get(p.name) or {}).get("license") in music.NEED_CREDIT:
                continue
            try:
                if variants.duration(cfg, p) >= min_len:
                    out.append(p)
            except RuntimeError:
                pass
        return out

    songs = ok_songs()
    if not songs and (cfg.get("variants") or {}).get("auto_fetch", True):
        kw = core.load_preset(cfg).get("music_keywords") or (cfg.get("music_fetch") or {}).get("keywords") or "upbeat"
        log(f"  配乐文件夹是空的，自动下载 5 首免版权音乐（CC0，关键词：{kw}）")
        try:
            music.fetch(kw, 5, cc0_only=True)
            credits = music.load_credits(cfg)
            songs = ok_songs()
        except Exception as e:
            log(f"  自动下载音乐失败：{e}")
    if songs:
        p = random.choice(songs)
        log(f"  配乐：{p.name}（免版权曲库随机挑的；想固定用某首歌，放进 {core.music_dir(cfg)}）")
        return p
    return None


# ---------------- 选素材 ----------------
def candidates(cfg):
    ec = edit_cfg(cfg)
    idx = core.read_json(materials.index_file(), {})
    mk = materials.marks()
    # 素材来源：trusted = 题材预设里的「好博主」+ 素材库里标了「候选」的（默认，最稳）；all = 所有素材（容易混进有人/有字幕的）
    src = ec.get("source", "trusted")
    good_auth = {x.lower() for x in (core.load_preset(cfg).get("collect") or {}).get("good_creators", [])}
    out = []
    for f, a in idx.items():
        if a.get("error") or not a.get("motion"):
            continue
        author, code, _, _ = materials.parse_name(pathlib.Path(f))
        m = (mk.get(code) or {}).get("mark", "")
        if m == "bad" or (m == "used" and not ec.get("allow_reuse")):
            continue
        if src == "trusted" and m != "good" and author.lower() not in good_auth:
            continue
        if min(a["w"], a["h"]) < ec.get("min_short_side", 1080) or a["h"] < a["w"]:
            continue
        if a.get("look_avg", 0) < ec.get("min_pink", 0.1) or a.get("dur", 0) < 2.5:
            continue
        out.append({"file": f, "author": author, "code": code, "good": m == "good", **a})
    return out


def windows(c, length, step=0.25):
    """素材 c 里所有长 length 秒、不跨转场的窗口：(开始秒, 平均运动, 平均外观, 清晰度, 结尾是否收住)"""
    fa = c.get("fps_a", 4)
    mo, lk, sh = np.array(c["motion"]), np.array(c["look"]), np.array(c["sharp"])
    n = len(mo)
    L = int(round(length * fa))
    out = []
    s = 0.3
    while s + length <= c["dur"] - 0.15:
        i0 = int(s * fa)
        i1 = min(n, i0 + L)
        if i1 - i0 >= max(2, L - 1) and not any(s < t < s + length for t in c.get("cuts", [])):
            seg = mo[i0 + 1:i1] if i1 - i0 > 2 else mo[i0:i1]
            tail = mo[max(i1 - 2, i0):i1].mean()
            settle = float(tail <= seg.mean() * 1.05)
            out.append((round(s, 2), float(seg.mean()), float(lk[i0:i1].mean()), float(np.median(sh[i0:i1])), settle))
        s += step
    return out


def role_score(slot, pm, lk_n, sh_n, settle, good):
    m = slot.get("motion", "low")
    if m == "high":
        r = pm
    elif m == "still":
        r = 1 - pm
    else:                       # low：平静但不是完全静止
        r = 1 - abs(pm - 0.3) * 1.6
    if slot.get("role") == "hook":
        r = 0.5 * pm + 0.5 * lk_n          # 开头要大动作 + 主体大（离镜头近）
    if slot.get("crowd"):
        r = 0.5 * pm + 0.5 * lk_n          # 群像：外观像素多 = 猪多
    if m == "high":
        r += 0.1 * settle                   # 动作在镜头里收住更好
    return 0.6 * r + 0.25 * lk_n + 0.15 * sh_n + (0.1 if good else 0)


def plan_group(cands, tpl, max_per_file, jitter=0):
    cuts = tpl["cuts"]
    slots = tpl["slots"]
    allw = {}
    for c in cands:
        for k, sl in enumerate(slots):
            allw[(c["file"], k)] = windows(c, (cuts[k + 1] - cuts[k]) * sl.get("speed", 1.0) + 0.05)
    motions = np.array([w[1] for ws in allw.values() for w in ws] or [0])
    looks = np.array([w[2] for ws in allw.values() for w in ws] or [0])
    sharps = np.array([w[3] for ws in allw.values() for w in ws] or [0])
    if len(motions) < 6:
        return None
    pct = lambda arr, v: float((arr < v).mean())
    used = {}                               # file -> [(start,end)]
    picks = [None] * len(slots)
    # 难找的位置先挑；模板里 ORDER 以外的名字排在后面
    order = [k for r in ORDER for k, sl in enumerate(slots) if sl.get("role") == r]
    order += [k for k in range(len(slots)) if k not in order]
    for k in order:
        sl = slots[k]
        best = None
        for c in cands:
            if len(used.get(c["file"], [])) >= max_per_file:
                continue
            L = (cuts[k + 1] - cuts[k]) * sl.get("speed", 1.0)
            for (s, m, lk, sh, settle) in allw[(c["file"], k)]:
                if any(not (s + L + 0.5 <= a or s >= b + 0.5) for a, b in used.get(c["file"], [])):
                    continue
                sc = role_score(sl, pct(motions, m), pct(looks, lk), pct(sharps, sh), settle, c["good"])
                if jitter:              # 素材允许重复用时加一点随机，每次挑出的组合不一样
                    sc += random.uniform(0, jitter)
                if not best or sc > best[0]:
                    best = (sc, c, s, L)
        if not best:
            return None
        sc, c, s, L = best
        used.setdefault(c["file"], []).append((s, s + L))
        picks[k] = {"slot": k, "role": sl.get("role"), "note": sl.get("note", ""), "file": c["file"], "code": c["code"],
                    "author": c["author"], "start": s, "src_len": round(L, 3), "speed": sl.get("speed", 1.0),
                    "score": round(sc, 3)}
    if any(p is None for p in picks):
        return None
    return picks


def make_plans(n=None, exclude_files=()):
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    tpl = template(cfg, preset)
    ec = edit_cfg(cfg, preset)
    n = n or ec.get("videos_per_run", 2)
    cands = [c for c in candidates(cfg) if c["file"] not in exclude_files]
    log(f"可用素材 {len(cands)} 个（清晰度、外观、标记都过了筛）")
    plans, taken = [], set()
    for _ in range(n):
        pool = [c for c in cands if c["file"] not in taken]
        groups = {}
        if ec.get("same_author", True):
            for c in pool:
                groups.setdefault(c["author"] or "?", []).append(c)
            groups = {k: v for k, v in groups.items() if len(v) >= 3}
        else:
            groups = {"mix": pool}
        if not groups:
            log("没有哪个博主有 ≥3 个合格素材了（设置里关掉「同一博主」可以混用，但场景会不统一）")
            break
        best = None
        for g, cs in groups.items():
            cs = sorted(cs, key=lambda c: (-c["good"], -c.get("score", 0)))[:14]
            max_per_file = 1 if len(cs) >= len(tpl["slots"]) else 2
            p = plan_group(cs, tpl, max_per_file, ec.get("jitter", 0))
            if p:
                avg = sum(x["score"] for x in p) / len(p)
                if not best or avg > best[0]:
                    best = (avg, g, p)
        if not best:
            log("剩下的素材不够再做一条（需要同一博主至少 3 个合格素材）")
            break
        avg, g, p = best
        taken |= {x["file"] for x in p}
        plans.append({"group": g, "avg": round(avg, 3), "shots": p})
        log(f"方案 {len(plans)}：@{g}，{len({x['file'] for x in p})} 个素材，平均分 {avg:.2f}")
    return plans


# ---------------- 渲染 ----------------
def render(plan, name, cfg=None, preset=None):
    cfg = cfg or core.load_cfg()
    preset = preset or core.load_preset(cfg)
    tpl = template(cfg, preset)
    fx = tpl.get("effects") or {}
    W, H, FPS = tpl.get("width", 1080), tpl.get("height", 1920), tpl.get("fps", 30)
    cuts = tpl["cuts"]
    total = cuts[-1]
    z = fx.get("zoom", 1.15)
    zw, zh = int(W * z) // 2 * 2, int(H * z) // 2 * 2
    mdir = core.materials_dir(cfg)
    out = core.output_dir(cfg) / f"{name}.mp4"
    args = [core.tool(cfg, "ffmpeg"), "-y", "-v", "error"]
    parts = []
    for i, s in enumerate(plan["shots"]):
        args += ["-ss", f"{s['start']:.3f}", "-t", f"{s['src_len'] + 0.3:.3f}", "-i", str(mdir / s["file"])]
        frames = round(cuts[i + 1] * FPS) - round(cuts[i] * FPS)
        op = fx.get("ghost_opacity", 0.05)
        parts.append(
            f"[{i}:v]setpts=(PTS-STARTPTS)/{s['speed']},fps={FPS},scale={zw}:{zh}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},setsar=1,trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p,split[a{i}][b{i}];"
            f"[b{i}]scale={W // 2}:{H // 2},reverse,hflip,scale={W}:{H},format=yuv420p[g{i}];"
            f"[a{i}][g{i}]blend=all_mode=screen:all_opacity={op}[v{i}]")
    n = len(plan["shots"])
    vf = (f"{''.join(f'[v{i}]' for i in range(n))}concat=n={n}:v=1:a=0,"
          f"eq=saturation={fx.get('saturation', 1.12)}:contrast={fx.get('contrast', 1.04)}:brightness={fx.get('brightness', 0.02)},"
          f"unsharp=5:5:{fx.get('sharpen', 0.5)},format=yuv420p[vout]")
    music = pick_music(cfg)
    fc = ";".join(parts + [vf])
    if music:
        args += ["-i", str(music)]
        fo = tpl.get("fade_out", 0.4)
        fc += f";[{n}:a]atrim=0:{total},asetpts=PTS-STARTPTS,afade=t=out:st={total - fo}:d={fo}[aout]"
    else:
        log("  没有配乐（把音乐文件放进 data/music/），这条先出无声版")
    args += ["-filter_complex", fc, "-map", "[vout]"]
    if music:
        args += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    args += ["-t", f"{total}", "-r", str(FPS), "-c:v", "libx264", "-preset", "medium",
             "-crf", str(edit_cfg(cfg, preset).get("crf", 18)), *shrink.rate_args(cfg), "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=core.NOWIN)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError("ffmpeg 渲染失败：" + (r.stderr or "")[-600:])
    contact_sheet(cfg, out, cuts, PLANS / f"{name}.jpg")
    return out


def contact_sheet(cfg, video, cuts, dest):
    """每个镜头中间取一帧，拼成一张横图"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fps = 30
    sel = "+".join(f"eq(n\\,{int((cuts[i] + cuts[i + 1]) / 2 * fps)})" for i in range(len(cuts) - 1))
    subprocess.run([core.tool(cfg, "ffmpeg"), "-y", "-v", "error", "-i", str(video), "-vf",
                    f"select='{sel}',scale=216:384,tile={len(cuts) - 1}x1:padding=4", "-frames:v", "1", "-fps_mode", "vfr",
                    str(dest)], capture_output=True, creationflags=core.NOWIN)


def run(n=None, dry=False):
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    plans = make_plans(n)
    made = []
    prefix = preset.get("file_prefix", "TK_")
    for k, p in enumerate(plans, 1):
        base = f"{prefix}{p['group']}_{core.now():%m%d}"
        name, j = base, 1
        while (core.output_dir(cfg) / f"{name}.mp4").exists():
            j += 1
            name = f"{base}_{j}"
        PLANS.mkdir(parents=True, exist_ok=True)
        core.write_json(PLANS / f"{name}.json", p)
        if dry:
            log(f"[演练] {name}：" + "，".join(f"{s['role']}={s['code']}@{s['start']}s" for s in p["shots"]))
            made.append(name)
            continue
        log(f"渲染 {name} …")
        out = render(p, name, cfg, preset)
        materials.set_mark(sorted({s["code"] for s in p["shots"]}), "used", used_in=name)
        log(f"  完成：{out}（分镜图 plans/{name}.jpg）")
        made.append(out.name)
    # 同一批里两条有共用素材就提醒隔天发（默认不共用，这里兜底）
    return {"made": made}
