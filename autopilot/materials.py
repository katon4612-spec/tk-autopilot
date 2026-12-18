"""素材库：给下载好的原始素材建索引、做画面分析、记标记（候选 / 已用 / 不要）。

分析（`python -m autopilot analyze`）用 ffmpeg 每秒抽 4 帧小图，算出：
- sharp   清晰度（拉普拉斯方差，越大越清楚）
- motion  每帧运动量（相邻帧差），用来找「冲刺」「呆住」这类镜头
- look    目标外观占比（默认粉白小猪仔的颜色），按题材预设的 look 设置
- cuts    原片里的转场位置（运动量突然跳很高），选镜头时避开，保证一个镜头是一个完整动作
结果缓存在 data/materials_index.json，素材文件没变就不重算。
"""
import re, shutil, subprocess

import numpy as np

from . import core
from .core import log

def index_file():
    """分析结果和标记按题材分开（默认题材在 data/，其他在 data/topics/<题材>/）"""
    return core.tdata() / "materials_index.json"


def marks_file():
    return core.tdata() / "materials.json"
NAME_RE = re.compile(r"^(?:Video by )?(.+?) \[([^\]]+)\](?: (\d+)x(\d+))?")
EXT = (".mp4", ".mkv", ".webm", ".mov")
AW, AH, AFPS = 108, 192, 4      # 分析用的小图尺寸和抽帧率


def parse_name(p):
    m = NAME_RE.match(p.stem)
    if not m:
        return "", p.stem, 0, 0
    return m.group(1), m.group(2), int(m.group(3) or 0), int(m.group(4) or 0)


def marks():
    return core.read_json(marks_file(), {})


def set_mark(codes, mark, used_in=None, note=None):
    if mark not in ("", "good", "bad", "used"):
        raise ValueError("标记只能是 good / bad / used / 空")
    m = marks()
    for code in codes:
        e = m.setdefault(str(code), {})
        e["mark"] = mark
        if used_in is not None:
            e["used_in"] = str(used_in)[:80]
        if note is not None:
            e["note"] = str(note)[:200]
        if not e["mark"] and not e.get("note"):
            m.pop(str(code), None)
    core.write_json(marks_file(), m)


SAFE_RE = re.compile(r'[\[\]<>:"/\\|?*]+')


