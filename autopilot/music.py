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
    return f"🎵 Music: {c.get('title', '')} by {c.get('creator', '')} ({lic})"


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


def finish(cfg, folder, credits, got):
    core.write_json(credits_path(cfg, folder), credits)
    log(f"下载完成：{len(got)} 首，出处和授权记在 credits.json")
    return {"downloaded": got, "dir": str(variants.music_folder(cfg, folder))}
