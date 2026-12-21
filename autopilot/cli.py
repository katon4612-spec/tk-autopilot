"""命令行入口：python -m autopilot <命令>

人、计划任务、AI 智能体（Codex / Claude Code）都用同一套命令。
"""
import argparse, json, sys

from . import core


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="python -m autopilot", description="TK Autopilot：素材搜集 → 下载 → 剪辑 → 多账号发布")
    ap.add_argument("--topic", help="在哪个题材下运行（默认题材 = 设置里的题材预设）。例：--topic corgi make")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("panel", help="打开网页面板 http://127.0.0.1:8767").add_argument("--no-browser", action="store_true")
    sub.add_parser("doctor", help="检查环境：Python 依赖、ffmpeg、浏览器内核、配置")

    p = sub.add_parser("login", help="打开窗口自己登录：instagram 或某个 TikTok 账号名")
    p.add_argument("target")

    p = sub.add_parser("collect", help="在 Instagram 搜集素材链接")
    p.add_argument("--target", type=int)
    p.add_argument("--max-checks", type=int)

    p = sub.add_parser("add-links", help="把链接写进今天的链接文件（AI 智能体找到的链接用这个交给下载器）")
    p.add_argument("urls", nargs="*")
    p.add_argument("--file", help="从文本文件读，每行一条")

    sub.add_parser("download", help="下载链接文件里的所有视频（已下的跳过）")

    p = sub.add_parser("analyze", help="分析素材画面（清晰度/运动/外观）")
    p.add_argument("--limit", type=int)
    p.add_argument("--all", action="store_true", help="全部重算")

    p = sub.add_parser("materials", help="列出素材（JSON）")
    p.add_argument("--mark", choices=["good", "bad", "used", "none"])
    p.add_argument("--author")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("mark", help="给素材打标记：good / bad / used / clear")
    p.add_argument("mark", choices=["good", "bad", "used", "clear"])
    p.add_argument("codes", nargs="+")
    p.add_argument("--used-in")
    p.add_argument("--note")

    p = sub.add_parser("plan", help="只出剪辑方案（不渲染），给人或 AI 先看")
    p.add_argument("-n", type=int)

    p = sub.add_parser("make", help="自动挑镜头并渲染成片")
    p.add_argument("-n", type=int)

    p = sub.add_parser("render", help="按 data/plans/<名字>.json 渲染（可以先手改方案）")
    p.add_argument("name")

    p = sub.add_parser("variants", help="配乐裂变：一条成片换多首背景音乐，生成多个版本")
    p.add_argument("video", help="成片文件名（成片文件夹里的）或完整路径")
    p.add_argument("-n", type=int, help="最多用几首音乐（默认文件夹里全部）")
    p.add_argument("--music-dir", help="音乐文件夹（默认 data/music/变体）")
    p.add_argument("--intro", type=float, help="跳过每首歌开头几秒")
    p.add_argument("--queue", action="store_true", help="生成后按账号轮流加入发布队列")
    p.add_argument("--per-account", type=int, default=1, help="每个账号最多放几条同画面版本（0 = 不限，默认 1）")
    p.add_argument("--beat", action="store_true", help="卡点重剪：按每首歌的节拍重新剪画面（不只是换音乐）")
    p.add_argument("--seconds", type=float, default=15, help="卡点重剪每条多少秒（默认 15）")
    p.add_argument("--pace", choices=["fast", "mid", "slow"], default="mid", help="镜头节奏：fast 0.8~1.8 秒 / mid 1.2~3 秒 / slow 2~4 秒")
    p.add_argument("--order", choices=["random", "time"], default="random", help="片段顺序：random 打乱 / time 按原视频先后")

    p = sub.add_parser("music", help="从免版权曲库（Openverse）按关键词批量下载背景音乐")
    p.add_argument("keywords", help="关键词，逗号分隔，英文效果最好，如 happy ukulele,cute,upbeat")
    p.add_argument("-n", type=int, default=20, help="下载几首（默认 20）")
    p.add_argument("--min-sec", type=float, help="最短几秒（默认 15）")
    p.add_argument("--max-sec", type=float, default=300, help="最长几秒（默认 300）")
    p.add_argument("--cc0-only", action="store_true", help="只要完全不用署名的 CC0")
    p.add_argument("--source", choices=["openverse", "jamendo"], default="openverse",
                   help="openverse（默认，不用注册）/ jamendo（要在设置里填自己的 client_id，只下 CC BY / BY-SA）")

    p = sub.add_parser("queue", help="成片加入发布队列")
    p.add_argument("files", nargs="+")
    p.add_argument("--account", required=True)
    p.add_argument("--caption", default="")
    p.add_argument("--pin", default="")

    p = sub.add_parser("check", help="检查账号登录并同步作品数据（--all = 所有账号依次同步）")
    p.add_argument("account", nargs="?")
    p.add_argument("--all", action="store_true", help="所有账号（没绑环境的跳过）")

    p = sub.add_parser("publish", help="发布队列：默认演练，加 --live 才正式发")
    p.add_argument("--live", action="store_true")
    p.add_argument("--account")
    p.add_argument("--item")

    p = sub.add_parser("daily", help="跑一遍每日流水线（计划任务用的就是它）")
    p.add_argument("--steps", help="只跑这些步骤，逗号分隔：collect,download,analyze,make,variants,queue,publish")

    p = sub.add_parser("schedule", help="设置每天自动运行：schedule 09:00 / schedule off")
    p.add_argument("time")

    p = sub.add_parser("status", help="看看现在的情况（JSON）")

    p = sub.add_parser("topics", help="列出所有题材和绑定的账号")
    p = sub.add_parser("new-topic", help="新建题材（从已有题材复制一份再改）")
    p.add_argument("name")
    p.add_argument("--from", dest="src", help="从哪个题材复制（默认 = 默认题材）")
    p.add_argument("--title", default="")

    a = ap.parse_args(argv)
    if a.topic:
        if a.topic not in core.list_presets():
            sys.exit(f"没有这个题材：{a.topic}（现有：{'、'.join(core.list_presets())}）")
        core.set_topic(a.topic)

    if a.cmd == "panel":
        from . import panel
        panel.main()
    elif a.cmd == "doctor":
        from . import doctor
        sys.exit(0 if doctor.run() else 1)
    elif a.cmd == "login":
        if a.target.lower() in ("instagram", "ig"):
            from . import collect
            collect.cmd_login()
        else:
            from . import browsers, publisher
            cfg = core.load_cfg()
            browsers.open_for_login(cfg, publisher.find_acc(cfg, a.target))
    elif a.cmd == "collect":
        from . import collect
        with core.Lock("搜集素材"):
            _print(collect.run(a.target, a.max_checks))
    elif a.cmd == "add-links":
        from . import collect
        urls = list(a.urls)
        if a.file:
            urls += open(a.file, encoding="utf-8").read().split()
        collect.add_links(urls)
    elif a.cmd == "download":
        from . import download
        with core.Lock("下载素材"):
            _print(download.run())
    elif a.cmd == "analyze":
        from . import materials
        with core.Lock("分析素材"):
            _print(materials.analyze(a.limit, only_new=not a.all))
    elif a.cmd == "materials":
        from . import materials
        items = materials.scan()
        if a.mark:
            items = [m for m in items if (m["mark"] or "none") == a.mark]
        if a.author:
            items = [m for m in items if m["author"] == a.author]
        _print(items[: a.limit])
    elif a.cmd == "mark":
        from . import materials
        materials.set_mark(a.codes, "" if a.mark == "clear" else a.mark, a.used_in, a.note)
        print(f"已标记 {len(a.codes)} 条为 {a.mark}")
    elif a.cmd == "plan":
        from . import editor
        _print(editor.make_plans(a.n))
    elif a.cmd == "make":
        from . import editor
        with core.Lock("自动剪辑"):
            _print(editor.run(a.n))
    elif a.cmd == "render":
        from . import editor, materials
        plan = core.read_json(editor.PLANS / f"{a.name}.json", None)
        if not plan:
            sys.exit(f"没有方案 data/plans/{a.name}.json")
        with core.Lock("渲染"):
            out = editor.render(plan, a.name)
            materials.set_mark(sorted({s["code"] for s in plan["shots"]}), "used", used_in=a.name)
            print(out)
    elif a.cmd == "music":
        from . import music
        with core.Lock("下载音乐"):
            if a.source == "jamendo":
                _print(music.fetch_jamendo(a.keywords, a.n, a.min_sec, a.max_sec))
            else:
                _print(music.fetch(a.keywords, a.n, a.min_sec, a.max_sec, cc0_only=a.cc0_only))
    elif a.cmd == "variants":
        from . import variants
        with core.Lock("配乐裂变"):
            r = (variants.make_beat(a.video, a.n, a.music_dir, a.intro, a.seconds, a.pace, a.order) if a.beat
                 else variants.make(a.video, a.n, a.music_dir, a.intro))
            if a.queue and r["made"]:
                r.update(variants.queue(r["source"], [m["file"] for m in r["made"]], a.per_account,
                                        {m["file"]: m["credit"] for m in r["made"] if m.get("credit")}))
        _print(r)
    elif a.cmd == "queue":
        from . import publisher
        print(f"加入队列 {publisher.add_to_queue(a.files, a.account, a.caption, a.pin)} 条")
    elif a.cmd == "check":
        from . import publisher
        if a.all:
            publisher.cmd_check_all()
        elif a.account:
            publisher.cmd_check(a.account)
        else:
            sys.exit("要写账号名，或者加 --all")
    elif a.cmd == "publish":
        from . import publisher
        publisher.cmd_run(a.live, a.account, a.item)
    elif a.cmd == "daily":
        from . import pipeline
        pipeline.run(a.steps.split(",") if a.steps else None, a.topic)
    elif a.cmd == "schedule":
        from . import scheduler
        print(scheduler.set_daily(a.time, a.time.lower() != "off"))
    elif a.cmd == "status":
        from . import materials, publisher
        cfg = core.load_cfg()
        mats = materials.scan(cfg)
        q = publisher.load_queue()
        _print({"preset": cfg.get("preset"), "data_dir": str(core.tdata()), "running": core.running_info(),
                "materials": {"total": len(mats), "analyzed": sum(m["analyzed"] for m in mats),
                              "good": sum(m["mark"] == "good" for m in mats), "used": sum(m["mark"] == "used" for m in mats)},
                "videos": len([p for p in core.output_dir(cfg).iterdir() if p.suffix.lower() in (".mp4", ".mov")]),
                "queue": {s: sum(1 for it in q if it["status"] == s) for s in ("pending", "dry-ok", "posted", "failed")},
                "accounts": [{**{k: a.get(k) for k in ("name", "backend", "enabled", "daily_limit")}, "topic": core.account_topic(cfg, a)}
                             for a in cfg.get("accounts", [])],
                "alerts": core.read_json(core.ALERTS, [])[-5:]})

    elif a.cmd == "topics":
        cfg = core.load_cfg(raw=True)
        _print([{"name": n, "title": core.read_json(core.preset_file(n), {}).get("title", ""),
                 "default": n == cfg["default_preset"],
                 "accounts": [x["name"] for x in cfg.get("accounts", []) if core.account_topic(cfg, x) == n]}
                for n in core.list_presets()])
    elif a.cmd == "new-topic":
        _print(core.new_topic(a.name, a.src, a.title))


if __name__ == "__main__":
    main()
