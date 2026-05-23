# pachong — URL / local video → AI analysis

## Unified entry (`analyze_url.py`)

One command for **Bilibili links** and **local video files**:

```bash
cd pachong

# B站：文案 + 字幕 + 评论 + 文本摘要（默认拉评论并 Ollama 摘要；不下载视频）
python analyze_url.py "https://www.bilibili.com/video/BVxxxxxxxxxx" -o report.txt

# 本机视频：听 (Whisper) + 看 (截帧+llava) + 摘要
python analyze_url.py "D:\path\to\video.mp4" -o report.txt

# 任意网页：Open Graph / JSON-LD / HTML 表格 / CMS 列表 / RSS
python analyze_url.py "https://example.com/blog" -o report.txt

# 批量：从 txt/csv/json 读取很多链接，逐个抓取后合并一份报告
python batch_links.py links.txt -o merged_report.txt
```

Optional `cookie.txt` in this folder (gitignored) is auto-used for Bilibili when present.

| Target | What you get |
|--------|----------------|
| Bilibili URL / BV | Title, desc, subtitles, comments, text summary |
| Any `http(s)` page | OG meta, JSON-LD, HTML tables, CMS headlines, RSS items |
| Local `.mp4` etc. | Transcript, frame captions, merged summary |

Lower-level scripts: `bilibili_video_copy.py`, `local_video_understand.py`.

### Web 前端界面

```bash
cd pachong
pip install -r requirements-web.txt
python web/app.py
```

浏览器打开 **http://127.0.0.1:8765/**（仅本机）。标签页：**B 站视频/主页**、**任意网页**、**主题采集**、**批量/发现**、**本地视频**。

**Scrapling 抓取引擎**（可选，推荐）：静态页用 `curl_cffi`，正文过短可自动用 Playwright 重抓；Web 各表单可选引擎与 `.md` 报告。

```bash
pip install -r requirements-scrapling.txt
scrapling install   # dynamic / stealth 需要浏览器
```

### 整理成文件夹（每页独立文件）

采集完成后可导出到 `pachong/exports/主题名_时间戳/`：

- `merged_report.txt` — 合并长报告  
- `manifest.json` — 总清单  
- `search_links.txt` — 主题采集时的入选链接  
- `pages/001_标题/` — 每页 `page.txt`、`article.txt`、`meta.json`、`images/`  

```bash
# 主题采集并导出
python search_collect.py -q "东北虎" --platforms bing,csdn --fetch \
  --export-dir exports/dongbei_tiger --export-images

# 批量链接文件
python batch_links.py links.txt --export-dir exports/batch_run --content-mode
```

Web 界面勾选 **「采集完成后整理到文件夹」** 即可；完成后结果区会显示导出路径。

### AI 主导采集（Planner + 结构化 + 语料综述）

勾选 Web **「AI 主导采集」**（或 CLI `--ai-led`）后流程为：

1. **规划** `ai_planner.py` — 子查询、平台、详细 `user_need`、噪声词  
2. **多查询搜索** — 合并 SERP 结果并去重  
3. **质检** — 正文 AI + 可选配图视觉 AI  
4. **结构化** — 每页 `structured.json`（摘要、要点、实体、步骤）  
5. **语料** — 去重相似页 + `corpus_synthesis.md` 综述  

```bash
python search_collect.py -q "LoRA 大模型微调" --platforms csdn,bing --fetch --ai-led \
  --export-dir exports/lora --export-images
```

导出目录额外包含：`crawl_plan.json`、`corpus_synthesis.md`、`pages/*/structured.json`。

需本机 `ollama serve`；配图校验另需 `ollama pull llava`。

### Agent 抓取 + 审核队列

- **Agent 抓取**：正文过短或 HTTP 失败时，自动依次尝试 `scrapling` → `dynamic` → `stealth`（见 `ai_agent.py`）。
- **审核队列**：AI 打分在 5–6 分之间的页面进入「待审核」，Web 结果区可 **采纳/拒绝** 后点 **应用审核结果** 更新报告；导出目录含 `review_queue.json`。

### 第一步：种子 URL 库 + 自动发现链接

已整理各平台/领域的 **hub 入口**（排行榜、频道、搜索、话题）：

```
pachong/seeds/
  hubs/platforms/   # bilibili, csdn, zhihu, juejin, github, docs, forums
  hubs/domains/     # programming, ai_ml, exam_cs, data_db, career, security
  hubs/master_hubs.txt
  discovered/       # discover 脚本输出
```

```bash
# 从 hub 页抓取页面内文章/视频链接
python discover_links.py seeds/hubs/platforms/csdn.txt

# 再批量提取正文
python batch_links.py seeds/discovered/csdn_links.txt -o report.txt
```

