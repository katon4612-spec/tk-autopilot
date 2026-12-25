"""发布：打开账号的浏览器环境，在 TikTok Studio 上传成片、填文案、选可见范围/定时，然后发布。

  python -m autopilot check <账号名>              打开环境，确认已登录，同步作品数据，补发置顶评论
  python -m autopilot publish                    演练：每个启用的账号取下一条，停在发布按钮前
  python -m autopilot publish --live             正式：每个账号按每日上限发布
  python -m autopilot publish --item <id> [--live]
数据：data/config.json（账号）、data/queue.json（队列）、data/logs/（日志、截图、运行状态）。
"""
import datetime, json, re, sys, time, traceback, uuid

from . import core, shrink
from .core import log, now, today, read_json, write_json, LOGS, SHOTS, load_cfg
from .browsers import with_env, safe

QUEUE_FILE = core.DATA / "queue.json"
UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=webapp"


def load_queue():
    q = read_json(QUEUE_FILE, [])
    changed = False
    for it in q:
        if not it.get("id"):
            it["id"] = uuid.uuid4().hex[:8]; changed = True
        it.setdefault("status", "pending")
    if changed:
        write_json(QUEUE_FILE, q)
    return q


def save_item(item):
    """只更新一条（避免覆盖面板同时做的修改）"""
    q = load_queue()
    for i, it in enumerate(q):
        if it["id"] == item["id"]:
            q[i] = {**it, **item}
    write_json(QUEUE_FILE, q)


def posted_today(q, account):
    return sum(1 for it in q if it.get("account") == account and (it.get("posted_at") or "").startswith(today()))


# ---------------- TikTok Studio 页面操作 ----------------
def shot(page, tag):
    name = f"{now():%Y%m%d_%H%M%S}_{tag}.png"
    try:
        page.screenshot(path=str(SHOTS / name))
        return name
    except Exception:
        return None


def open_upload(ctx):
    from playwright.sync_api import TimeoutError as PWTimeout
    page = ctx.new_page()
    resp = page.goto(UPLOAD_URL, wait_until="domcontentloaded", timeout=90000)
    if resp is not None and resp.status in (403, 429):
        raise NoRetry(f"TikTok 拒绝了这条线路的 IP（{resp.status}）：这个 IP 被风控或请求太频繁。"
                      "到「IP 库」检测一下，换一条线路，或者过几小时再发")
    try:
        page.wait_for_selector('input[type="file"]', state="attached", timeout=45000)
        return page, True
    except PWTimeout:
        return page, False


def click_button(page, names):
    for t in names:
        loc = page.get_by_role("button", name=t, exact=False)
        try:
            if loc.count() and loc.first.is_visible() and loc.first.is_enabled():
                loc.first.click(timeout=2000)
                return t
        except Exception:
            pass
    return None


# 只点不改设置的按钮（简体 / 繁体 / 英文）。内容检查弹窗点「取消」：不替用户开启或改设置
DISMISS = ["Got it", "Skip", "Done", "OK", "Not now", "Cancel", "Close", "Maybe later",
           "知道了", "我知道了", "跳过", "略過", "完成", "好", "暂时不", "暫時不要", "以后再说", "以後再說", "稍后", "稍後",
           "取消", "关闭", "關閉"]
POPUPS = ('[data-floating-ui-portal], div[role="dialog"], div[role="alertdialog"], .react-joyride__tooltip')
CLOSE_ICONS = ('[aria-label="Close"], [aria-label="close"], [aria-label="關閉"], [aria-label="关闭"], '
               'button[class*="close" i], div[class*="close" i][role="button"]')


def _dismiss_in(box):
    """在一个弹窗里找「知道了/取消/关闭」这类按钮点掉，返回点了哪个"""
    for t in DISMISS:
        for loc in (box.get_by_role("button", name=t, exact=True), box.get_by_text(t, exact=True)):
            try:
                n = min(loc.count(), 3)
                for k in range(n):
                    el = loc.nth(k)
                    if el.is_visible():
                        el.click(timeout=3000)
                        return t
            except Exception:
                pass
    return None


def friendly_error(e):
    """队列里只留一句看得懂的原因（完整的 Playwright 调用记录在日志里）"""
    if isinstance(e, NoRetry):
        return str(e)[:300]
    msg = str(e).split("Call log:")[0].strip()
    full = str(e)
    if "intercepts pointer events" in full:
        return "页面上的弹窗挡住了按钮（" + msg[:80] + "）。更新到最新版会自动关掉弹窗，然后点「发布」重试"
    if "has been closed" in full:
        return "发布中途浏览器窗口被关掉了（手动关了或被安全软件关了）。点「发布」重试，发布时别关那个窗口"
    if "Timeout" in full:
        return "等页面超时了（" + msg[:80] + "），可能网络慢或页面改版。点「发布」重试，还不行就截运行日志发给开发者"
    return msg[:300]


