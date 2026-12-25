# AGENTS.md — 给 AI 智能体（Codex / Claude Code / 其他）的说明

这个仓库是 **TK Autopilot**：短视频素材搜集 → 下载 → 自动剪辑 → 多账号发布 的本地软件。
人用网页面板，智能体用同一套命令行。你（智能体）的工作通常是：**跑流水线、检查质量、处理报错**。

## 先读
1. `python -m autopilot status` —— 当前素材、成片、队列、账号、最近的提醒（JSON）。
2. `python -m autopilot doctor` —— 环境是否齐全。
3. `data/config.json` —— 用户设置；`presets/<preset>.json`（`data/presets/` 同名优先）—— 题材规则（搜哪些博主、外观、剪辑模板、文案和文案裂变词库 `caption_parts`、配乐关键词、硬性规则 `rules`）。
4. **多题材**：`python -m autopilot topics` 看有哪些题材、哪些账号绑定（账号的 `preset` 字段，空 = 默认题材）。
   除默认题材外，每个题材的素材/链接/分析索引/标记/搜集记录/裂变配乐都在 `data/topics/<题材>/`；成片、队列、账号共用。
   针对某个题材操作要加全局参数：`python -m autopilot --topic corgi materials`、`--topic corgi make`。`daily` 不加就按账号绑定的题材全部跑。
   **`rules` 里的每一条都是用户明确提过的要求，必须遵守。**
   自己拍素材的题材（如 `menswear`）：预设里 `skip_steps` 跳过搜集/下载，`edit` 覆盖剪辑设置（全部素材可用、允许重复用、随机挑选）；素材按款放子文件夹，程序自动改名成「款名 [款名_文件名]」，款名就是分组。

Python：用仓库里的 `.venv\Scripts\python.exe`（Windows）。在仓库根目录运行 `python -m autopilot ...`。

## 命令
| 命令 | 作用 |
|---|---|
| `collect [--target N]` | 在 Instagram 搜集素材链接（需要先 `login instagram`，由用户本人登录） |
| `add-links URL... / --file f.txt` | 把你自己找到的链接写进今天的链接文件 |
| `download` | 下载所有链接文件里的视频（已下的跳过） |
| `analyze [--limit N] [--all]` | 分析素材画面：清晰度、运动量、外观占比、原片转场 |
| `materials [--mark good/bad/used/none] [--author X]` | 列出素材（JSON） |
| `mark good/bad/used/clear CODE...` | 给素材打标记（剪辑只用 good/好博主的素材，bad 永远不用） |
| `plan [-n N]` | 只出剪辑方案，不渲染（写到 data/plans/） |
| `make [-n N]` | 自动挑镜头 + 渲染成片，素材自动标为 used |
| `render NAME` | 按 data/plans/NAME.json 渲染（你可以先改方案里的 file/start 再渲染） |
| `music "关键词,关键词" [-n 20] [--cc0-only] [--source jamendo]` | 从 Openverse 免版权曲库下载背景音乐到 data/music/变体（只要 CC0 / CC BY / CC BY-SA；出处记在 credits.json，CC BY 的歌入队时文案末尾自动加署名，不要删掉署名）。`--source jamendo` 用用户自己在设置里填的 Jamendo client_id（接口仅限非商业用途），只下 CC BY / BY-SA，署名会带 via Jamendo 和歌曲链接。不要从 TikTok/抖音等平台下载或提取音乐 |
| `variants VIDEO [-n N] [--intro 秒] [--queue] [--per-account 1]` | 配乐裂变：一条成片换上 data/music/变体 里的每首音乐，各生成一个版本；`--queue` 按账号轮流入队，每个账号默认最多 1 条同画面版本（同画面多发易被判重复内容，不要随意调高） |
| `variants VIDEO --beat [--seconds 15] [--pace fast/mid/slow] [--order random/time]` | 卡点重剪：每首歌检测节拍（beats.py），按节拍把成片切成镜头重新拼成指定秒数，每首歌切点/片段/顺序都不同；方案写在 data/plans/<成片>_卡点NN.json。每日流水线用它：设置 `variants.mode = "beat"` |
| `queue FILE... --account A --caption "..." --pin "..."` | 加入发布队列 |
| `check ACCOUNT` / `check --all` | 检查账号登录、同步作品数据、补发置顶评论（--all 所有账号依次同步） |
| `publish [--live] [--account A] [--item ID]` | 发布；**不加 --live 只演练**（停在发布按钮前） |
| `topics` / `new-topic NAME --from piglet --title 名称` | 列出题材 / 从已有题材复制一个新题材（再改 data/presets/NAME.json） |
| `daily [--steps collect,download,...]` | 跑一遍每日流水线（步骤：collect, download, analyze, make, variants, queue, publish）。`variants` 步骤：每条新成片按启用账号数 × `variants.per_account` 生成配乐版本（原曲版算一个），没用过的歌不够时按 `music_fetch.keywords` 自动下载，用过的歌记在 data/music_used.json |

