# 用 AI 智能体搜集素材（可选，替代或补充 `python -m autopilot collect`）

适合：智能体有浏览器工具，并且用户已经在那个浏览器里登录了 Instagram。
智能体能看图，比程序的颜色判断更准（能看出有没有人、手、字幕、AI 画面）。
可以把这份提示词设成每天的定时任务（Codex 自动化 / Claude 定时任务）。

---

每日任务：为 TikTok 萌宠混剪账号，在 Instagram 上搜集当天「不重复、原创、爆火」的短视频素材链接，
交给本仓库的下载器。题材规则在 `presets/<preset>.json`（preset 名在 `data/config.json`），用中文汇报。

1. 读预设：`collect.good_creators`（好博主）、`other_creators`、`keywords`、`blacklist`（转载号）、
   `credit_markers`、`min_likes`、`min_likes_target_look`，以及 `look.description` 和 `rules`。
2. 去重：`data/collect/collected.json` 和 `data/collect/seen.json` 里的帖子代码都跳过。
3. 来源：先看每个好博主的 `https://www.instagram.com/<博主>/reels/`，再轮换其它博主和关键词页
   `https://www.instagram.com/explore/search/keyword/?q=%23<标签>`。每页滚动约 6 次收集帖子代码。
4. 判断每条：读 `/p/<代码>/` 的 og:url（含 `/reel/` 才是视频，并给出博主名）、og:description（点赞数、文案）、
   og:image（缩略图，用眼睛看）。
   - 好博主：不看点赞，只看画面是否符合 `look.description` 和 `rules`。
   - 其他原创号：点赞 ≥ `min_likes`；符合外观的放宽到 ≥ `min_likes_target_look`。
   - 转载号、文案里有 credit_markers 的：不收，并在汇报里列出新发现的转载号。
5. 防封号：只读页面，不点赞、不关注、不收藏、不评论；请求之间停 1 秒以上；遇到 429 / 操作受限立即停止。
6. 交付：把收到的链接用 `python -m autopilot add-links <链接...>` 写进今天的链接文件
   （或写一个文本文件再 `add-links --file`），然后 `python -m autopilot download`。
7. 汇报：收了多少条（其中符合外观的多少条）、最高赞的 3 条、新发现的原创博主（建议加进预设 good_creators 的标出来）、
   新发现的转载号、是否遇到限流。