def dismiss_popups(page, rounds=6):
    """关掉 TikTok Studio 的提示弹窗（新功能介绍、内容检查提示等）。只点「知道了/暂不/取消/关闭」这类不改设置的按钮。
    同时会有好几个弹窗叠着（比如「開啟自動內容檢查？」和「已新增編輯功能」），一个个关。"""
    last = None
    for _ in range(rounds):
        boxes = page.locator(POPUPS)
        try:
            vis = [boxes.nth(k) for k in range(min(boxes.count(), 10))]   # 弹窗外壳常常 0 尺寸，看里面的按钮可不可见
        except Exception:
            vis = []
        hit, text = None, ""
        for box in vis:
            try:
                text = " ".join(box.inner_text(timeout=2000).split())[:120]
            except Exception:
                text = ""
            if not text:
                continue
            hit = _dismiss_in(box)
            if not hit and last == text:          # 上一轮按 Esc 没关掉：点右上角的 ×
                try:
                    x = box.locator(CLOSE_ICONS)
                    if x.count() and x.first.is_visible():
                        x.first.click(timeout=3000)
                        hit = "×"
                except Exception:
                    pass
            if hit:
                break
        overlay = page.locator('div.TUXModal-overlay[data-transition-status="open"], .react-joyride__overlay')
        try:
            has_overlay = overlay.count() > 0 and overlay.first.is_visible()
        except Exception:
            has_overlay = False
        if not hit:
            if not has_overlay:
                return
            page.keyboard.press("Escape")
            hit = "Esc"
            if last == text and page.locator('.react-joyride__overlay').count():
                try:
                    page.locator('.react-joyride__overlay').first.click(timeout=3000, force=True)
                except Exception:
                    pass
        log(f"  关掉弹窗（{hit}）：{text or '遮罩层'}")
        last = text
        page.wait_for_timeout(1200)


def click_through(page, loc, tries=4):
    """点一个元素；被弹窗挡住就先关弹窗再点"""
    for k in range(tries):
        try:
            loc.click(timeout=8000)
            return
        except Exception as e:
            if "intercepts pointer events" not in str(e) and "Timeout" not in str(e):
                raise
            log("  被弹窗挡住了，先关弹窗")
            dismiss_popups(page)
    loc.click(timeout=8000, force=True)


def fill_caption(page, caption):
    ed = page.locator('div[contenteditable="true"]').first
    ed.wait_for(state="visible", timeout=180000)
    page.wait_for_timeout(2500)
    dismiss_popups(page)
    click_through(page, ed)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    page.wait_for_timeout(500)
    for i, line in enumerate(caption.split("\n")):
        if i:
            page.keyboard.press("Shift+Enter")
        words = line.split(" ")
        for j, w in enumerate(words):
            page.keyboard.type(w, delay=35)
            if w.startswith("#") or w.startswith("@"):
                page.wait_for_timeout(1300)      # 等联想框
                page.keyboard.press("Escape")    # 不选联想
            if j < len(words) - 1:
                page.keyboard.type(" ", delay=35)
    page.wait_for_timeout(800)


EVERYONE = ["Everyone", "所有人", "公开", "公開"]       # 「谁可以看」的「所有人」：英文 / 简体 / 繁体界面


def set_visibility(page, want=None):
    """「Who can see this post / 哪些人可以查看此貼文」明确选成所有人（界面是英文、简体还是繁体都行）"""
    wants = [want] if want else EVERYONE
    box = page.locator('[data-e2e="video_visibility_container"]')
    box.wait_for(state="attached", timeout=60000)
    trig = box.locator('button[role="combobox"]').first
    trig.scroll_into_view_if_needed()
    cur = " ".join(trig.inner_text().split())
    if cur not in wants:
        click_through(page, trig)
        page.wait_for_timeout(800)
        clicked = False
        for w in wants:
            for opt in (page.get_by_role("option", name=w, exact=True),
                        page.locator('[role="listbox"], [role="dialog"]').get_by_text(w, exact=True)):
                try:
                    if opt.count() and opt.first.is_visible():
                        opt.first.click(timeout=5000)
                        clicked = True
                        break
                except Exception:
                    pass
            if clicked:
                break
        if not clicked:
            opts = " / ".join(" ".join(x.split()) for x in page.locator('[role="option"]').all_inner_texts()[:6])
            page.keyboard.press("Escape")
            raise RuntimeError(f"可见范围的选项里没找到「所有人」（看到的选项：{opts or '无'}）")
        page.wait_for_timeout(800)
        cur = " ".join(trig.inner_text().split())
    if cur not in wants:
        raise RuntimeError(f"可见范围没能设成所有人（现在是 {cur}）")
    log(f"  可见范围：{cur}")


