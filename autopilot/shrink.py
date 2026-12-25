"""压缩：限制成片码率，上传快很多。

- 新出的成片：渲染时就加码率上限（rate_args）
- 已有的大视频：发布前自动压一份小的放在 data/cache/upload/，原文件不动；发布成功后删掉小的
设置：config 的 compress = {"enabled": true, "mbps": 8}（8 Mbps ≈ 每 15 秒 15MB）
"""
import hashlib, json, shutil, subprocess, time

from . import core
from .core import log

KEEP_DAYS = 3


def conf(cfg):
    c = cfg.get("compress") or {}
    try:
        mbps = min(max(float(c.get("mbps") or 8), 2), 50)
    except (TypeError, ValueError):
        mbps = 8.0
    return bool(c.get("enabled", True)), mbps


def rate_args(cfg):
    """给 libx264 -crf 渲染加的码率上限"""
    on, mbps = conf(cfg)
    return ["-maxrate", f"{mbps:g}M", "-bufsize", f"{mbps * 2:g}M"] if on else []


def cache_dir():
    return core.DATA / "cache" / "upload"


def _slot(video, mbps):
    st = video.stat()
    key = hashlib.md5(f"{video.resolve()}|{st.st_size}|{st.st_mtime_ns}|{mbps:g}".encode("utf-8")).hexdigest()[:12]
    return cache_dir() / key / (video.stem + ".mp4")       # 文件名和原片一样，TikTok 上看不出区别


def probe(cfg, path):
    r = core.run([core.tool(cfg, "ffprobe"), "-v", "error", "-show_entries",
                  "format=duration:stream=codec_type,color_transfer", "-of", "json", str(path)],
                 text=True, encoding="utf-8", errors="replace", timeout=60)
    j = json.loads(r.stdout or "{}")
    v = next((s for s in j.get("streams") or [] if s.get("codec_type") == "video"), None)
    dur = float((j.get("format") or {}).get("duration") or 0)
    if not v or dur <= 0:
        raise RuntimeError("读不出视频信息")
    return {"dur": dur, "hdr": v.get("color_transfer") in ("smpte2084", "arib-std-b67"),
            "mbps": path.stat().st_size * 8 / dur / 1e6}


def prune():
    for d in cache_dir().glob("*"):
        try:
            if d.is_dir() and time.time() - d.stat().st_mtime > KEEP_DAYS * 86400:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def for_upload(cfg, video):
    """返回要上传的文件：太大就压一份小的，不用压或压不了就用原片"""
    on, mbps = conf(cfg)
    if not on or not video.exists():
        return video
    tmp = None
    try:
        out = _slot(video, mbps)
        if out.exists():
            return out
        prune()
        info = probe(cfg, video)
        if info["mbps"] <= mbps * 1.25:
            return video
        if info["hdr"]:
            log(f"  {video.name} 是 HDR 视频，压缩会变色，直接传原片")
            return video
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name("part.mp4")
        t0 = time.time()
        log(f"  压缩 {video.name}（{video.stat().st_size / 1048576:.0f}MB）…")
        r = core.run([core.tool(cfg, "ffmpeg"), "-y", "-v", "error", "-i", str(video), "-map", "0:v:0", "-map", "0:a:0?",
                      "-vf", "scale='if(gt(iw,ih),-2,trunc(min(1080,iw)/2)*2)':'if(gt(iw,ih),trunc(min(1080,ih)/2)*2,-2)'",
                      "-c:v", "libx264", "-preset", "fast", "-crf", "20", *rate_args(cfg), "-pix_fmt", "yuv420p",
                      "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)],
                     text=True, encoding="utf-8", errors="replace", timeout=1200)
        if r.returncode != 0 or not tmp.exists():
            raise RuntimeError((r.stderr or "ffmpeg 出错").strip()[-200:])
        if abs(probe(cfg, tmp)["dur"] - info["dur"]) > 0.5:
            raise RuntimeError("压出来的时长不对")
        if tmp.stat().st_size >= video.stat().st_size:
            raise RuntimeError("压完没有变小")
        tmp.replace(out)
        log(f"  压缩完成：{video.stat().st_size / 1048576:.0f}MB → {out.stat().st_size / 1048576:.0f}MB（{time.time() - t0:.0f} 秒，原文件没动）")
        return out
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        log(f"  压缩没成功，改传原片：{str(e)[:200]}")
        if tmp:
            shutil.rmtree(tmp.parent, ignore_errors=True)
        return video


def done(cfg, video):
    """发布成功后删掉压缩出来的那份"""
    try:
        shutil.rmtree(_slot(video, conf(cfg)[1]).parent, ignore_errors=True)
    except OSError:
        pass