## 你比程序做得好的地方（推荐的智能体工作流）
程序挑素材只看颜色、清晰度和运动量，**看不出画面里有没有人、手、字幕、张嘴打哈欠、AI 画面**。这正是你该补的：

1. **审素材**：`python -m autopilot materials --mark none --limit 40`，用缩略图（`data/thumbs/m_<文件名>.jpg`，
   没有的话 `ffmpeg -ss 1 -i <素材> -frames:v 1 x.jpg` 自己截）逐个看，按 `rules` 判断：
   合格的 `mark good`，不合格的 `mark bad --note 原因`。
2. **审成片**：每条成片都有分镜图 `data/plans/<成片名>.jpg`（6 个镜头各取一帧）。看到有人、字幕、
   张嘴、场景不统一的镜头：把对应素材 `mark bad`，删掉这条成片，重新 `make -n 1`。
3. **写文案**：按预设 `captions` 的风格（英文一句 + 结尾问题引导评论 + 4~5 个标签），每条都不一样。
4. **搜集**：用户的智能体如果有浏览器工具，也可以按 `agent/collect_prompt.md` 自己去找素材，
   找到的链接用 `add-links` 交给下载器。

## 绝对不要做
- 不要替用户登录、输入密码或验证码；`login` 命令只是打开窗口，由用户自己操作。
- 不要在用户没明确同意时加 `--live` 正式发布，也不要打开 `pipeline.auto_publish_live`。
- 不要点赞、关注、评论、收藏别人的内容；不要做伪造指纹、反检测、养号刷量。
- 遇到 Instagram 429 / 操作受限就停，不要重试硬撞。
- 不要把 `data/` 里的任何东西（Cookie、账号、素材）提交到 git 或发到别处。
- 不要用转载号（预设 `collect.blacklist`）的素材；授权要找原作者。

## 代码结构
```
autopilot/
  core.py       路径、配置（data/config.json 叠在 config.example.json 上）、日志、锁、提醒
  collect.py    Instagram 搜集（Playwright，独立浏览器资料夹 data/browser/instagram）
  download.py   yt-dlp 下载
  materials.py  素材索引、画面分析、标记
  editor.py     自动挑镜头 + ffmpeg 渲染（模板在预设 templates 里）
  browsers.py   账号环境：local（内置 Chromium）/ tkfarm / hubstudio
  proxies.py    IP 库（data/proxies.json）：批量导入、检测出口 IP；账号 proxy_id 指向库里一条，优先于手填的 proxy
  nodes.py      节点链接（vless/vmess/trojan/ss/hy2/tuic）→ 本机 sing-box 代理端口（内核自动下载到 tools/sing-box/）
  shrink.py     压缩：渲染限码率；发布前把大视频压一份小的（data/cache/upload/），原文件不动
  publisher.py  TikTok Studio 上传、文案、可见范围、定时、作品数据同步、置顶评论
  pipeline.py   每日流水线
  scheduler.py  Windows 计划任务
  panel.py      网页面板后端（web/panel.html 是前端）
  cli.py        命令行
presets/        题材预设（新题材：new-topic 或面板「题材」页）
tkfarm/         tk-farm 程序（安装时复制到软件旁边的 tk-farm 文件夹；它的 profiles/ profiles.csv accounts.json 是用户私人数据）
```
改代码后跑 `python -m autopilot doctor` 和 `python -m unittest discover tests`。