详见 `seeds/README.md`。

**按关键词搜索再抓取**（适合「模型」「某一技术点」）：

```bash
python search_collect.py --query "Transformer 注意力机制" --platforms csdn,juejin,bilibili --top 40
python search_collect.py --query "大模型微调" --fetch --max-fetch 25
```

**AI 决定「哪些页值得爬」**（本机 [Ollama](https://ollama.com)，与 B 站摘要同一套）：

1. **阶段一（SERP）**：只看搜索结果的标题/摘要，让模型打分，低于阈值的链接**不进入**阶段二。
2. **阶段二（进页后）**：抓取正文摘要后再判一次，不相关的页面标记失败、不写入有效结果。
3. **配图（可选）**：从正文里抽最多 4 张图，交给 Ollama 视觉模型（如 `llava`）判断是否与搜索主题一致；明显跑题的页面会跳过。

Web：**主题采集** → 填写「你的具体需求」→ 勾选 **AI 筛选** → **采集相关内容**。  
CLI 示例（东北虎：不要电影/球队噪声）：

```bash
ollama serve
ollama pull llama3.2:latest

python search_collect.py -q "东北虎" --platforms bilibili,bing --fetch --max-fetch 15 \
  --user-need "只要野生东北虎保护、种群、栖息地科普或新闻，不要电影《东北虎》、球队、游戏" \
  --ai-filter --ai-min-score 6
```

实现见 `ai_relevance.py`；Ollama 不可用时会回退到关键词匹配。

**高相关 + 充实正文**（默认开启，`--quality-mode`）：

- 搜索打分参考标题与摘要长度；`--min-score` 建议 ≥3.5
- 进页后丢弃正文过短页（默认 ≥400 字，避免空壳列表页）
- 报告单页正文最多约 5 万字；图片最多 80 张；优先最长正文 DOM 区域

```bash
python search_collect.py -q "LoRA 微调" --platforms csdn,bing --fetch --max-fetch 15 \
  --user-need "大语言模型 LoRA/PEFT 教程与原理，不要 SD 绘图" \
  --ai-filter --min-article-chars 500
```

### 批量链接文件格式

- 支持 `.txt` / `.md` / `.csv` / `.json`（UTF-8）
- 每行一个 `http(s)://…`，或一行内多个链接；`#` 开头为注释
- 单独一行 `BV1xxxxxxxxxx` 会自动补全为 B 站视频链接
- CLI：`python batch_links.py your_links.txt -o merged.txt`（可选 `--max-urls 50 --sleep 0.5`）
- Web：**批量链接** 标签页上传文件或粘贴列表

- **任意网页**：`web_page_extract.py` — Open Graph、JSON-LD、HTML 表格、WordPress 等 CMS 列表、RSS/Atom；需 `beautifulsoup4`（见 `requirements-web.txt`）。
- B 站页仍用专用 API；纯前端渲染且无公开 JSON 的页面可能只能得到标题/摘要。

B 站标签页会嵌入 **官方 HTML5 播放器**（`player.bilibili.com` iframe），在页面内直接播放，**不下载**视频文件，也**不需要**旧版开放平台 `appkey`/`sign`。可点「仅加载播放器」快速预览，或「开始分析」后同时显示播放与文案报告。多分 P 可在表单填「分 P 序号」，或链接带 `?p=2`。

环境变量（可选）：`PACHONG_WEB_PORT=8765`、`PACHONG_WEB_HOST=127.0.0.1`

---

## What `bilibili_space.py` does

`bilibili_space.py` fetches **user space (主页)** metadata via public APIs:

- Profile: nickname, UID, sign, level, fans/following/likes, avatar URL
- Optional **uploaded video list** (WBI `arc/search`; may need full Cookie in `cookie.txt` if you get 412)

```bash
python bilibili_space.py "https://space.bilibili.com/123456" -o space.txt
python analyze_url.py "https://space.bilibili.com/123456"
```

## What `bilibili_video_copy.py` does

`bilibili_video_copy.py` calls Bilibili **public JSON APIs** to collect:

- Video **title** and **description** (简介), often what creators mean by “视频文案” in a loose sense
- **Subtitle text** when the player API returns subtitle URLs (merged into plain lines)
- **Comments** (optional `--comments`): top-level replies via `x/v2/reply`, paginated; includes **commenter profile fields** from the API (`UID`, nickname, level, 大会员, 认证, signature, avatar URL, space link) and optional **filters** (`--comment-keyword`, `--comment-user`, `--comment-mid`, `--comment-min-likes`, `--comment-min-level`, `--comment-vip-only`, etc.). Web UI shows an interactive comment list with server + in-page filters.

**Multi-part (分P) videos:** if the `view` API returns more than one page, the script **loops every P**, uses each page’s `cid`, and prints a block per part (title + optional per-P `desc` + subtitles). Single-P output stays the compact format.

It does **not** download video files.

## Requirements

- Python **3.10+** (uses `str | None` syntax)
- **Standard library only** (no `pip install`)

## Usage

```bash
python bilibili_video_copy.py "https://www.bilibili.com/video/BVxxxxxxxxxx"
```

Write to a file:

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" -o out.txt
```

Long collections: limit how many parts to fetch while testing (each part needs a few HTTP calls):

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --max-parts 5 -o sample.txt
```

Only the **first** part (legacy single-P behavior):

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --first-p-only
```

**Content summary** (no video download — uses title, description, subtitles, optional comments; calls **local Ollama** by default):

```bash
# Ensure Ollama is running: ollama serve
python bilibili_video_copy.py "BVxxxxxxxxxx" --summarize -o out.txt
```

Rule-based only (no LLM):

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --summarize --no-ollama -o out.txt
```

Custom model / host:

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --summarize --ollama-model llama3.2:latest --ollama-host http://127.0.0.1:11434 -o out.txt
```

Summary quality depends on **subtitles**; without CC, output may only reflect the title. Use `--cookie` if subtitles need login.

### 真正「看懂视频」（画面 + 声音）

`bilibili_video_copy.py` **不会**下载或解码 B 站视频流。若目标是**模型识别视频里讲了什么、画面有什么**，需要：

1. 用**合法方式**得到本地视频文件（官方缓存、自有版权素材等）；  
2. 用 **`local_video_understand.py`** 对**本地文件**做分析：

| 模式 | 做什么 | 依赖 |
|------|--------|------|
| `audio` | 语音 → 文字（Whisper）→ 再摘要 | `ffmpeg` + `pip install openai-whisper` |
| `vision` | 均匀截帧 → 视觉模型描述画面 | `ffmpeg` + `ollama pull llava`（或其它视觉模型） |
| `both` | 上面两者合并后由文本模型写总摘要 | 两者 |

```bash
ollama serve
ollama pull llava
pip install openai-whisper

python local_video_understand.py "D:\path\to\video.mp4" --mode both -o understand.txt
```

仅听声音、不看画面：`--mode audio`。仅画面、不转写：`--mode vision`。

**Comments** (uses video `aid` as `oid`; top-level + a few inline sub-replies per thread):

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --comments -o out.txt
```

More comment pages (default 5 × 20), sort by time:

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --comments --comment-pages 10 --comment-sort 0 -o out.txt
```

If subtitles are empty but the web player shows them, try passing a **Cookie** that includes `SESSDATA` (logged-in browser). Do **not** commit real cookies.

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --cookie "SESSDATA=your_value_here" -o out.txt
```

### 登录 / Cookie（评论为空、字幕要登录时常用）

`SESSDATA` 是 **HttpOnly**，在地址栏用 `javascript:` 拿不到，必须从开发者工具复制。

1. 用 **Chrome / Edge** 打开 [哔哩哔哩](https://www.bilibili.com) 并 **登录**。  
2. 按 **F12** 打开开发者工具 → **应用程序**（Application）→ 左侧 **Cookie** → `https://www.bilibili.com`。  
3. 找到 **`SESSDATA`**，复制其 **值**（很长一串）。  
4. 任选一种方式传给脚本（不要发到公网、不要提交到 Git）：

**方式 A：文件（推荐，避免 PowerShell 引号问题）**

新建 `pachong/cookie.txt`（已加入 `.gitignore`），**整行只写**（把 `你的值` 换成刚复制的值）：

```text
SESSDATA=你的值
```

然后：

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --comments --cookie-file cookie.txt -o out.txt
```

**方式 B：命令行**

```bash
python bilibili_video_copy.py "BVxxxxxxxxxx" --comments --cookie "SESSDATA=你的值" -o out.txt
```

若仍无评论：可能是 **稿件关闭评论、仅粉丝可评、或确实无评论**；在网页里用同一账号打开该视频评论区确认。

## Compliance

- Use only for videos you may access; follow Bilibili terms, copyright, and privacy rules.
- Add delay between requests (`--sleep`); do not hammer APIs.
- For commercial or high-volume needs, use **official** data or licensed providers.

## Limits

- Some videos have **no** open subtitles via this API path.
- **Comments** depend on稿件是否开放评论、是否需登录；接口字段可能随站点调整。
- Bilibili may change APIs or require **WBI signing** / stricter auth for some endpoints; this script favors simplicity over full parity with the web app.
