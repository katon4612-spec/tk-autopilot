"""环境检查：装好之后跑一次 `python -m autopilot doctor`，有问题会说怎么修。"""
import importlib, shutil, sys

from . import core


def run():
    ok = True

    def line(good, what, fix=""):
        nonlocal ok
        ok &= good
        print(f"[{' OK ' if good else '缺少'}] {what}" + ("" if good else f"\n       → {fix}"))

    line(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}", "需要 Python 3.10 以上")
    for mod, pip in (("playwright", "playwright"), ("yt_dlp", "yt-dlp"), ("numpy", "numpy"), ("PIL", "pillow"), ("requests", "requests")):
        try:
            importlib.import_module(mod)
            line(True, f"Python 包 {pip}")
        except ImportError:
            line(False, f"Python 包 {pip}", "双击 install.cmd，或运行 pip install -r requirements.txt")
    cfg = core.load_cfg()
    for t in ("ffmpeg", "ffprobe"):
        p = (cfg.get("tools") or {}).get(t) or shutil.which(t)
        line(bool(p), f"{t}：{p or '没找到'}", "运行 winget install Gyan.FFmpeg，装完重开窗口；或在 data/config.json 的 tools 里填路径")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            b.close()
        line(True, "Chromium 浏览器内核")
    except Exception as e:
        line(False, f"Chromium 浏览器内核（{str(e).splitlines()[0][:80]}）", "运行 python -m playwright install chromium")
    try:
        pr = core.load_preset(cfg)
        line(True, f"题材预设：{cfg.get('preset')}（{pr.get('title', '')}）")
    except Exception as e:
        line(False, "题材预设", str(e))
    music = [p for p in core.music_dir(cfg).iterdir() if p.suffix.lower() in (".m4a", ".mp3", ".wav", ".aac", ".flac")]
    if music:
        line(True, f"配乐：{music[0].name}（{core.music_dir(cfg)}）")
    else:
        print(f"[提示] 配乐：没放固定配乐，剪辑时自动用免版权曲库的歌（想固定用某首歌，放进 {core.music_dir(cfg)}）")
    line(bool(cfg.get("accounts")), f"账号：{len(cfg.get('accounts', []))} 个", "在面板「账号管理」里新建账号并登录")
    print(f"\n数据目录：{core.DATA}")
    print("全部正常" if ok else "有缺项，按上面的提示处理（缺账号不影响剪辑等其它功能）")
    return ok
