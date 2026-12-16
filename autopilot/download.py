"""素材下载：用 yt-dlp 下载 links/ 里所有链接文件中的视频到素材文件夹。已下载的记在 archive.txt，不会重复下。"""
import pathlib, subprocess, sys

from . import core
from .core import log


def run(files=None):
    cfg = core.load_cfg()
    dc = cfg.get("download") or {}
    links = core.links_dir(cfg)
    out = core.materials_dir(cfg)
    files = [pathlib.Path(f) for f in files] if files else sorted(links.glob("20*.txt"))
    if not files:
        log("links/ 里没有链接文件，先搜集素材")
        return {"files": 0}
    cookies = dc.get("cookies_file") or ""
    if not cookies and dc.get("use_collector_cookies", True):
        try:
            from . import collect
            p = collect.export_cookies(core.DATA / "browser" / "ig_cookies.txt")
            cookies = str(p) if p else ""
        except Exception as e:
            log(f"  导出 Instagram Cookie 失败（不带 Cookie 继续）：{e}")
    ffmpeg = pathlib.Path(core.tool(cfg, "ffmpeg")).parent
    before = {p.name for p in out.iterdir()}
    for f in files:
        log(f"下载 {f.name}")
        args = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--windows-filenames", "--no-colors",
                "--newline", "--encoding", "utf-8", "--socket-timeout", "25", "--retries", "2",
                "--sleep-interval", str(dc.get("sleep_min", 3)), "--max-sleep-interval", str(dc.get("sleep_max", 8)),
                "--ffmpeg-location", str(ffmpeg), "-P", str(out),
                "-o", "%(title).150B [%(id)s] %(width)sx%(height)s.%(ext)s",
                "-f", "bv*+ba/b", "--merge-output-format", "mp4/mkv",
                "--download-archive", str(links / "archive.txt"), "-a", str(f)]
        if cookies:
            args += ["--cookies", cookies]
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="replace", creationflags=core.NOWIN)
        for line in p.stdout:
            line = line.rstrip()
            if line and not line.startswith("[download]  ") or "Destination" in line or "100%" in line:
                log("  " + line[:200])
        p.wait()
    new = [n for n in (p.name for p in out.iterdir()) if n not in before]
    log(f"下载完成：新增 {len(new)} 个文件")
    return {"files": len(files), "new": len(new)}