def import_folders(d):
    """自己拍的素材可以按款（或场景）建子文件夹放：materials/黑色夹克/IMG_001.mp4。
    这里把它们挪到素材文件夹根目录，改名成「黑色夹克 [黑色夹克_IMG_001].mp4」，
    这样文件夹名就是素材的「博主」，剪辑时同一条视频只用同一个款的素材。"""
    moved = 0
    for sub in d.iterdir():
        if not sub.is_dir() or sub.name.startswith((".", "_")):
            continue
        group = SAFE_RE.sub("_", sub.name).strip() or "未命名"
        for f in sorted(sub.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in EXT:
                continue
            stem = SAFE_RE.sub("_", f.stem).strip()
            dest = d / f"{group} [{group}_{stem}]{f.suffix.lower()}"
            k = 2
            while dest.exists():
                dest = d / f"{group} [{group}_{stem}_{k}]{f.suffix.lower()}"
                k += 1
            try:
                shutil.move(str(f), str(dest))
                moved += 1
            except OSError as e:
                log(f"  整理素材失败 {f}：{e}")
    if moved:
        log(f"按文件夹整理了 {moved} 个素材（文件夹名 = 款名/分组）")
    return moved


def delete(codes, cfg=None):
    """把这些素材文件放进回收站，清掉分析缓存（标记保留：用过/不要的记录还在）。返回删掉的文件名"""
    cfg = cfg or core.load_cfg()
    want = {str(c) for c in codes}
    files = [p for p in core.materials_dir(cfg).iterdir()
             if p.is_file() and p.suffix.lower() in EXT and parse_name(p)[1] in want]
    if not files:
        return []
    core.to_recycle_bin(files)
    idx = core.read_json(index_file(), {})
    for f in files:
        idx.pop(f.name, None)
        try:
            (core.DATA / "thumbs" / f"m_{f.name}.jpg").unlink()
        except OSError:
            pass
    core.write_json(index_file(), idx)
    log(f"素材已删除（在回收站）：{len(files)} 个")
    return [f.name for f in files]


def scan(cfg=None):
    """列出素材文件夹里的所有视频（不分析）"""
    cfg = cfg or core.load_cfg()
    d = core.materials_dir(cfg)
    import_folders(d)
    idx = core.read_json(index_file(), {})
    mk = marks()
    out = []
    for p in d.iterdir():
        if not p.is_file() or p.suffix.lower() not in EXT:
            continue
        author, code, w, h = parse_name(p)
        st = p.stat()
        a = idx.get(p.name) or {}
        if a.get("size") != st.st_size:
            a = {}
        e = mk.get(code, {})
        out.append({"file": p.name, "author": author, "code": code, "w": a.get("w") or w, "h": a.get("h") or h,
                    "size": st.st_size, "t": int(st.st_mtime), "mark": e.get("mark", ""), "used_in": e.get("used_in", ""),
                    "note": e.get("note", ""), "dur": a.get("dur"), "score": a.get("score"),
                    "look": a.get("look_avg"), "sharp": a.get("sharp_avg"), "analyzed": bool(a)})
    out.sort(key=lambda x: x["t"], reverse=True)
    return out


def probe(cfg, path):
    r = core.run([core.tool(cfg, "ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                  "stream=width,height,r_frame_rate:format=duration", "-of", "default=nw=1", str(path)],
                 text=True, encoding="utf-8", errors="replace")
    info = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
    num, _, den = (info.get("r_frame_rate") or "30/1").partition("/")
    try:
        fps = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    dur = info.get("duration")
    return {"w": int(info.get("width") or 0), "h": int(info.get("height") or 0), "fps": round(fps, 3),
            "dur": float(dur) if dur not in (None, "N/A") else 0.0}


def look_mask(rgb, look):
    """rgb: (N,H,W,3) uint8 → 每帧目标外观占比（题材关掉了颜色筛选就全算合格）"""
    if look.get("enabled") is False:
        return np.ones(rgb.shape[0], dtype=np.float32)
    x = rgb.astype(np.float32) / 255.0
    r, g, b = x[..., 0], x[..., 1], x[..., 2]
    mx, mn = x.max(-1), x.min(-1)
    d = mx - mn + 1e-6
    hue = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) * 60
    sat = np.where(mx > 0, (mx - mn) / (mx + 1e-6), 0)
    lo, hi = look.get("sat_range", [0.1, 0.55])
    ok = (mx >= look.get("val_min", 0.55)) & (sat >= lo) & (sat <= hi)
    hm = np.zeros_like(ok)
    for a, b2 in look.get("hue_ranges", [[330, 360], [0, 25]]):
        hm |= (hue >= a) & (hue <= b2)
    return (ok & hm).mean(axis=(1, 2))


def analyze_file(cfg, path, look):
    info = probe(cfg, path)
    cmd = [core.tool(cfg, "ffmpeg"), "-v", "error", "-i", str(path), "-an", "-vf",
           f"fps={AFPS},scale={AW}:{AH}:force_original_aspect_ratio=increase,crop={AW}:{AH}",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True, creationflags=core.NOWIN).stdout
    n = len(raw) // (AW * AH * 3)
    if n < 2:
        raise RuntimeError("读不出画面")
    rgb = np.frombuffer(raw[: n * AW * AH * 3], np.uint8).reshape(n, AH, AW, 3)
    gray = rgb.astype(np.float32).mean(-1)
    lap = (gray[:, 1:-1, 1:-1] * 4 - gray[:, :-2, 1:-1] - gray[:, 2:, 1:-1] - gray[:, 1:-1, :-2] - gray[:, 1:-1, 2:])
    sharp = lap.var(axis=(1, 2))
    motion = np.concatenate([[0.0], np.abs(np.diff(gray, axis=0)).mean(axis=(1, 2))])
    look_v = look_mask(rgb, look)
    # 转场：运动量远高于附近的中位数
    med = np.median(motion[1:]) if n > 2 else 0
    cuts = [round(i / AFPS, 2) for i in range(1, n) if motion[i] > max(18.0, med * 4)]
    short = min(info["w"], info["h"])
    res_score = 1.0 if short >= 1080 else 0.6 if short >= 720 else 0.2
    score = round(100 * (0.45 * res_score + 0.30 * min(float(np.median(sharp)) / 400, 1) + 0.25 * min(float(look_v.mean()) / 0.25, 1)))
    return {**info, "size": path.stat().st_size, "fps_a": AFPS,
            "sharp": [round(float(v), 1) for v in sharp], "motion": [round(float(v), 2) for v in motion],
            "look": [round(float(v), 3) for v in look_v], "cuts": cuts,
            "sharp_avg": round(float(np.median(sharp)), 1), "look_avg": round(float(look_v.mean()), 3), "score": score}


def analyze(limit=None, only_new=True):
    cfg = core.load_cfg()
    look = core.load_preset(cfg).get("look") or {}
    idx = core.read_json(index_file(), {})
    d = core.materials_dir(cfg)
    import_folders(d)
    files = [p for p in sorted(d.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
             if p.is_file() and p.suffix.lower() in EXT]
    todo = [p for p in files if not only_new or (idx.get(p.name) or {}).get("size") != p.stat().st_size]
    if limit:
        todo = todo[:limit]
    log(f"分析素材：共 {len(files)} 个，要分析 {len(todo)} 个")
    for i, p in enumerate(todo, 1):
        try:
            idx[p.name] = analyze_file(cfg, p, look)
            a = idx[p.name]
            log(f"  [{i}/{len(todo)}] {p.name[:60]}  {a['w']}x{a['h']} {a['dur']:.1f}s 分 {a['score']} 外观 {a['look_avg']:.2f}")
        except Exception as e:
            idx[p.name] = {"size": p.stat().st_size, "error": str(e)[:200]}
            log(f"  [{i}/{len(todo)}] {p.name[:60]} 分析失败：{e}")
        if i % 20 == 0:
            core.write_json(index_file(), idx)
    # 删掉已不存在的文件
    names = {p.name for p in files}
    idx = {k: v for k, v in idx.items() if k in names}
    core.write_json(index_file(), idx)
    return {"total": len(files), "analyzed": len(todo)}