# ---------------- TikTok 自带定时发布 ----------------
def ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def schedule_target(page, hhmm, day_offset=0):
    """按浏览器本地时区（环境指纹已按代理 IP 对齐，美国 IP 就是美国时间）算出要定的时刻"""
    h, m = (int(x) for x in hhmm.split(":"))
    m = m - m % 5
    return page.evaluate("""([h,m,off])=>{const n=new Date();let t=new Date(n.getFullYear(),n.getMonth(),n.getDate(),h,m);
        if(t.getTime()<n.getTime()+20*60000)t.setDate(t.getDate()+1);t.setDate(t.getDate()+off);
        return {y:t.getFullYear(),mo:t.getMonth(),d:t.getDate(),h:t.getHours(),mi:t.getMinutes(),dow:t.getDay(),ts:t.getTime(),
                tz:Intl.DateTimeFormat().resolvedOptions().timeZone}}""", [h, m, day_offset])


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def set_schedule(page, hhmm, day_offset=0):
    """「When to post」选 Schedule，并选好日期和时间。返回目标时刻信息"""
    t = schedule_target(page, hhmm, day_offset)
    box = page.locator('[data-e2e="schedule_container"]')
    box.scroll_into_view_if_needed()
    box.locator('input[name="postSchedule"][value="schedule"]').locator("xpath=..").click()
    page.wait_for_timeout(1500)
    allow = page.get_by_role("button", name=re.compile(r"^\s*(Allow|允许|允許)\s*$"))
    if allow.count() and allow.first.is_visible():     # 「允许视频先存到 TikTok 服务器再定时发」，用户已同意
        allow.first.click()
        log("  定时发布授权：Allow")
        page.wait_for_timeout(1500)
    # 日期
    dcb = page.get_by_label("Select date").first
    if not dcb.count():
        raise NoRetry("TikTok 定时发布目前只支持英文界面：把这个账号的 TikTok 语言改成 English，或者在「定时」页关掉「TikTok 定时」")
    dcb.click()
    page.wait_for_timeout(800)
    pop = page.locator(f'[id="{dcb.get_attribute("aria-controls")}"]')
    for _ in range(12):
        title = " ".join(pop.locator(".DatePicker__title").inner_text().split())
        if title == f"{MONTHS[t['mo']]} {t['y']}":
            break
        pop.get_by_label("Next month").click()
        page.wait_for_timeout(400)
    day = pop.locator(f'button[aria-label="{DAYS[t["dow"]]}, {MONTHS[t["mo"]]} {ordinal(t["d"])}, {t["y"]}"]')
    if not day.count() or day.first.get_attribute("data-disabled") == "true":
        raise RuntimeError(f"TikTok 不允许定在 {t['mo'] + 1}月{t['d']}日（可能超过可预约的天数）")
    day.first.click()
    page.wait_for_timeout(800)
    # 时间
    tcb = page.get_by_label("Select time").first
    if tcb.get_attribute("aria-expanded") != "true":
        tcb.click()
        page.wait_for_timeout(800)
    tpop = page.locator(f'[id="{tcb.get_attribute("aria-controls")}"]')
    for lab in (f"Hours {t['h']:02d}", f"Minutes {t['mi']:02d}"):
        opt = tpop.locator(f'button[aria-label="{lab}"]').first
        opt.scroll_into_view_if_needed()
        opt.click()
        page.wait_for_timeout(500)
    page.keyboard.press("Escape")
    page.wait_for_timeout(600)
    want_d = f"{MONTHS[t['mo']][:3]} {t['d']}, {t['y']}"
    want_t = f"{t['h']:02d}:{t['mi']:02d}"
    got_d = " ".join(dcb.inner_text().split())
    got_t = " ".join(tcb.inner_text().split())
    if got_d != want_d or got_t != want_t:
        raise RuntimeError(f"定时没选对：想要 {want_d} {want_t}，页面上是 {got_d} {got_t}")
    t["label"] = f"{t['mo'] + 1:02d}-{t['d']:02d} {want_t}"
    log(f"  定时发布：{want_d} {want_t}（{t['tz']}）")
    return t


