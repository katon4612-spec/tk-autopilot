"""从免版权曲库按关键词批量下载背景音乐（给「配乐裂变」用）。

来源：Openverse 官方公开接口（api.openverse.org，WordPress 基金会维护），
汇集 Jamendo、Freesound 等站的知识共享（CC）授权音频。

只下载允许商用、允许改编（裁剪、配到视频里）的授权：
- cc0：完全不用署名
- by / by-sa：要署名，裂变入队时自动在文案末尾加一行「Music: 歌名 by 作者 (CC BY)」
排除 nc（禁止商用）和 nd（禁止改编）。

每首的出处和授权记在音乐文件夹的 credits.json 里。遇到 429 限流就停。
"""
import re, time, requests

from . import core, variants
from .core import log

API = "https://api.openverse.org/v1/audio/"
UA = "TK-Autopilot/0.1 (+https://github.com/katon4612-spec/tk-autopilot)"
OK_LICENSES = {"cc0", "pdm", "by", "by-sa"}
NEED_CREDIT = {"by", "by-sa"}


def credits_path(cfg, folder=None):
    return variants.music_folder(cfg, folder) / "credits.json"


def load_credits(cfg, folder=None):
    return core.read_json(credits_path(cfg, folder), {})


def credit_line(c):
    if not c or c.get("license") not in NEED_CREDIT:
        return ""
    lic = "CC " + c["license"].upper() + (" " + c["license_version"] if c.get("license_version") else "")
    line = f"🎵 Music: {c.get('title', '')} by {c.get('creator', '')} ({lic})"
    if c.get("source") == "jamendo":         # Jamendo 接口条款：注明 Jamendo 是来源，并给出这首歌的页面链接
        line += f" via Jamendo {c.get('foreign_landing_url', '')}".rstrip()
    return line


def safe(s, n=40):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", s or "").strip()
    s = re.sub(r"\.(mp3|wav|ogg|flac|m4a)$", "", s, flags=re.I)
    return s[:n].strip() or "track"


def search(q, page=1, size=20):
    r = requests.get(API, params={"q": q, "license_type": "commercial,modification", "page": page,
                                  "page_size": size}, headers={"User-Agent": UA}, timeout=30)
    if r.status_code == 429:
        raise RuntimeError("曲库接口限流（429），稍后再试")
    r.raise_for_status()
    return r.json()


def fetch(keywords, n=20, min_sec=None, max_sec=300, folder=None, cc0_only=False):
    cfg = core.load_cfg()
    mc = cfg.get("music_fetch") or {}
    min_sec = mc.get("min_seconds", 15) if min_sec is None else min_sec
    mdir = variants.music_folder(cfg, folder)
    credits = load_credits(cfg, folder)
    have = {c.get("id") for c in credits.values()}
    allowed = {"cc0", "pdm"} if cc0_only else OK_LICENSES
    if isinstance(keywords, str):
        keywords = [k.strip() for k in re.split(r"[,，;；\n]", keywords) if k.strip()]
    got = []
    start = len([p for p in mdir.iterdir() if p.suffix.lower() in (".mp3", ".m4a", ".wav")])
    log(f"下载音乐：关键词 {keywords}，目标 {n} 首，时长 {min_sec}~{max_sec} 秒，授权 {'/'.join(sorted(allowed))}")
    for kw in keywords:
        page = 1
        while len(got) < n and page <= 5:
            try:
                data = search(kw, page)
            except RuntimeError as e:
                log(str(e))
                return finish(cfg, folder, credits, got)
            res = data.get("results") or []
            if not res:
                break
            for t in res:
                if len(got) >= n:
                    break
                lic = (t.get("license") or "").lower()
                dur = (t.get("duration") or 0) / 1000
                if lic not in allowed or t.get("id") in have or not t.get("url"):
                    continue
                if dur and (dur < min_sec or dur > max_sec):
                    continue
                name = f"{start + len(got) + 1:03d}_{safe(t.get('title'))}_{t['id'][:6]}.mp3"
                try:
                    r = requests.get(t["url"], headers={"User-Agent": UA}, timeout=60)
                    if r.status_code == 429:
                        log("音频站限流（429），停止")
                        return finish(cfg, folder, credits, got)
                    r.raise_for_status()
                    if len(r.content) < 20000:
                        continue
                    (mdir / name).write_bytes(r.content)
                except Exception as e:
                    log(f"  跳过 {t.get('title')}：{e}")
                    continue
                credits[name] = {k: t.get(k) for k in ("id", "title", "creator", "license", "license_version",
                                                       "license_url", "foreign_landing_url", "source")}
                credits[name]["keyword"] = kw
                have.add(t["id"])
                got.append(name)
                log(f"  [{len(got)}/{n}] {name}  ({lic} · {t.get('source')} · {int(dur)} 秒)")
                time.sleep(0.5)
            page += 1
            time.sleep(1)
        if len(got) >= n:
            break
    return finish(cfg, folder, credits, got)


