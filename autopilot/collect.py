"""素材搜集：在 Instagram 上找题材相关的原创爆款 reel，写成当天的链接文件，交给下载器。

- 用一个单独的浏览器资料夹（data/browser/instagram），第一次用 `python -m autopilot login instagram`
  打开窗口，自己登录 Instagram（密码、验证码都自己填）。
- 只读页面：不点赞、不关注、不收藏、不评论。遇到 429 / 操作受限立即停。
- 判断规则来自题材预设（presets/*.json 的 collect 和 look 部分）。
"""
import html as _html, io, random, re, time

from . import core
from .core import log

PROFILE = core.DATA / "browser" / "instagram"
def state_dir():
    """搜集记录按题材分开：data/collect 或 data/topics/<题材>/collect"""
    d = core.tdata() / "collect"
    d.mkdir(parents=True, exist_ok=True)
    return d


CODE_RE = re.compile(r"/(?:reel|p)/([A-Za-z0-9_-]{6,})/")


class RateLimited(Exception):
    pass


# ---------------- 浏览器 ----------------
def open_context(pw, headless=False):
    PROFILE.mkdir(parents=True, exist_ok=True)
    return pw.chromium.launch_persistent_context(str(PROFILE), headless=headless, viewport={"width": 1280, "height": 900},
                                                 locale="en-US")


def logged_in(ctx):
    return any(c["name"] == "sessionid" and "instagram.com" in c["domain"] for c in ctx.cookies())