# ---------------- 作品列表 / 数据 ----------------
CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"


def fetch_posts(page):
    """打开 Studio 作品页，读页面自带的数据：(账号名, [作品…])"""
    import html as _html
    page.goto(CONTENT_URL, wait_until="domcontentloaded", timeout=90000)
    page.wait_for_timeout(5000)
    h = _html.unescape(page.content())
    m = re.search(r'"uniqueId":"([^"]+)"', h) or re.search(r'"unique_id":"([^"]+)"', h)
    handle = m.group(1) if m else ""
    items = []
    k = h.find('"firstBatchQueryItems":')
    if k >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(h[k + len('"firstBatchQueryItems":'):])
            items = obj.get("item_list") or []
        except ValueError:
            pass
    return handle, items


def fetch_profile(page, handle):
    """读公开主页上的粉丝数、总获赞、作品数（只读）"""
    page.goto(f"https://www.tiktok.com/@{handle}", wait_until="domcontentloaded", timeout=90000)
    page.wait_for_timeout(4000)
    h = page.content()
    out = {}
    for key, name in (("followerCount", "followers"), ("followingCount", "following"),
                      ("heartCount", "hearts"), ("videoCount", "videos")):
        m = re.search(r'"%s":(\d+)' % key, h)
        if m:
            out[name] = int(m.group(1))
    return out


def norm(s):
    return re.sub(r"\s+", " ", s or "").strip()


def post_state(p):
    if p.get("in_review"):
        return "审核中"
    if str(p.get("status")) not in ("102", ""):
        return f"异常({p.get('status')})"
    return "公开" if str(p.get("visibility")) == "1" else f"非公开({p.get('visibility')})"


def match_post(item, posts):
    if item.get("post_id"):
        return next((p for p in posts if p.get("item_id") == item["post_id"]), None)
    cap = norm(item.get("caption"))
    since = 0
    if item.get("posted_at"):
        try:
            since = datetime.datetime.fromisoformat(item["posted_at"]).timestamp() - 3600
        except ValueError:
            pass
    for p in posts:
        if norm(p.get("desc")) == cap and float(p.get("create_time") or 0) >= since:
            return p
    return None


def sync_account(page, acc, do_comments=True):
    """读账号名和每条作品的数据，回填到队列；需要时补发置顶评论"""
    handle, posts = fetch_posts(page)
    if not handle:
        raise RuntimeError("读不到账号信息，可能掉登录了，请打开窗口重新登录")
    n = lambda p, k: int(p.get(k) or 0)
    plist = [{"id": p.get("item_id"), "desc": p.get("desc") or "", "created": int(float(p.get("create_time") or 0)),
              "state": post_state(p), "views": n(p, "play_count"), "likes": n(p, "like_count"),
              "comments": n(p, "comment_count"), "shares": n(p, "share_count"), "saves": n(p, "favorite_count"),
              "cover": (p.get("cover_url") or [""])[0], "dur": round((p.get("duration") or 0) / 1000, 1)} for p in posts]
    profile = {}
    try:
        profile = fetch_profile(page, handle)
    except Exception as e:
        log(f"  读主页粉丝数失败：{e}")
    st = read_json(LOGS / "accounts_state.json", {})
    st.setdefault(acc["name"], {}).update({"handle": handle, "synced_at": now().isoformat(timespec="seconds"),
                                           "posts": plist, **({"profile": profile} if profile else {})})
    write_json(LOGS / "accounts_state.json", st)
    # 每天一份快照，用来画趋势
    hist = read_json(LOGS / "stats_history.json", {})
    snap = {k: sum(p[k] for p in plist) for k in ("views", "likes", "comments", "shares", "saves")}
    snap["posts"] = len(plist)
    if profile.get("followers") is not None:
        snap["followers"] = profile["followers"]
    hist.setdefault(acc["name"], {})[today()] = snap
    write_json(LOGS / "stats_history.json", hist)
    log(f"{acc['name']}：实际登录的账号 @{handle or '?'}，作品 {len(posts)} 条"
        + (f"，粉丝 {profile['followers']}" if profile.get("followers") is not None else ""))
    for it in load_queue():
        if it.get("account") != acc["name"] or it.get("status") != "posted":
            continue
        p = match_post(it, posts)
        if not p:
            continue
        it["post_id"] = p["item_id"]
        it["url"] = f"https://www.tiktok.com/@{handle}/video/{p['item_id']}"
        it["stats"] = {"state": post_state(p), "views": int(p.get("play_count") or 0),
                       "likes": int(p.get("like_count") or 0), "comments": int(p.get("comment_count") or 0),
                       "shares": int(p.get("share_count") or 0), "at": now().isoformat(timespec="seconds")}
        if float(it.get("scheduled_ts") or 0) > time.time():
            it["stats"]["state"] = f"定时中（{it['scheduled_for']}）"
        log(f"  {it['file']}：{it['stats']['state']}，播放 {it['stats']['views']}，赞 {it['stats']['likes']}")
        if do_comments and (it.get("pinned_comment") or "").strip() and not it.get("comment_done") \
                and it["stats"]["state"] == "公开":
            try:
                it["comment_pinned"] = bool(post_pinned_comment(page, it["url"], it["pinned_comment"].strip()))
                it["comment_done"] = now().isoformat(timespec="seconds")
                it["comment_error"] = ""
            except Exception as e:
                it["comment_error"] = str(e)[:300]
                it["last_shot"] = shot(page, "comment_error")
                alert(acc["name"], f"置顶评论没发成：{it['file']}", toast=False)
        save_item(it)
    return handle


