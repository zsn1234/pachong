# 平台与领域索引（快速查阅）

## 按平台（`hubs/platforms/`）

| 文件 | 平台 | 主要 hub 类型 | 发现出的链接类型 |
|------|------|---------------|------------------|
| `bilibili.txt` | B 站 | 排行榜、分区、专栏首页 | 视频 BV、专栏 cv |
| `csdn.txt` | CSDN | 频道 nav、站内搜索 | 博客文章 details |
| `zhihu.txt` | 知乎 | 话题、专栏广场 | 专栏 p/、问题 |
| `juejin.txt` | 掘金 | 分类、标签 | post/ 文章 |
| `github.txt` | GitHub | Awesome、Trending | 仓库、Wiki |
| `docs_official.txt` | 官方文档 | MDN、Python、React… | 文档章节页 |
| `forums.txt` | 社区 | SF、牛客、力扣 | 讨论、题单 |

## 按领域（`hubs/domains/`）

| 文件 | 领域 |
|------|------|
| `programming.txt` | 通用编程、前后端 |
| `ai_ml.txt` | AI / ML / 大模型 |
| `exam_cs.txt` | 考研 408、期末、题库 |
| `data_db.txt` | 数据库、大数据 |
| `career.txt` | 求职、面试 |
| `security.txt` | 安全、CTF |

## 推荐起步组合

1. **计算机考试资料**：`domains/exam_cs.txt` → discover → batch  
2. **学 Python**：`platforms/csdn.txt` + `platforms/docs_official.txt`  
3. **面试八股**：`domains/career.txt` + `platforms/forums.txt`  
4. **视频教程**：`platforms/bilibili.txt`（需 cookie）  

## 命令速查

```bash
python discover_links.py seeds/hubs/domains/exam_cs.txt
python batch_links.py seeds/discovered/exam_cs_links.txt -o reports/exam_cs.txt --max-urls 30
```
