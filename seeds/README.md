# 种子 URL 库（知识采集 · 第一步）

本目录存放**各平台、各领域的入口页（hub）**，用于发现大量内容链接，再交给 `discover_links.py` → `batch_links.py` 抓取正文。

## 目录结构

```
seeds/
  hubs/platforms/     # 按平台：B站、CSDN、知乎、掘金…
  hubs/domains/       # 按领域：编程、AI、考试、数学…
  hubs/master_hubs.txt
  discovered/         # 运行 discover 后生成的内容链接（可 gitignore）
```

## 搜索优先（推荐：模型 / 某一主题）

先在各站**站内搜索**你的关键词，按标题相关度筛选，再抓取正文：

```bash
# 例：大模型 / LoRA / Transformer
python search_collect.py --query "大模型 LoRA 微调" --platforms csdn,juejin,bilibili --top 40

# 满意后一键抓取合并报告
python search_collect.py --query "大模型 LoRA 微调" --platforms csdn,juejin --top 30 --fetch

# 人工删改清单后再抓
python search_collect.py --query "..." --from-manifest seeds/discovered/search_xxx_manifest.json --fetch
```

平台可选：`csdn` `juejin` `zhihu` `bilibili` `github` `segmentfault`

## 两步工作流（固定 hub 种子）

### 1）从 hub 发现内容链接

```bash
cd pachong
pip install beautifulsoup4   # 推荐

# 全部 hub（较慢，链接多）
python discover_links.py seeds/hubs/master_hubs.txt

# 只跑某一平台
python discover_links.py seeds/hubs/platforms/csdn.txt -o seeds/discovered/csdn_links.txt

# 每个 hub 最多 80 条，间隔 0.5 秒
python discover_links.py seeds/hubs/platforms/bilibili.txt --limit-per-hub 80 --sleep 0.5
```

输出默认在 `seeds/discovered/<种子名>_links.txt`。

### 2）批量抓取正文并合并

```bash
python batch_links.py seeds/discovered/csdn_links.txt -o reports/csdn_merged.txt --max-urls 50
```

Web 界面：**批量链接** → 上传 `discovered/*_links.txt`。

## 文件说明

| 文件 | 用途 |
|------|------|
| `hubs/platforms/*.txt` | 各站排行榜、分区、导航、搜索入口 |
| `hubs/domains/*.txt` | 跨平台同一主题（如 Python、数据结构） |
| `hubs/master_hubs.txt` | 上述 hub 合集 |
| `hubs/direct_articles.txt` | 少量高质量单篇（可跳过 discover 直接 batch） |

## 注意

- Hub 页多为**列表/榜单**，需登录的站请配置 `cookie.txt`。
- 知乎、部分 CSDN 列表反爬较严，发现链接可能偏少，可改用 `direct_articles.txt` 或手动补链。
- B 站排行榜类 hub 建议用 **B 站标签页** 的 `batch_links` + Cookie，或专用 API（`bilibili_url.py`）。
- 请遵守各平台服务条款，控制频率（`--sleep`），仅用于个人学习。

## 自行扩充

在对应 `.txt` 中加一行 URL，`#` 开头写注释即可。格式示例：

```
# [平台:csdn] [领域:算法] 算法频道导航
https://blog.csdn.net/nav/algorithm
```