# ---------------- 置顶评论 ----------------
def post_pinned_comment(page, url, text):
    page.goto(url, wait_until="domcontentloaded", timeout=90000)
    page.wait_for_timeout(6000)
    dismiss_popups(page)
    page.locator('[data-e2e="comment-icon"]').first.click(force=True)
    box = page.locator('[data-e2e="comment-input"] [contenteditable="true"]').first
    box.wait_for(state="visible", timeout=30000)
    mine = page.locator('[data-e2e^="comment-level-1"]', has_text=text)
    page.wait_for_timeout(3000)
    if not mine.count():
        box.click(force=True)
        box.focus()
        page.keyboard.insert_text(text)
        page.wait_for_timeout(800)
        page.locator('button[data-e2e="comment-post"]').first.click()
        log(f"  已发评论：{text}")
        for _ in range(20):
            page.wait_for_timeout(1000)
            if mine.count():
                break
        else:
            raise RuntimeError("评论发出后没在列表里看到")
    else:
        log("  评论已经在了，不重复发")
    # 置顶：悬停这条评论 → 「…」 → Pin
    item = mine.first.locator("xpath=ancestor-or-self::*[.//*[@data-e2e][contains(@data-e2e,'more') or "
                              "contains(@aria-label,'More') or contains(@aria-label,'more')]][1]")
    target = item if item.count() else mine.first
    target.hover()
    page.wait_for_timeout(800)
    more = target.locator('[data-e2e*="more"], [aria-label*="ore"], [aria-haspopup]')
    if not more.count():
        log("  找不到评论的「…」菜单，评论已发，需要在手机 App 里置顶")
        return False
    more.last.click(force=True)
    page.wait_for_timeout(1000)
    pin = page.get_by_text(re.compile(r"^\s*(Pin|置顶)\s*$"))
    if not pin.count():
        page.keyboard.press("Escape")
        if page.get_by_text(re.compile(r"^\s*(Unpin|取消置顶)\s*$")).count():
            log("  已经置顶过")
            return True
        log("  网页版没有置顶功能，评论已发，需要在手机 App 里长按置顶")
        return False
    pin.first.click()
    page.wait_for_timeout(2000)
    log("  已置顶评论")
    return True


UPLOAD_FAIL = ("上傳失敗", "上传失败", "Upload failed", "Couldn't upload", "無法上傳", "无法上传", "網路錯誤", "网络错误")
RETRY = ("重試", "重试", "Retry", "Try again", "再試一次", "再试一次")
DRAFT = re.compile(r"尚未儲存|尚未保存|未儲存|未保存|unsaved|continue editing", re.I)
DISCARD = ("捨棄", "舍弃", "放棄", "放弃", "Discard")


def discard_draft(page):
    """上次没传完留下的「有一段編輯中的影片尚未儲存，要繼續編輯嗎？」：点「捨棄」，这次重新传"""
    try:
        bar = page.get_by_text(DRAFT).first
        if not bar.count() or not bar.is_visible():
            return False
        for t in DISCARD:
            b = page.get_by_role("button", name=t, exact=True)
            if b.count() and b.first.is_visible():
                b.first.click(timeout=3000)
                log(f"  上次没传完的草稿：已点「{t}」，重新上传")
                page.wait_for_timeout(1500)
                return True
    except Exception:
        pass
    return False