JAMENDO_API = "https://api.jamendo.com/v3.0/tracks/"
CC_URL_RE = re.compile(r"creativecommons\.org/licenses/([a-z\-]+)/([\d.]+)")


def jamendo_license(url):
    """license_ccurl → (by / by-sa, 版本)；带 nc（禁止商用）或 nd（禁止改编）的返回 None"""
    m = CC_URL_RE.search(url or "")
    if not m:
        return None, ""
    lic = m.group(1).lower()
    return (lic, m.group(2)) if lic in ("by", "by-sa") else (None, "")


def fetch_jamendo(keywords, n=20, min_sec=None, max_sec=300, folder=None):
    """从 Jamendo 官方接口下载：要在设置里填自己注册的 client_id（devportal.jamendo.com）。
    Jamendo 接口免费用于非商业用途。只要作者允许下载、授权是 CC BY / CC BY-SA 的歌；
    发布时文案末尾自动署名：歌名、作者、授权、via Jamendo + 这首歌的页面链接。"""
    cfg = core.load_cfg()
    mc = cfg.get("music_fetch") or {}
    cid = (mc.get("jamendo_client_id") or "").strip()
    if not cid:
        raise RuntimeError("还没填 Jamendo client_id：到 devportal.jamendo.com 免费注册一个应用，把 Client ID 填进「设置」→「Jamendo」")
    min_sec = mc.get("min_seconds", 15) if min_sec is None else min_sec
    mdir = variants.music_folder(cfg, folder)
    credits = load_credits(cfg, folder)
    have = {c.get("id") for c in credits.values()}
    if isinstance(keywords, str):
        keywords = [k.strip() for k in re.split(r"[,，;；\n]", keywords) if k.strip()]
    got = []
    start = len([p for p in mdir.iterdir() if p.suffix.lower() in (".mp3", ".m4a", ".wav")])
    log(f"从 Jamendo 下载音乐：关键词 {keywords}，目标 {n} 首，时长 {int(min_sec)}~{int(max_sec)} 秒，只要 CC BY / CC BY-SA")
    for kw in keywords:
        offset = 0
        while len(got) < n and offset < 400:
            try:
                r = requests.get(JAMENDO_API, params={
                    "client_id": cid, "format": "json", "limit": 50, "offset": offset, "search": kw,
                    "durationbetween": f"{int(min_sec)}_{int(max_sec)}", "audiodlformat": "mp32",
                    "boost": "popularity_month"}, headers={"User-Agent": UA}, timeout=30)
                data = r.json()
            except Exception as e:
                log(f"Jamendo 接口出错：{e}")
                return finish(cfg, folder, credits, got)
            h = data.get("headers") or {}
            if h.get("code"):
                msg = {5: "client_id 不对，请检查设置里填的 Client ID", 6: "Jamendo 限流了，稍后再试"}.get(h["code"], h.get("error_message"))
                log(f"Jamendo 返回错误：{msg}")
                return finish(cfg, folder, credits, got)
            res = data.get("results") or []
            if not res:
                break
            for t in res:
                if len(got) >= n:
                    break
                lic, ver = jamendo_license(t.get("license_ccurl"))
                tid = f"jamendo:{t.get('id')}"
                if not lic or tid in have or not t.get("audiodownload_allowed") or not t.get("audiodownload"):
                    continue
                name = f"{start + len(got) + 1:03d}_{safe(t.get('name'))}_jm{t.get('id')}.mp3"
                try:
                    a = requests.get(t["audiodownload"], headers={"User-Agent": UA}, timeout=90)
                    a.raise_for_status()
                    if len(a.content) < 20000:
                        continue
                    (mdir / name).write_bytes(a.content)
                except Exception as e:
                    log(f"  跳过 {t.get('name')}：{e}")
                    continue
                credits[name] = {"id": tid, "title": t.get("name"), "creator": t.get("artist_name"), "license": lic,
                                 "license_version": ver, "license_url": t.get("license_ccurl"),
                                 "foreign_landing_url": t.get("shareurl"), "source": "jamendo", "keyword": kw}
                have.add(tid)
                got.append(name)
                log(f"  [{len(got)}/{n}] {name}  (CC {lic.upper()} {ver} · {t.get('artist_name')} · {t.get('duration')} 秒)")
                time.sleep(0.5)
            offset += 50
            time.sleep(1)
        if len(got) >= n:
            break
    return finish(cfg, folder, credits, got)


def finish(cfg, folder, credits, got):
    core.write_json(credits_path(cfg, folder), credits)
    log(f"下载完成：{len(got)} 首，出处和授权记在 credits.json")
    return {"downloaded": got, "dir": str(variants.music_folder(cfg, folder))}