def cmd_login():
    """打开窗口让用户自己登录 Instagram，关掉窗口即结束"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        ctx = open_context(pw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded")
        log("已打开 Instagram 登录页：请在窗口里自己登录，登录好后直接关掉窗口")
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
        ok = logged_in(ctx)
        try:
            ctx.close()
        except Exception:
            pass
    log("Instagram 已登录" if ok else "没检测到登录（没有 sessionid），下次搜集前再登录一次")
    return ok


def export_cookies(dest):
    """把搜集用浏览器里的 Instagram Cookie 导成 Netscape 格式，给 yt-dlp 用"""
    from playwright.sync_api import sync_playwright
    if not PROFILE.exists():
        return None
    with sync_playwright() as pw:
        ctx = open_context(pw, headless=True)
        cookies = [c for c in ctx.cookies() if "instagram.com" in c["domain"]]
        ctx.close()
    if not cookies:
        return None
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        dom = c["domain"]
        lines.append("\t".join([dom, "TRUE" if dom.startswith(".") else "FALSE", c.get("path", "/"),
                                "TRUE" if c.get("secure") else "FALSE", str(int(c.get("expires") or 0) if (c.get("expires") or 0) > 0 else 0),
                                c["name"], c["value"]]))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


# ---------------- 解析 ----------------
def parse_count(s):
    s = s.replace(",", "").strip()
    mult = 1
    if s[-1:] in "KkMm万":
        mult = {"k": 1e3, "m": 1e6, "万": 1e4}[s[-1].lower()]
        s = s[:-1]
    try:
        return int(float(s) * mult)
    except ValueError:
        return 0


def meta(h, prop):
    m = re.search(r'<meta[^>]+property="%s"[^>]+content="([^"]*)"' % re.escape(prop), h) or \
        re.search(r'<meta[^>]+content="([^"]*)"[^>]+property="%s"' % re.escape(prop), h)
    return _html.unescape(m.group(1)) if m else ""


def parse_post(code, h):
    url = meta(h, "og:url")
    desc = meta(h, "og:description")
    m = re.search(r"instagram\.com/([^/]+)/(reel|p)/", url)
    author, kind = (m.group(1), m.group(2)) if m else ("", "")
    likes = 0
    lm = re.match(r"\s*([\d.,]+[KkMm万]?)\s+likes", desc) or re.search(r"いいね！([\d.,]+[KkMm万]?)件", desc) \
        or re.search(r"좋아요\s*([\d.,]+[KkMm만]?)", desc)
    if lm:
        likes = parse_count(lm.group(1).replace("만", "万"))
    cap = ""
    cm = re.search(r':\s*"(.*)', desc, re.S)
    if cm:
        cap = cm.group(1).rstrip('"').strip()
    return {"code": code, "author": author, "is_video": kind == "reel", "likes": likes, "caption": cap[:300],
            "image": meta(h, "og:image"), "url": f"https://www.instagram.com/p/{code}/"}


def look_score(img_bytes, look):
    """缩略图里「目标外观」像素占比（默认：粉/白粉色）。只是粗筛，拿不准的交给人或 AI 看"""
    if look.get("enabled") is False:
        return 1.0
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("HSV").resize((96, 96))
    lo_s, hi_s = look.get("sat_range", [0.1, 0.55])
    vmin = look.get("val_min", 0.55)
    ranges = look.get("hue_ranges", [[330, 360], [0, 25]])
    hit = 0
    px = list(im.getdata())
    for h, s, v in px:
        hd, sf, vf = h * 360 / 255, s / 255, v / 255
        if vf >= vmin and lo_s <= sf <= hi_s and any(a <= hd <= b for a, b in ranges):
            hit += 1
    return round(hit / len(px), 3)


# ---------------- 主流程 ----------------
def gather_codes(page, url, scrolls):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)
    if "/accounts/login" in page.url:
        raise RuntimeError("Instagram 没登录：先运行 `python -m autopilot login instagram`（或面板里点「登录 Instagram」）")
    codes = []
    for _ in range(scrolls + 1):
        for href in page.eval_on_selector_all("a[href]", "els=>els.map(e=>e.getAttribute('href'))"):
            m = CODE_RE.search(href or "")
            if m and m.group(1) not in codes:
                codes.append(m.group(1))
        page.mouse.wheel(0, 2400)
        page.wait_for_timeout(1500 + random.randint(0, 800))
    return codes


def fetch_post(ctx, code):
    r = ctx.request.get(f"https://www.instagram.com/p/{code}/", timeout=30000)
    if r.status == 429:
        raise RateLimited("Instagram 返回 429（请求太多）")
    if r.status >= 400:
        return None
    return parse_post(code, r.text())


def judge(p, preset, good_set):
    c = preset["collect"]
    low_cap = p["caption"].lower()
    if not p["is_video"]:
        return False, "不是视频"
    if p["author"].lower() in {x.lower() for x in c.get("blacklist", [])}:
        return False, "转载号"
    if any(k in low_cap for k in c.get("credit_markers", [])):
        return False, "文案标注别人拍摄（转载）"
    look_ok = p.get("look", 0) >= c.get("min_target_look", 0.1)
    if p["author"].lower() in good_set:
        return (True, "好博主·不看赞") if look_ok else (False, "画面不像目标外观")
    if p["likes"] >= c.get("min_likes", 50000):
        return True, "爆款"
    if look_ok and p["likes"] >= c.get("min_likes_target_look", 20000):
        return True, "目标外观·爆款"
    return False, f"点赞 {p['likes']} 不够"


def sources(preset):
    c = preset["collect"]
    out = [("creator", u, f"https://www.instagram.com/{u}/reels/") for u in c.get("good_creators", [])]
    out += [("creator", u, f"https://www.instagram.com/{u}/reels/") for u in c.get("other_creators", [])]
    out += [("keyword", k, f"https://www.instagram.com/explore/search/keyword/?q=%23{k}") for k in c.get("keywords", [])]
    return out


def run(target=None, max_checks=None):
    from playwright.sync_api import sync_playwright
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    cc = cfg.get("collect") or {}
    target = target or cc.get("daily_target", 100)
    max_checks = max_checks or cc.get("max_checks", 400)
    seen = core.read_json(state_dir() / "seen.json", {})
    collected = core.read_json(state_dir() / "collected.json", {})
    good_set = {x.lower() for x in preset["collect"].get("good_creators", [])}
    srcs = sources(preset)
    rot = core.read_json(state_dir() / "rotation.json", {"next": 0})
    # 好博主每天都看；其它来源从上次停下的地方轮换
    n_good = len(preset["collect"].get("good_creators", []))
    rest = srcs[n_good:]
    start = rot.get("next", 0) % max(len(rest), 1)
    order = srcs[:n_good] + rest[start:] + rest[:start]
    got, checked, stopped, used_src = [], 0, "", []
    look = preset.get("look") or {}
    with sync_playwright() as pw:
        ctx = open_context(pw, headless=cc.get("headless", False))
        try:
            if not logged_in(ctx):
                raise RuntimeError("Instagram 没登录：先运行 `python -m autopilot login instagram`（或面板里点「登录 Instagram」）")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for kind, name, url in order:
                if len(got) >= target or checked >= max_checks:
                    break
                used_src.append(name)
                try:
                    codes = gather_codes(page, url, cc.get("scrolls_per_page", 6))
                except RuntimeError:
                    raise
                except Exception as e:
                    log(f"  打开 {name} 失败：{e}")
                    continue
                new = [c for c in codes if c not in collected and (c not in seen or (kind == "creator" and name.lower() in good_set and not seen[c].get("look_checked")))]
                log(f"{name}：页面上 {len(codes)} 条，新的 {len(new)} 条")
                for code in new:
                    if len(got) >= target or checked >= max_checks:
                        break
                    checked += 1
                    p = fetch_post(ctx, code)
                    time.sleep(cc.get("pause_seconds", 1.2) + random.random())
                    if not p:
                        seen[code] = {"at": core.today(), "why": "打不开"}
                        continue
                    if p["is_video"] and p["image"]:
                        try:
                            r = ctx.request.get(p["image"], timeout=20000)
                            if r.ok:
                                p["look"] = look_score(r.body(), look)
                        except Exception:
                            pass
                    ok, why = judge(p, preset, good_set)
                    seen[code] = {"at": core.today(), "why": why, "look_checked": True}
                    if ok:
                        p.update({"why": why, "source": name, "date": core.today()})
                        got.append(p)
                        collected[code] = {k: p[k] for k in ("author", "likes", "look", "why", "date") if k in p}
                        log(f"  ✔ {code} @{p['author']} 赞 {p['likes']} 外观 {p.get('look', 0):.2f}（{why}）")
            if rest:
                rot["next"] = (start + max(0, len(used_src) - n_good)) % max(len(rest), 1)
        except RateLimited as e:
            stopped = str(e)
            log(f"遇到限流，立即停止：{e}")
            core.alert("素材搜集", f"Instagram 限流，今天只收到 {len(got)} 条", "warn", toast=False)
        finally:
            core.write_json(state_dir() / "seen.json", seen)
            core.write_json(state_dir() / "collected.json", collected)
            core.write_json(state_dir() / "rotation.json", rot)
            try:
                ctx.close()
            except Exception:
                pass
    return save_results(cfg, preset, got, checked, stopped)


def save_results(cfg, preset, got, checked, stopped):
    got.sort(key=lambda p: (-(p.get("look", 0) >= preset["collect"].get("min_target_look", 0.1)), -p["likes"]))
    day = core.today()
    core.write_json(state_dir() / f"{day}.json", core.read_json(state_dir() / f"{day}.json", []) + got)
    if got:
        f = core.links_dir(cfg) / f"{day}.txt"
        with open(f, "a", encoding="utf-8", newline="") as fh:
            for p in got:
                fh.write(p["url"] + "\r\n")
    rep = core.tdata() / "reports"
    rep.mkdir(exist_ok=True)
    thr = preset["collect"].get("min_target_look", 0.1)
    lines = [f"# 素材搜集 {day}", "",
             f"检查 {checked} 条，收 {len(got)} 条（目标外观 {sum(1 for p in got if p.get('look', 0) >= thr)} 条）"
             + (f"；{stopped}" if stopped else ""), "",
             "| # | 链接 | 博主 | 点赞 | 外观分 | 原因 | 文案开头 |", "|---|---|---|---|---|---|---|"]
    for i, p in enumerate(got, 1):
        lines.append(f"| {i} | {p['url']} | {p['author']} | {p['likes']} | {p.get('look', 0):.2f} | {p['why']} | "
                     f"{p['caption'][:40].replace('|', '/').replace(chr(10), ' ')} |")
    lines += ["", "```", *[p["url"] for p in got], "```"]
    (rep / f"collect_{day}.md").write_text("\n".join(lines), encoding="utf-8")
    log(f"搜集完成：检查 {checked} 条，收 {len(got)} 条，链接写进 links/{day}.txt")
    return {"checked": checked, "got": len(got), "stopped": stopped}


def add_links(urls):
    """手动或 AI 智能体找到的链接，直接写进今天的链接文件"""
    cfg = core.load_cfg()
    f = core.links_dir(cfg) / f"{core.today()}.txt"
    have = set(f.read_text(encoding="utf-8").split()) if f.exists() else set()
    n = 0
    with open(f, "a", encoding="utf-8", newline="") as fh:
        for u in urls:
            u = u.strip()
            if u.startswith("http") and u not in have:
                fh.write(u + "\r\n")
                have.add(u)
                n += 1
    log(f"写入 {n} 条链接到 {f.name}")
    return n