def _upload_state(page):
    """(失败了没有, 进度签名)：签名是页面上所有百分比和「上传中」字样，变了说明还在动"""
    try:
        body = page.inner_text("body", timeout=5000)
    except Exception:
        return False, ""
    failed = any(t in body for t in UPLOAD_FAIL)
    sig = " ".join(re.findall(r"\d{1,3}(?:\.\d)?\s?%", body)) + "|" + str(sum(body.count(t) for t in ("上传中", "上傳中", "Uploading")))
    return failed, sig


def wait_post_ready(page, minutes=20, stall_minutes=5, retries=3):
    """等视频传完、发布按钮能点。上传失败自动点「重試」（最多 retries 次）；
    进度 stall_minutes 分钟一点没动就停下（线路太慢），不会一直傻等"""
    btn = page.locator('button[data-e2e="post_video_button"]')
    end = time.time() + minutes * 60
    last_sig, last_move, tried = None, time.time(), 0
    while time.time() < end:
        try:
            if btn.count() and btn.first.is_enabled() and btn.first.get_attribute("aria-disabled") != "true":
                busy = sum(page.get_by_text(t, exact=False).count() for t in ("上传中", "上傳中", "Uploading", "正在上传", "正在上傳"))
                if not busy:
                    return btn.first
        except Exception:
            pass
        failed, sig = _upload_state(page)
        if failed:
            if tried >= retries:
                raise RuntimeError(f"上传失败，自动重试了 {retries} 次还是不行：这条线路太慢或不稳定，换个 IP 再发")
            hit = click_button(page, list(RETRY))
            tried += 1
            log(f"  上传失败，自动点「{hit or '重试'}」（第 {tried} 次）")
            last_move = time.time()
            page.wait_for_timeout(5000)
            continue
        if sig != last_sig:
            last_sig, last_move = sig, time.time()
        elif time.time() - last_move > stall_minutes * 60:
            raise RuntimeError(f"上传卡住了：{stall_minutes} 分钟进度一点没动，这条线路太慢。换个快点的 IP 再发，发布时别手动点页面")
        page.wait_for_timeout(3000)
    raise RuntimeError(f"等了 {minutes} 分钟视频还没传完：线路太慢，换个快点的 IP 再发")


class NoRetry(RuntimeError):
    """重试也没用（或者重试可能发重复）的失败：没文案、没登录、已经点过发布按钮…"""


class NotLoggedIn(NoRetry):
    """没登录：这个账号后面的也不用试了"""


def publish_one(cfg, ctx, item, live, slot=0):
    video = core.output_dir(cfg) / item["file"]
    if not video.exists():
        raise NoRetry(f"找不到视频文件：{video.name}")
    if not (item.get("caption") or "").strip():
        raise NoRetry("这条还没写文案")
    page, ok = open_upload(ctx)
    if not ok:
        item["last_shot"] = shot(page, "not_logged_in")
        if "/login" in page.url:
            raise NotLoggedIn("这个窗口里 TikTok 没登录：到「账号管理」打开窗口登录好，再重发")
        page.close()
        raise RuntimeError("上传页一直没加载出来：可能网络慢，也可能没登录（点「截图」看一眼）")
    discard_draft(page)
    up = shrink.for_upload(cfg, video)          # 开窗口前已经压好了，这里直接拿
    page.set_input_files('input[type="file"]', str(up))
    log(f"  已选择视频 {video.name}（{up.stat().st_size / 1048576:.0f}MB），上传中…")
    try:
        fill_caption(page, item["caption"])
        set_visibility(page)
        sch = cfg.get("tiktok_schedule") or {}
        item.pop("scheduled_for", None)
        if sch.get("enabled"):
            t = set_schedule(page, sch.get("time") or "19:00", slot)
            item["scheduled_for"], item["scheduled_ts"] = t["label"], t["ts"] / 1000
        else:
            item["scheduled_for"], item["scheduled_ts"] = "", 0
        btn = wait_post_ready(page)
        dismiss_popups(page)
    except Exception:
        item["last_shot"] = shot(page, "error")
        try:
            page.close()          # 关掉卡住的页面，重试时开新的
        except Exception:
            pass
        raise
    item["last_shot"] = shot(page, "ready")
    if not live:
        log("  演练完成：视频已传完、文案已填好" + ("、定时已选好" if item.get("scheduled_for") else "")
            + "，停在发布按钮前（没有发布）")
        return "dry-ok"
    item["maybe_posted"] = True          # 点下去之后出任何错都不自动重发，免得发重复
    save_item(item)
    try:
        return _click_post(page, btn, item)
    except NoRetry:
        raise
    except Exception as e:
        raise NoRetry(f"点了发布之后出错（{str(e).splitlines()[0][:80]}），请到 TikTok 上确认这条有没有发出去（为免发重复，不自动重发）")


def _click_post(page, btn, item):
    btn.click()
    for _ in range(4):           # 可能弹出「继续发布 / 立即发布」确认框
        page.wait_for_timeout(2500)
        click_button(page, ["立即发布", "立即發佈", "立即發布", "Post now", "继续发布", "繼續發佈", "繼續發布", "Continue",
                            "Schedule", "定时发布", "定時發佈"])
    end = time.time() + 150
    while time.time() < end:
        if "tiktokstudio/content" in page.url or any(page.get_by_text(t, exact=False).count()
                                                       for t in ("已发布", "已發佈", "视频已发布", "影片已發佈", "Your video has been", "Manage your posts",
                                                                 "管理你的作品", "管理你的貼文", "管理您的貼文")):
            item["last_shot"] = shot(page, "posted")
            return "posted"
        page.wait_for_timeout(3000)
    item["last_shot"] = shot(page, "post_unknown")
    raise NoRetry("点了发布，但没等到发布成功的页面，请到 TikTok 上确认这条有没有发出去（为免发重复，不自动重发）")


alert = core.alert


def runway_check(cfg, acc, toast):
    left = sum(1 for it in load_queue() if it.get("account") == acc["name"] and it.get("status") in ("pending", "dry-ok"))
    days = left // max(acc.get("daily_limit", 1), 1)
    if days < 3:
        alert(acc["name"], f"队列里只剩 {left} 条待发（约 {days} 天），记得补视频", "warn", toast)


def process(cfg, acc, items, live, sync_first=False, auto=False):
    def go(ctx):
        if sync_first:        # 先同步：昨天定时公开的作品补发置顶评论、更新数据
            try:
                sync_account(ctx.new_page(), acc)
            except Exception as e:
                alert(acc["name"], f"同步失败：{str(e).splitlines()[0][:150]}", toast=auto)
        tries = 1 + max(int(cfg.get("publish_retries", 2)), 0)      # 失败了在同一个窗口里换新页面再试
        for slot, it in enumerate(items):
            if live:                 # 演练不清这个标记
                it["maybe_posted"] = False
            for attempt in range(1, tries + 1):
                log(f"{acc['name']}：{'发布' if live else '演练'} {it['file']}" + (f"（第 {attempt} 次）" if attempt > 1 else ""))
                it["last_run"] = now().isoformat(timespec="seconds")
                try:
                    res = publish_one(cfg, ctx, it, live, slot)
                    it["status"] = res
                    it["last_error"] = ""
                    it.pop("fails", None)
                    if res == "posted":
                        it["maybe_posted"] = False
                        shrink.done(cfg, core.output_dir(cfg) / it["file"])
                        it["posted_at"] = now().isoformat(timespec="seconds")
                        log(f"{acc['name']}：{'已定时（' + it['scheduled_for'] + '）' if it.get('scheduled_for') else '已发布'} {it['file']}")
                    break
                except Exception as e:
                    with open(LOGS / f"{today()}.log", "a", encoding="utf-8") as f:
                        f.write(traceback.format_exc() + "\n")
                    closed = "has been closed" in str(e)
                    last = attempt >= tries or isinstance(e, NoRetry) or closed
                    if not last:
                        log(f"{acc['name']}：第 {attempt} 次没成功（{friendly_error(e)[:80]}），30 秒后自动重发")
                        save_item(it)
                        time.sleep(30)
                        continue
                    it["status"] = "failed"
                    it["last_error"] = friendly_error(e)
                    it["fails"] = int(it.get("fails") or 0) + 1
                    if isinstance(e, NoRetry):
                        it["no_retry"] = True
                    else:
                        it.pop("no_retry", None)
                    log(f"{acc['name']}：失败 {it['file']}：{e}")
                    if live:
                        alert(acc["name"], f"发布失败：{it['file']}：{str(e).splitlines()[0][:150]}", toast=auto, item=it.get("id"))
                    if closed or isinstance(e, NotLoggedIn):
                        save_item(it)
                        return          # 浏览器被关了或没登录，这个账号后面的也发不了
                    break
            save_item(it)
            time.sleep(15)
        if live and any(it.get("status") == "posted" for it in items):
            try:          # 记下作品链接；刚发的通常还在审核，置顶评论等下次同步时补
                sync_account(ctx.new_page(), acc)
            except Exception as e:
                log(f"{acc['name']}：同步作品数据失败：{e}")
    for it in items:          # 先把大视频压小再开窗口，免得窗口开着干等
        if (it.get("caption") or "").strip():
            shrink.for_upload(cfg, core.output_dir(cfg) / it["file"])
    try:
        with_env(cfg, acc, go)
    except Exception as e:
        log(f"{acc['name']}：环境打开失败：{e}")
        if live:
            alert(acc["name"], f"环境打开失败（代理不通或窗口打不开）：{str(e).splitlines()[0][:150]}", toast=auto)
        for it in items:
            if it.get("status") in ("pending", "dry-ok"):
                it["last_error"] = f"环境打开失败：{e}"
                save_item(it)


# ---------------- 命令 ----------------
def find_acc(cfg, name):
    for a in cfg["accounts"]:
        if a["name"] == name:
            return a
    sys.exit(f"没有账号 {name}（在面板「账号管理」里加）")


def cmd_check(name):
    cfg = load_cfg()
    acc = find_acc(cfg, name)
    with core.Lock(f"检查 {acc['name']} 登录"):
        def go(ctx):
            page, ok = open_upload(ctx)
            s = shot(page, f"check_{safe(acc['name'])}")
            log(f"{acc['name']}：{'已登录，上传页正常' if ok else '没登录或上传页打不开'}（截图 {s}）")
            st = read_json(LOGS / "accounts_state.json", {})
            st.setdefault(acc["name"], {}).update({"ok": ok, "at": now().isoformat(timespec="seconds"), "shot": s})
            write_json(LOGS / "accounts_state.json", st)
            if ok:
                try:
                    sync_account(page, acc)
                except Exception as e:
                    log(f"{acc['name']}：同步作品数据失败：{e}")
        try:
            with_env(cfg, acc, go)
        except Exception as e:
            log(f"{acc['name']}：检查失败：{e}")


def cmd_check_all():
    """所有账号依次检查登录、同步作品数据（一个一个开窗口，不会同时开）"""
    cfg = load_cfg()
    accs = [a for a in cfg["accounts"] if not (a.get("backend") == "tkfarm" and not a.get("profile"))]
    log(f"同步全部账号：共 {len(accs)} 个")
    for k, acc in enumerate(accs, 1):
        log(f"—— [{k}/{len(accs)}] {acc['name']} ——")
        try:
            cmd_check(acc["name"])
        except BaseException as e:            # 一个账号出错不影响后面的
            if isinstance(e, KeyboardInterrupt):
                raise
            log(f"{acc['name']}：同步失败：{e}")
    log("全部账号同步完成")


def cmd_run(live=False, account=None, item=None):
    cfg = load_cfg()
    q = load_queue()
    with core.Lock(("发布" if live else "演练") + (f" {item}" if item else "")):
        if item:
            ids = [s for s in item.split(",") if s]
            chosen = [x for x in q if x["id"] in ids]
            if not chosen:
                sys.exit("队列里没有这些条目")
            by_acc = {}
            for it in chosen:
                by_acc.setdefault(it["account"], []).append(it)
            for name, items in by_acc.items():
                process(cfg, find_acc(cfg, name), items, live)
            return
        accs = [find_acc(cfg, account)] if account else [x for x in cfg["accounts"] if x.get("enabled")]
        for acc in accs:
            room = (acc.get("daily_limit", 1) - posted_today(q, acc["name"])) if live else 1
            # 失败过的（不是「没文案/没登录/点过发布」这类）每天自动再试，最多 retry_days 天
            again = int(cfg.get("publish_retry_days", 3))
            items = [it for it in q if it.get("account") == acc["name"] and not it.get("maybe_posted") and (
                it["status"] in ("pending", "dry-ok") or
                (live and it["status"] == "failed" and not it.get("no_retry") and int(it.get("fails") or 0) < again))][:max(room, 0)]
            if not items:
                log(f"{acc['name']}：今天没有要{'发' if live else '演练'}的（队列空或到了每日上限）")
                if not live:
                    continue
            if live and acc.get("backend") == "tkfarm" and not acc.get("profile"):
                alert(acc["name"], "启用了但没绑定 tk-farm 环境，跳过", toast=True)
                continue
            process(cfg, acc, items, live, sync_first=live, auto=live)
            if live:
                runway_check(cfg, acc, toast=True)


def add_to_queue(files, account, caption="", pinned_comment=""):
    q = load_queue()
    have = {it["file"] for it in q}
    n = 0
    for f in files:
        if f in have:
            continue
        q.append({"id": uuid.uuid4().hex[:8], "file": f, "account": account, "caption": caption,
                  "pinned_comment": pinned_comment, "status": "pending", "added": now().strftime("%Y-%m-%d %H:%M")})
        n += 1
    write_json(QUEUE_FILE, q)
    return n
