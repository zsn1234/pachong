(function () {
  const tabs = document.querySelectorAll(".tab");
  const panelBili = document.getElementById("panel-bili");
  const panelLocal = document.getElementById("panel-local");
  const panelWeb = document.getElementById("panel-web");
  const panelBatch = document.getElementById("panel-batch");
  const panelSearch = document.getElementById("panel-search");
  const formBili = document.getElementById("form-bili");
  const formLocal = document.getElementById("form-local");
  const formWeb = document.getElementById("form-web");
  const formBatch = document.getElementById("form-batch");
  const formSearch = document.getElementById("form-search");
  const formDiscover = document.getElementById("form-discover");
  const btnSearchPreview = document.getElementById("btn-search-preview");
  const btnDiscoverFetch = document.getElementById("btn-discover-fetch");
  const output = document.getElementById("output");
  const statusEl = document.getElementById("status");
  const btnCopy = document.getElementById("btn-copy");
  const btnDownload = document.getElementById("btn-download");
  const btnLoadPlayer = document.getElementById("btn-load-player");
  const frameWrap = document.getElementById("frame-wrap");
  const frameImg = document.getElementById("frame-img");
  const playerWrap = document.getElementById("player-wrap");
  const biliPlayer = document.getElementById("bili-player");
  const playerMeta = document.getElementById("player-meta");
  const biliWatchLink = document.getElementById("bili-watch-link");
  const commentsWrap = document.getElementById("comments-wrap");
  const commentsList = document.getElementById("comments-list");
  const commentsStats = document.getElementById("comments-stats");
  const liveFilterKeyword = document.getElementById("live-filter-keyword");
  const liveFilterUser = document.getElementById("live-filter-user");
  const liveFilterMinLikes = document.getElementById("live-filter-min-likes");
  const btnApplyLiveFilter = document.getElementById("btn-apply-live-filter");
  const btnResetLiveFilter = document.getElementById("btn-reset-live-filter");
  const spaceWrap = document.getElementById("space-wrap");
  const spaceAvatar = document.getElementById("space-avatar");
  const spaceName = document.getElementById("space-name");
  const spaceMeta = document.getElementById("space-meta");
  const spaceSign = document.getElementById("space-sign");
  const spaceLink = document.getElementById("space-link");
  const spaceVideos = document.getElementById("space-videos");
  const aiAnalysisWrap = document.getElementById("ai-analysis-wrap");
  const aiVideoSummary = document.getElementById("ai-video-summary");
  const aiCommentsSummary = document.getElementById("ai-comments-summary");
  const webArticleWrap = document.getElementById("web-article-wrap");
  const webArticleBody = document.getElementById("web-article-body");
  const mediaGalleryWrap = document.getElementById("media-gallery-wrap");
  const mediaGalleryMeta = document.getElementById("media-gallery-meta");
  const mediaImagesSection = document.getElementById("media-images-section");
  const mediaImagesGrid = document.getElementById("media-images-grid");
  const mediaVideosSection = document.getElementById("media-videos-section");
  const mediaVideosList = document.getElementById("media-videos-list");
  const mediaLightbox = document.getElementById("media-lightbox");
  const mediaLightboxImg = document.getElementById("media-lightbox-img");
  const mediaLightboxCaption = document.getElementById("media-lightbox-caption");
  const mediaLightboxClose = document.getElementById("media-lightbox-close");
  const spaceListHint = document.querySelector(".space-list-hint");

  let lastReport = "";
  let lastReportFormat = "txt";
  let lastBatchSnapshot = null;
  let lastReviewQueue = [];
  let reviewDecisions = {};
  let allCommentsFlat = [];
  let listContext = null;

  const reviewQueueWrap = document.getElementById("review-queue-wrap");
  const reviewQueueList = document.getElementById("review-queue-list");
  const reviewQueueMeta = document.getElementById("review-queue-meta");
  const btnReviewApply = document.getElementById("btn-review-apply");
  const btnReviewApproveAll = document.getElementById("btn-review-approve-all");

  function applyReportMeta(data) {
    if (data && data.report_format) {
      lastReportFormat = data.report_format === "md" ? "md" : "txt";
    }
  }

  function noteWithEngine(note, data) {
    let n = note || "";
    const eng = data && data.fetch_engine;
    if (eng) n += (n ? " · " : "") + `抓取: ${eng}`;
    if (data && data.report_format === "md") n += (n ? " · " : "") + "Markdown";
    if (data && data.export_dir) {
      n += (n ? "\n" : "") + `已导出: ${data.export_dir}`;
    }
    if (data && data.ai_led && data.crawl_plan) {
      const cp = data.crawl_plan;
      n += (n ? "\n" : "") + `AI 计划: ${cp.primary_query || ""}`;
      if (cp.sub_queries && cp.sub_queries.length) {
        n += ` · 子查询 ${cp.sub_queries.length} 个`;
      }
    }
    return n;
  }

  async function loadScraplingStatus() {
    const el = document.getElementById("scrapling-status");
    if (!el) return;
    try {
      const res = await fetch("/api/scrapling/status");
      const data = await res.json();
      if (data.fetchers) {
        el.textContent = "Scrapling 抓取已就绪（auto / 浏览器回退可用）";
        el.classList.add("scrapling-ok");
      } else {
        el.textContent = data.hint || "未安装 Scrapling，将使用 urllib";
        el.classList.remove("scrapling-ok");
      }
    } catch {
      el.textContent = "抓取引擎状态未知";
    }
  }

  loadScraplingStatus();

  function hideReviewQueue() {
    if (!reviewQueueWrap) return;
    reviewQueueWrap.hidden = true;
    if (reviewQueueList) reviewQueueList.innerHTML = "";
    lastReviewQueue = [];
    reviewDecisions = {};
    lastBatchSnapshot = null;
    if (btnReviewApply) btnReviewApply.disabled = true;
    if (btnReviewApproveAll) btnReviewApproveAll.disabled = true;
  }

  function renderReviewQueue() {
    if (!reviewQueueWrap || !reviewQueueList) return;
    if (!lastReviewQueue.length) {
      hideReviewQueue();
      return;
    }
    reviewQueueWrap.hidden = false;
    if (btnReviewApply) btnReviewApply.disabled = !lastBatchSnapshot;
    if (btnReviewApproveAll) btnReviewApproveAll.disabled = false;
    const pending = lastReviewQueue.filter(
      (it) => (reviewDecisions[it.index] || "pending") === "pending"
    ).length;
    if (reviewQueueMeta) {
      reviewQueueMeta.textContent = `共 ${lastReviewQueue.length} 条 · 待处理 ${pending} 条`;
    }
    reviewQueueList.innerHTML = lastReviewQueue
      .map((it) => {
        const idx = it.index;
        const action = reviewDecisions[idx] || "pending";
        const cls =
          action === "approve" ? "is-approved" : action === "reject" ? "is-rejected" : "";
        const title = escapeHtml(it.title || it.final_url || "无标题");
        const url = escapeHtml(it.final_url || it.input_url || "");
        const kind = escapeHtml(it.kind || "text");
        const score = it.score != null ? Number(it.score).toFixed(1) : "?";
        const reason = escapeHtml(it.reason || "");
        return `<article class="review-card ${cls}" data-idx="${idx}">
  <p class="review-card-title">${title}</p>
  <p class="review-card-meta">${kind} · AI ${score} 分 · <a href="${url}" target="_blank" rel="noopener">打开</a></p>
  <p class="review-card-reason">${reason}</p>
  <div class="review-card-actions">
    <button type="button" class="btn ghost btn-review-approve" data-idx="${idx}">采纳</button>
    <button type="button" class="btn ghost btn-review-reject" data-idx="${idx}">拒绝</button>
  </div>
</article>`;
      })
      .join("");
  }

  function ingestReviewPayload(data) {
    lastReviewQueue = Array.isArray(data.review_queue) ? data.review_queue : [];
    lastBatchSnapshot = data.batch_snapshot || null;
    reviewDecisions = {};
    lastReviewQueue.forEach((it) => {
      reviewDecisions[it.index] = "pending";
    });
    renderReviewQueue();
  }

  async function applyReviewDecisions() {
    if (!lastBatchSnapshot) {
      setStatus("无批次数据，请重新采集", "error");
      return;
    }
    const decisions = {};
    Object.keys(reviewDecisions).forEach((k) => {
      const v = reviewDecisions[k];
      if (v === "approve" || v === "reject") decisions[k] = v;
    });
    setLoading(true);
    try {
      const res = await fetch("/api/review/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          batch_snapshot: lastBatchSnapshot,
          decisions,
        }),
      });
      const data = await res.json();
      if (!data.ok) {
        setStatus(data.error || "审核失败", "error");
        return;
      }
      lastReport = data.report || lastReport;
      output.textContent = lastReport;
      lastBatchSnapshot = data.batch_snapshot || lastBatchSnapshot;
      ingestReviewPayload(data);
      setStatus(
        `审核已应用：采纳 ${data.approved || 0} · 拒绝 ${data.rejected || 0} · 仍待审 ${data.pending_review || 0}`,
        "loading"
      );
    } catch (err) {
      setStatus(String(err.message || err), "error");
    } finally {
      setLoading(false);
    }
  }

  if (reviewQueueList) {
    reviewQueueList.addEventListener("click", (e) => {
      const approve = e.target.closest(".btn-review-approve");
      const reject = e.target.closest(".btn-review-reject");
      if (approve) {
        reviewDecisions[Number(approve.dataset.idx)] = "approve";
        renderReviewQueue();
      }
      if (reject) {
        reviewDecisions[Number(reject.dataset.idx)] = "reject";
        renderReviewQueue();
      }
    });
  }
  if (btnReviewApply) {
    btnReviewApply.addEventListener("click", () => applyReviewDecisions());
  }
  if (btnReviewApproveAll) {
    btnReviewApproveAll.addEventListener("click", () => {
      lastReviewQueue.forEach((it) => {
        reviewDecisions[it.index] = "approve";
      });
      renderReviewQueue();
    });
  }

  function setTab(name) {
    tabs.forEach((t) => {
      const on = t.dataset.tab === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    panelBili.classList.toggle("active", name === "bili");
    panelLocal.classList.toggle("active", name === "local");
    if (panelWeb) panelWeb.classList.toggle("active", name === "web");
    if (panelBatch) panelBatch.classList.toggle("active", name === "batch");
    if (panelSearch) panelSearch.classList.toggle("active", name === "search");
    if (name !== "bili") {
      hidePlayer();
      hideComments();
      if (name !== "web" && name !== "batch" && name !== "search") hideSpace();
    }
  }

  tabs.forEach((t) => {
    t.addEventListener("click", () => setTab(t.dataset.tab));
  });

  function setStatus(msg, kind) {
    if (!msg) {
      statusEl.hidden = true;
      statusEl.textContent = "";
      statusEl.className = "status";
      return;
    }
    statusEl.hidden = false;
    statusEl.textContent = msg;
    statusEl.className = "status " + (kind || "");
  }

  function setButtons(enabled) {
    btnCopy.disabled = !enabled;
    btnDownload.disabled = !enabled;
  }

  function setLoading(on) {
    formBili.querySelector(".btn.primary").disabled = on;
    formLocal.querySelector(".btn.primary").disabled = on;
    if (formWeb) formWeb.querySelector(".btn.primary").disabled = on;
    if (formBatch) formBatch.querySelector(".btn.primary").disabled = on;
    if (formSearch) {
      formSearch.querySelectorAll("button").forEach((b) => {
        b.disabled = on;
      });
    }
    if (formDiscover) {
      formDiscover.querySelectorAll("button").forEach((b) => {
        b.disabled = on;
      });
    }
    if (btnLoadPlayer) btnLoadPlayer.disabled = on;
    if (on) {
      setStatus("分析中，请稍候（本地视频可能需数分钟）…", "loading");
    }
  }

  function hidePlayer() {
    if (!playerWrap) return;
    playerWrap.hidden = true;
    if (biliPlayer) biliPlayer.removeAttribute("src");
  }

  function showPlayer(player) {
    if (!player || !player.embed_url || !playerWrap) {
      hidePlayer();
      return;
    }
    biliPlayer.src = player.embed_url;
    const parts = [];
    if (player.bvid) parts.push(player.bvid);
    if (player.page > 1) parts.push("P" + player.page);
    if (player.part_title) parts.push(player.part_title);
    playerMeta.textContent = parts.join(" · ") || "";
    biliWatchLink.href = player.watch_url || "#";
    playerWrap.hidden = false;
  }

  function hideComments() {
    if (!commentsWrap) return;
    commentsWrap.hidden = true;
    if (commentsList) commentsList.innerHTML = "";
    allCommentsFlat = [];
  }

  function hideSpace() {
    if (!spaceWrap) return;
    spaceWrap.hidden = true;
    if (spaceVideos) spaceVideos.innerHTML = "";
    if (spaceAvatar) spaceAvatar.removeAttribute("src");
    listContext = null;
  }

  function hideWebArticle() {
    if (!webArticleWrap) return;
    webArticleWrap.hidden = true;
    if (webArticleBody) webArticleBody.textContent = "";
  }

  function hideMediaLightbox() {
    if (!mediaLightbox) return;
    mediaLightbox.hidden = true;
    mediaLightbox.setAttribute("aria-hidden", "true");
    if (mediaLightboxImg) mediaLightboxImg.removeAttribute("src");
    if (mediaLightboxCaption) mediaLightboxCaption.textContent = "";
  }

  function openMediaLightbox(src, caption, referer) {
    if (!mediaLightbox || !mediaLightboxImg) return;
    mediaLightboxImg.src = imageProxyPath(src, referer);
    if (mediaLightboxCaption) {
      mediaLightboxCaption.textContent = caption || "";
    }
    mediaLightbox.hidden = false;
    mediaLightbox.setAttribute("aria-hidden", "false");
  }

  function hideMediaGallery() {
    hideMediaLightbox();
    if (!mediaGalleryWrap) return;
    mediaGalleryWrap.hidden = true;
    if (mediaGalleryMeta) mediaGalleryMeta.textContent = "";
    if (mediaImagesGrid) mediaImagesGrid.innerHTML = "";
    if (mediaVideosList) mediaVideosList.innerHTML = "";
    if (mediaImagesSection) mediaImagesSection.hidden = true;
    if (mediaVideosSection) mediaVideosSection.hidden = true;
  }

  function normalizeMediaItems(raw) {
    if (!raw || !raw.length) return [];
    return raw
      .map((m) => ({
        kind: m.kind === "video" ? "video" : "image",
        url: String(m.url || "").trim(),
        title: String(m.title || "").trim(),
        alt: String(m.alt || "").trim(),
        page_url: String(m.page_url || "").trim(),
        page_title: String(m.page_title || "").trim(),
      }))
      .filter((m) => m.url.startsWith("http"));
  }

  function mediaItemsFromPayload(data) {
    if (!data) return [];
    if (Array.isArray(data.media_items) && data.media_items.length) {
      return normalizeMediaItems(data.media_items);
    }
    return normalizeMediaItems([
      ...(data.images || []).map((m) => ({ ...m, kind: "image" })),
      ...(data.videos || []).map((m) => ({ ...m, kind: "video" })),
    ]);
  }

  function videoEmbedInfo(url) {
    const u = String(url || "").trim();
    if (!u) return null;
    const bvid = bvidFromUrl(u);
    if (bvid) {
      return {
        type: "iframe",
        src:
          "https://player.bilibili.com/player.html?bvid=" +
          encodeURIComponent(bvid) +
          "&high_quality=1&autoplay=0",
        bvid,
      };
    }
    let m = u.match(/(?:youtube\.com\/watch\?v=|youtu\.be\/)([\w-]{6,})/i);
    if (m) {
      return {
        type: "iframe",
        src: "https://www.youtube-nocookie.com/embed/" + encodeURIComponent(m[1]),
      };
    }
    m = u.match(/v\.qq\.com\/x\/cover\/[\w/]+\/([\w]+)\.html/i);
    if (m) {
      return {
        type: "iframe",
        src:
          "https://v.qq.com/txp/iframe/player.html?vid=" + encodeURIComponent(m[1]),
      };
    }
    if (/\.(mp4|webm|ogg)(\?|$)/i.test(u)) {
      return { type: "video", src: u };
    }
    return null;
  }

  function showMediaGallery(items, defaultReferer) {
    hideMediaGallery();
    const list = normalizeMediaItems(items);
    if (!list.length || !mediaGalleryWrap) return;

    const images = list.filter((m) => m.kind === "image");
    const videos = list.filter((m) => m.kind === "video");

    if (mediaGalleryMeta) {
      mediaGalleryMeta.textContent =
        `共 ${images.length} 张图片、${videos.length} 个视频/嵌入 · 点击图片可放大预览`;
    }

    if (mediaImagesGrid && images.length) {
      mediaImagesSection.hidden = false;
      mediaImagesGrid.innerHTML = images
        .map((m, i) => {
          const ref = m.page_url || defaultReferer || m.url;
          const cap = m.title || m.alt || `图片 ${i + 1}`;
          const src = imageProxyPath(m.url, ref);
          return `<figure class="media-image-card" data-raw-url="${escapeHtml(m.url)}" data-referer="${escapeHtml(ref)}" data-media-cap="${escapeHtml(cap)}">
  <img src="${escapeHtml(src)}" alt="${escapeHtml(cap)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.closest('.media-image-card').classList.add('is-broken')" />
  <figcaption class="media-image-cap">${escapeHtml(cap)}</figcaption>
</figure>`;
        })
        .join("");
    }

    if (mediaVideosList && videos.length) {
      mediaVideosSection.hidden = false;
      mediaVideosList.innerHTML = videos
        .map((m, i) => {
          const ref = m.page_url || defaultReferer || m.url;
          const title = m.title || m.alt || `视频 ${i + 1}`;
          const embed = videoEmbedInfo(m.url);
          let body = "";
          if (embed && embed.type === "iframe") {
            body = `<div class="media-video-embed"><iframe src="${escapeHtml(embed.src)}" title="${escapeHtml(title)}" allowfullscreen loading="lazy" referrerpolicy="no-referrer"></iframe></div>`;
          } else if (embed && embed.type === "video") {
            body = `<div class="media-video-embed"><video controls preload="metadata" src="${escapeHtml(embed.src)}" title="${escapeHtml(title)}">您的浏览器无法直接播放，请用下方链接打开。</video></div>`;
          } else {
            body = `<p class="hint" style="padding:0.5rem 0.65rem">该地址无法内嵌预览，请用下方按钮打开原页。</p>`;
          }
          let actions = `<a class="btn ghost btn-sm" href="${escapeHtml(m.url)}" target="_blank" rel="noopener noreferrer">打开原链接</a>`;
          if (embed && embed.bvid) {
            actions =
              `<button type="button" class="btn ghost btn-sm" data-action="load-player" data-bvid="${escapeHtml(embed.bvid)}">下方大播放器</button>` +
              actions;
          }
          if (ref && ref !== m.url) {
            actions += `<a class="btn ghost btn-sm" href="${escapeHtml(ref)}" target="_blank" rel="noopener noreferrer">来源页</a>`;
          }
          return `<article class="media-video-card">
  <div class="media-video-head"><strong>${escapeHtml(title)}</strong></div>
  ${body}
  <div class="media-video-actions">${actions}</div>
</article>`;
        })
        .join("");
    }

    mediaGalleryWrap.hidden = false;
  }

  function showWebArticle(text) {
    if (!webArticleWrap || !webArticleBody) return;
    const body = String(text || "").trim();
    if (!body) {
      hideWebArticle();
      return;
    }
    webArticleBody.textContent = body;
    webArticleWrap.hidden = false;
  }

  function sourceLabel(src) {
    const s = String(src || "");
    if (s === "popular") return "热门";
    if (s === "region") return "分区";
    if (s === "pgc") return "PGC";
    if (s === "weekly") return "每周必看";
    if (s === "precious") return "入站必刷";
    if (s === "auto" || s === "embedded") return "自动发现";
    if (s === "json-ld") return "结构化";
    if (s === "bilibili") return "B站";
    if (s === "web") return "网页";
    if (s === "batch") return "批量";
    if (s === "search") return "搜索";
    if (s === "discover") return "发现";
    if (s === "image") return "图片";
    if (s === "video") return "视频";
    if (s === "attachment") return "附件";
    if (s.startsWith("cms:")) return "CMS";
    if (s === "table-row") return "表格";
    if (s === "rss" || s === "atom") return "订阅";
    return s || "条目";
  }

  function showHomepageData(items, opts) {
    if (!spaceWrap) return;
    const listType = (opts && opts.listType) || "homepage";
    listContext = { type: listType, items: items || [] };
    hidePlayer();
    hideComments();
    const titleEl = document.getElementById("space-videos-title");
    if (titleEl) {
      titleEl.textContent =
        listType === "web" || listType === "batch" || listType === "search" || listType === "discover"
          ? listType === "batch" || listType === "search" || listType === "discover"
            ? "处理结果目录"
            : "提取的条目"
          : listType === "activity"
            ? "活动页内视频"
            : listType === "playlist"
              ? "播单视频"
              : "全站热门 / 排行榜";
    }
    if (spaceName) {
      spaceName.textContent =
        listType === "web"
          ? "任意网页"
          : listType === "discover"
            ? "Hub 发现"
            : listType === "batch"
              ? "批量链接"
              : listType === "search"
                ? "主题采集"
              : listType === "activity"
            ? "B 站活动 / 专题页"
            : listType === "playlist"
              ? "B 站播单"
              : "B 站热门 / 排行榜";
    }
    if (spaceMeta) {
      spaceMeta.textContent =
        listType === "web" || listType === "batch" || listType === "search"
          ? `共 ${(items || []).length} 条 · 详情见下方报告`
          : `共 ${(items || []).length} 条视频`;
    }
    if (spaceSign) spaceSign.hidden = true;
    if (spaceLink) {
      if (listType === "batch" || listType === "search" || listType === "discover") {
        spaceLink.href = "#";
        spaceLink.textContent =
          listType === "search" ? "搜索任务" : listType === "discover" ? "发现任务" : "批量任务";
        spaceLink.onclick = (ev) => ev.preventDefault();
      } else if (listType === "web" && opts && opts.pageUrl) {
        spaceLink.href = opts.pageUrl;
        spaceLink.textContent = "打开原网页";
      } else {
        spaceLink.href = "https://www.bilibili.com/";
        spaceLink.textContent = "打开 B 站首页";
      }
    }
    if (spaceListHint) {
      spaceListHint.hidden = false;
      spaceListHint.textContent =
        listType === "batch" || listType === "search" || listType === "discover"
          ? "上方「图片与视频」汇总各页媒体；每条对应报告编号，完整正文见下方。"
          : listType === "web"
            ? "正文中的图片、视频在上方画廊预览；列表条目可点「打开」访问原地址。"
            : "列表中每条可点「解析内容」单独拉字幕/评论/摘要；选项沿用上方表单（评论、Ollama 等）。";
    }
    if (spaceAvatar) spaceAvatar.hidden = true;
    const list = items || [];
    if (spaceVideos) {
      if (!list.length) {
        spaceVideos.innerHTML = '<p class="comments-empty">暂无热门数据，请稍后重试</p>';
      } else {
        spaceVideos.innerHTML = list
          .map((v) => {
            const src = sourceLabel(v.source);
            const stat =
              listType === "web" || listType === "batch" || listType === "search" || listType === "discover"
                ? `${escapeHtml(v.source || "")} · ${escapeHtml((v.description || v.owner_name || "").slice(0, 80))}`
                : `播放 ${v.play || 0} · 赞 ${v.like || 0} · ${escapeHtml(v.owner_name || "")} · ${escapeHtml(v.created_label || "")}`;
            const ref = listType === "web" && opts && opts.pageUrl ? opts.pageUrl : "";
            return renderVideoListCard(
              v,
              `[${escapeHtml(src)}] ${escapeHtml(v.title || "")}`,
              stat,
              ref
            );
          })
          .join("");
      }
    }
    spaceWrap.hidden = false;
  }

  function showSpaceData(data) {
    if (!data || !spaceWrap) {
      hideSpace();
      return;
    }
    listContext = { type: "space", data };
    hidePlayer();
    hideComments();
    const titleEl = document.getElementById("space-videos-title");
    if (titleEl) titleEl.textContent = "近期投稿";
    const p = data.profile || {};
    if (spaceName) spaceName.textContent = p.name || "?";
    if (spaceMeta) {
      spaceMeta.textContent = [
        "UID " + (p.mid || ""),
        "Lv" + (p.level || 0),
        "粉丝 " + (p.fans || 0),
        "关注 " + (p.following || 0),
        "获赞 " + (p.likes || 0),
        "投稿 " + (p.archive_count || 0),
      ].join(" · ");
    }
    if (spaceSign) {
      spaceSign.textContent = p.sign || "";
      spaceSign.hidden = !p.sign;
    }
    if (spaceLink) {
      spaceLink.href = p.space_url || data.space_url || "#";
    }
    if (spaceAvatar && p.avatar) {
      spaceAvatar.src = avatarSrc(p.avatar);
      spaceAvatar.hidden = false;
      spaceAvatar.onerror = function () {
        spaceAvatar.hidden = true;
      };
    } else if (spaceAvatar) {
      spaceAvatar.hidden = true;
    }
    const videos = data.videos || [];
    if (spaceVideos) {
      if (!videos.length) {
        const hint = data.video_error
          ? "投稿列表未拉取: " + data.video_error + "（可尝试完善 cookie.txt）"
          : "暂无投稿或列表为空";
        spaceVideos.innerHTML = '<p class="comments-empty">' + escapeHtml(hint) + "</p>";
      } else {
        spaceVideos.innerHTML = videos
          .map((v) =>
            renderVideoListCard(
              v,
              escapeHtml(v.title || ""),
              `播放 ${v.play || 0} · ${escapeHtml(v.created_label || "")} · ${escapeHtml(v.length || "")}`
            )
          )
          .join("");
      }
    }
    spaceWrap.hidden = false;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function imageProxyPath(url, referer) {
    const u = String(url || "").trim();
    if (!u) return "";
    if (/hdslb\.com|bilibili\.com|biliimg\.com/i.test(u)) {
      return "/api/proxy-image?url=" + encodeURIComponent(u);
    }
    let path = "/api/proxy-image-web?url=" + encodeURIComponent(u);
    if (referer) path += "&referer=" + encodeURIComponent(referer);
    return path;
  }

  function avatarSrc(url) {
    return imageProxyPath(url);
  }

  function avatarInitial(name) {
    const s = String(name || "?").trim();
    return s ? s.charAt(0).toUpperCase() : "?";
  }

  function videoCoverHtml(coverUrl, referer) {
    const u = String(coverUrl || "").trim();
    if (!u) return "";
    const src = imageProxyPath(u, referer);
    return `<img class="space-video-cover" src="${escapeHtml(src)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none'" />`;
  }

  function videoUrlFromItem(v) {
    const bvid = String((v && v.bvid) || "").trim();
    if (bvid) return "https://www.bilibili.com/video/" + bvid;
    return String((v && v.url) || "").trim();
  }

  function bvidFromUrl(url) {
    const m = String(url || "").match(/BV[0-9A-Za-z]{10}/i);
    return m ? m[0] : "";
  }

  function isHubListUrl(url) {
    const s = String(url || "").trim();
    if (!s) return false;
    return (
      /^https?:\/\/(www\.)?bilibili\.com\/?(?:\?.*)?$/i.test(s) ||
      /\/v\/popular(?:\/|$)/i.test(s) ||
      /bilibili\.com\/popular(?:\/|$)/i.test(s) ||
      /\/blackboard\//i.test(s)
    );
  }

  function bvidFromListBtn(btn) {
    if (!btn) return "";
    const fromBtn = btn.getAttribute("data-bvid");
    if (fromBtn && String(fromBtn).trim()) return String(fromBtn).trim();
    const item = btn.closest(".space-video-item");
    if (item) {
      const fromItem = item.getAttribute("data-bvid");
      if (fromItem && String(fromItem).trim()) return String(fromItem).trim();
    }
    return bvidFromUrl(btn.getAttribute("data-url") || "");
  }

  function videoUrlFromListBtn(btn) {
    const bvid = bvidFromListBtn(btn);
    if (bvid) return "https://www.bilibili.com/video/" + bvid;
    const raw = btn && btn.getAttribute("data-url");
    return raw ? raw.trim() : "";
  }

  function renderVideoListCard(v, titleHtml, statHtml, referer) {
    const bvid = String(v.bvid || "").trim();
    const videoUrl = videoUrlFromItem(v);
    const cover = videoCoverHtml(v.cover, referer);
    const urlAttr = escapeHtml(videoUrl || "#");
    let actions = "";
    if (videoUrl && bvid) {
      actions = `<div class="space-video-actions">
    <button type="button" class="btn ghost btn-sm" data-action="analyze-video" data-bvid="${escapeHtml(bvid)}">解析内容</button>
    <button type="button" class="btn ghost btn-sm" data-action="load-player" data-bvid="${escapeHtml(bvid)}">播放器</button>
    <a class="btn ghost btn-sm" href="${urlAttr}" target="_blank" rel="noopener noreferrer">打开</a>
  </div>`;
    } else if (videoUrl) {
      actions = `<div class="space-video-actions">
    <a class="btn ghost btn-sm" href="${urlAttr}" target="_blank" rel="noopener noreferrer">打开链接</a>
  </div>`;
    }
    return `
<div class="space-video-item" data-bvid="${escapeHtml(bvid)}" data-url="${escapeHtml(videoUrl || "")}">
  ${cover}
  <div class="space-video-body">
    <span class="space-video-title">${titleHtml}</span>
    <span class="space-video-stat">${statHtml}</span>
    ${actions}
  </div>
</div>`;
  }

  function bilibiliFormDataForVideo(videoUrl, bvid) {
    const fd = new FormData(formBili);
    const id = String(bvid || "").trim() || bvidFromUrl(videoUrl);
    const url = id ? "https://www.bilibili.com/video/" + id : String(videoUrl || "").trim();
    fd.set("url", url);
    if (id) fd.set("bvid", id);
    fd.delete("basic_only");
    fd.delete("page");
    fd.delete("at");
    if (!fd.get("comments")) fd.append("comments", "0");
    if (!fd.get("summarize")) fd.append("summarize", "0");
    return fd;
  }

  function markActiveListItem(item) {
    if (!item) return;
    document.querySelectorAll(".space-video-item.is-active").forEach((el) => {
      if (el !== item) el.classList.remove("is-active");
    });
    item.classList.add("is-active");
  }

  async function analyzeVideoFromList(videoUrl, btn) {
    const bvid = bvidFromListBtn(btn);
    const url = String(videoUrl || "").trim() || (bvid ? "https://www.bilibili.com/video/" + bvid : "");
    if (!url || !bvid) {
      setStatus("该条目没有有效 BV 号，请点「打开」在 B 站确认链接", "error");
      return;
    }
    const item = btn ? btn.closest(".space-video-item") : null;
    const title =
      item && item.querySelector(".space-video-title")
        ? item.querySelector(".space-video-title").textContent.trim()
        : url;
    if (item) item.classList.add("is-analyzing");
    if (btn) btn.disabled = true;
    setStatus("正在解析 " + bvid + ": " + title.slice(0, 40) + (title.length > 40 ? "…" : ""), "loading");
    output.textContent = "请求中…";

    try {
      const res = await fetch("/api/analyze/bilibili", {
        method: "POST",
        body: bilibiliFormDataForVideo(url, bvid),
      });
      const data = await res.json();
      if (!data.ok) {
        setStatus(data.error || res.statusText, "error");
        output.textContent = "解析失败。\n\n" + (data.error || res.statusText);
        return;
      }
      showReport(data.report, null, data.note || null, data.player || null, data.comments_data || null, null, null, {
        preserveList: true,
        aiAnalysis: data.ai_analysis || null,
      });
      markActiveListItem(item);
      setStatus("已完成: " + title.slice(0, 40), "loading");
      setTimeout(() => setStatus(""), 3000);
      output.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      setStatus(String(err.message || err), "error");
      output.textContent = "解析失败。\n\n" + String(err.message || err);
    } finally {
      if (item) item.classList.remove("is-analyzing");
      if (btn) btn.disabled = false;
    }
  }

  async function loadPlayerFromList(videoUrl, btn) {
    const url = String(videoUrl || "").trim();
    if (!url) {
      setStatus("该条目没有有效视频链接", "error");
      return;
    }
    if (btn) btn.disabled = true;
    setStatus("正在加载播放器…", "loading");
    try {
      const fd = bilibiliFormDataForVideo(url, bvidFromListBtn(btn));
      const res = await fetch("/api/player/bilibili", { method: "POST", body: fd });
      const data = await res.json();
      if (!data.ok) {
        setStatus(data.error || res.statusText, "error");
        return;
      }
      showPlayer(data.player);
      setStatus("播放器已加载", "loading");
      setTimeout(() => setStatus(""), 2500);
    } catch (err) {
      setStatus(String(err.message || err), "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function userTags(user) {
    const tags = ["Lv" + (user.level || 0)];
    if (user.vip) tags.push("大会员");
    if (user.official_label) tags.push(user.official_label);
    if (user.sex && user.sex !== "保密") tags.push(user.sex);
    return tags.join(" · ");
  }

  function matchesLiveFilter(c, kw, userKw, minLikes) {
    if (minLikes > 0 && (c.like || 0) < minLikes) return false;
    if (kw) {
      const blob = (c.message || "").toLowerCase();
      if (!blob.includes(kw.toLowerCase())) return false;
    }
    if (userKw) {
      const u = c.user || {};
      const blob = [u.uname, u.sign, u.mid].join(" ").toLowerCase();
      if (!blob.includes(userKw.toLowerCase())) return false;
    }
    return true;
  }

  function renderCommentsList(list, meta) {
    if (!commentsWrap || !commentsList) return;
    if (!list || !list.length) {
      commentsWrap.hidden = false;
      commentsList.innerHTML = '<p class="comments-empty">无评论或未通过筛选</p>';
      if (commentsStats && meta) {
        commentsStats.textContent = `共 ${meta.total_flat || 0} 条，显示 0 条`;
      }
      return;
    }
    const html = list
      .map((c) => {
        const u = c.user || {};
        const sub = c.is_sub ? " comment-sub" : "";
        const sign = u.sign ? `<p class="comment-sign">${escapeHtml(u.sign)}</p>` : "";
        const av = avatarSrc(u.avatar);
        const avBlock = av
          ? `<img class="comment-avatar" src="${escapeHtml(av)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.hidden=true;this.nextElementSibling.hidden=false" />
    <span class="comment-avatar-fallback" hidden>${escapeHtml(avatarInitial(u.uname))}</span>`
          : `<span class="comment-avatar-fallback">${escapeHtml(avatarInitial(u.uname))}</span>`;
        return `
<article class="comment-card${sub}">
  <header class="comment-card-head">
    ${avBlock}
    <div class="comment-user-meta">
      <a class="comment-uname" href="${escapeHtml(u.space_url || "#")}" target="_blank" rel="noopener noreferrer">${escapeHtml(u.uname || "?")}</a>
      <span class="comment-uid">UID ${escapeHtml(u.mid || "")}</span>
      <span class="comment-tags">${escapeHtml(userTags(u))}</span>
    </div>
    <span class="comment-like">👍 ${c.like || 0}</span>
  </header>
  ${sign}
  <p class="comment-msg">${escapeHtml(c.message || "")}</p>
  <footer class="comment-foot">${escapeHtml(c.time || "")}${c.is_sub ? " · 楼中楼" : ""}</footer>
</article>`;
      })
      .join("");
    commentsList.innerHTML = html;
    commentsWrap.hidden = false;
    if (commentsStats && meta) {
      commentsStats.textContent = `共 ${meta.total_flat || 0} 条（含楼中楼），当前显示 ${list.length} 条`;
    }
  }

  function applyLiveFilter() {
    const kw = (liveFilterKeyword && liveFilterKeyword.value.trim()) || "";
    const userKw = (liveFilterUser && liveFilterUser.value.trim()) || "";
    const minLikes = liveFilterMinLikes ? parseInt(liveFilterMinLikes.value, 10) || 0 : 0;
    const filtered = allCommentsFlat.filter((c) => matchesLiveFilter(c, kw, userKw, minLikes));
    renderCommentsList(filtered, {
      total_flat: allCommentsFlat.length,
    });
  }

  function showCommentsData(payload) {
    if (!payload) {
      hideComments();
      return;
    }
    allCommentsFlat = payload.flat || [];
    const initial =
      payload.filters_active && Array.isArray(payload.filtered)
        ? payload.filtered
        : allCommentsFlat;
    renderCommentsList(initial, payload);
  }

  function hideAiAnalysis() {
    if (!aiAnalysisWrap) return;
    aiAnalysisWrap.hidden = true;
    if (aiVideoSummary) aiVideoSummary.textContent = "";
    if (aiCommentsSummary) aiCommentsSummary.textContent = "";
  }

  function showAiAnalysis(ai) {
    if (!aiAnalysisWrap || !aiVideoSummary || !aiCommentsSummary) return;
    const video = (ai && ai.video) ? String(ai.video).trim() : "";
    const comments = (ai && ai.comments) ? String(ai.comments).trim() : "";
    if (!video && !comments) {
      hideAiAnalysis();
      return;
    }
    aiVideoSummary.textContent = video || "（未生成视频内容分析）";
    aiCommentsSummary.textContent = comments || "（未生成评论区分析）";
    aiAnalysisWrap.hidden = false;
  }

  function showFrame(b64, note) {
    if (b64) {
      frameImg.src = "data:image/jpeg;base64," + b64;
      frameWrap.hidden = false;
    } else {
      frameImg.removeAttribute("src");
      frameWrap.hidden = true;
    }
    if (note) {
      setStatus(note, "loading");
    }
  }

  function showReport(text, frameB64, note, player, commentsData, spaceData, homepageItems, opts) {
    const preserveList = opts && opts.preserveList;
    const ai = opts && opts.aiAnalysis;
    const mediaItems = (opts && opts.mediaItems) || [];
    const mediaReferer = (opts && opts.pageUrl) || "";
    lastReport = text;
    output.textContent = text;
    showFrame(frameB64 || null, note || null);
    if (ai) showAiAnalysis(ai);
    else hideAiAnalysis();
    if (mediaItems.length) {
      showMediaGallery(mediaItems, mediaReferer);
    } else {
      hideMediaGallery();
    }
    if (preserveList && listContext) {
      if (player) showPlayer(player);
      else hidePlayer();
      showCommentsData(commentsData);
    } else if (
      opts &&
      (opts.listType === "web" ||
        opts.listType === "batch" ||
        opts.listType === "search" ||
        opts.listType === "discover")
    ) {
      hideWebArticle();
      if (opts.listType === "web" && opts.articleText) showWebArticle(opts.articleText);
      if (homepageItems && homepageItems.length) {
        showHomepageData(homepageItems, {
          listType: opts.listType,
          pageUrl: opts.pageUrl || "",
        });
      } else {
        hideSpace();
      }
    } else if (homepageItems && homepageItems.length) {
      hideWebArticle();
      showHomepageData(homepageItems, {
        listType: (opts && opts.listType) || "homepage",
        pageUrl: opts && opts.pageUrl,
      });
    } else if (spaceData) {
      hideWebArticle();
      showSpaceData(spaceData);
    } else {
      hideWebArticle();
      hideSpace();
      if (player) showPlayer(player);
      showCommentsData(commentsData);
    }
    setButtons(true);
    if (!note && !(opts && opts.preserveList)) setStatus("");
  }

  if (mediaLightboxClose) {
    mediaLightboxClose.addEventListener("click", hideMediaLightbox);
  }
  if (mediaLightbox) {
    mediaLightbox.addEventListener("click", (e) => {
      if (e.target === mediaLightbox) hideMediaLightbox();
    });
  }
  if (mediaImagesGrid) {
    mediaImagesGrid.addEventListener("click", (e) => {
      const card = e.target.closest(".media-image-card");
      if (!card || card.classList.contains("is-broken")) return;
      const raw = card.getAttribute("data-raw-url");
      const ref = card.getAttribute("data-referer") || "";
      const cap = card.getAttribute("data-media-cap") || "";
      if (raw) openMediaLightbox(raw, cap, ref);
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideMediaLightbox();
  });

  function showError(err) {
    output.textContent = "分析失败。\n\n" + err;
    showFrame(null, null);
    hideAiAnalysis();
    hideComments();
    hideSpace();
    hideWebArticle();
    hideMediaGallery();
    setButtons(false);
    setStatus(err, "error");
  }

  async function loadBilibiliPlayer() {
    const fd = new FormData(formBili);
    const url = (fd.get("url") || "").toString().trim();
    if (!url) {
      setStatus("请先填写 B 站链接", "error");
      return;
    }
    if (isHubListUrl(url) && !bvidFromUrl(url)) {
      setStatus("排行榜/主页链接不能加载播放器，请点列表中的「播放器」或粘贴视频 BV 链接", "error");
      return;
    }
    if (btnLoadPlayer) btnLoadPlayer.disabled = true;
    setStatus("正在加载播放器…", "loading");
    try {
      const res = await fetch("/api/player/bilibili", { method: "POST", body: fd });
      const data = await res.json();
      if (!data.ok) {
        setStatus(data.error || res.statusText, "error");
        return;
      }
      showPlayer(data.player);
      setStatus("播放器已加载（官方嵌入，不下载视频）", "loading");
      setTimeout(() => setStatus(""), 2500);
    } catch (err) {
      setStatus(String(err.message || err), "error");
    } finally {
      if (btnLoadPlayer) btnLoadPlayer.disabled = false;
    }
  }

  if (btnLoadPlayer) {
    btnLoadPlayer.addEventListener("click", () => loadBilibiliPlayer());
  }

  if (spaceVideos) {
    spaceVideos.addEventListener("click", (e) => {
      const analyzeBtn = e.target.closest('[data-action="analyze-video"]');
      if (analyzeBtn) {
        e.preventDefault();
        analyzeVideoFromList(videoUrlFromListBtn(analyzeBtn), analyzeBtn);
        return;
      }
      const playerBtn = e.target.closest('[data-action="load-player"]');
      if (playerBtn) {
        e.preventDefault();
        loadPlayerFromList(videoUrlFromListBtn(playerBtn), playerBtn);
      }
    });
  }

  if (btnApplyLiveFilter) {
    btnApplyLiveFilter.addEventListener("click", () => applyLiveFilter());
  }
  if (btnResetLiveFilter) {
    btnResetLiveFilter.addEventListener("click", () => {
      if (liveFilterKeyword) liveFilterKeyword.value = "";
      if (liveFilterUser) liveFilterUser.value = "";
      if (liveFilterMinLikes) liveFilterMinLikes.value = "";
      renderCommentsList(allCommentsFlat, { total_flat: allCommentsFlat.length });
    });
  }

  formBili.addEventListener("submit", async (e) => {
    e.preventDefault();
    setLoading(true);
    setButtons(false);
    hideComments();
    hideSpace();
    hideAiAnalysis();
    hideMediaGallery();
    output.textContent = "请求中…";

    const fd = new FormData(formBili);
    if (!fd.get("comments")) fd.append("comments", "0");
    if (!fd.get("summarize")) fd.append("summarize", "0");

    try {
      const res = await fetch("/api/analyze/bilibili", { method: "POST", body: fd });
      const data = await res.json();
      if (!data.ok) {
        showError(data.error || res.statusText);
        return;
      }
      showReport(
        data.report,
        null,
        data.note || null,
        data.player || null,
        data.comments_data || null,
        data.space_data || null,
        data.homepage_items || null,
        { aiAnalysis: data.ai_analysis || null, listType: data.kind || "homepage" }
      );
    } catch (err) {
      showError(String(err.message || err));
    } finally {
      setLoading(false);
    }
  });

  function fillBatchLinksText(urls) {
    if (!formBatch || !urls || !urls.length) return;
    const ta = formBatch.querySelector('textarea[name="links_text"]');
    if (ta) {
      ta.value = urls.join("\n");
      setStatus(`已将 ${urls.length} 条链接填入「批量/发现」粘贴框`, "loading");
      setTimeout(() => setStatus(""), 3500);
    }
  }

  function buildSearchFormData(doFetch) {
    const fd = new FormData(formSearch);
    if (!fd.get("all_platforms")) {
      const platforms = fd.getAll("platforms");
      fd.delete("platforms");
      platforms.forEach((p) => fd.append("platforms", p));
    }
    if (doFetch) {
      fd.set("fetch", "1");
      fd.set("topic_mode", "1");
    } else {
      fd.delete("fetch");
      fd.delete("topic_mode");
    }
    return fd;
  }

  async function submitSearch(doFetch) {
    if (!formSearch) return;
    hidePlayer();
    hideComments();
    hideWebArticle();
    hideMediaGallery();
    hideReviewQueue();
    setLoading(true);
    setButtons(false);
    output.textContent = doFetch
      ? "正在全网搜索并进入每个相关页面采集（较久，请稍候）…"
      : "正在搜索相关链接…";

    const fd = buildSearchFormData(doFetch);

    try {
      const res = await fetch("/api/analyze/search", { method: "POST", body: fd });
      const data = await res.json();
      if (!data.ok) {
        showError(data.error || res.statusText);
        return;
      }
      let note = "";
      applyReportMeta(data);
      ingestReviewPayload(data);
      if (data.fetched || data.topic_mode) {
        note = `主题采集完成：${data.ok_count}/${data.url_count} 条页面有内容`;
        if (data.fail_count) note += `，${data.fail_count} 条跳过或失败`;
        if (data.media_count) note += ` · ${data.media_count} 个图片/视频可预览`;
      } else {
        note = `「${data.query || fd.get("query")}」相关链接 ${data.url_count} 条`;
      }
      note = noteWithEngine(note, data);
      showReport(data.report, null, note, null, null, null, data.homepage_items || null, {
        listType: "search",
        mediaItems: mediaItemsFromPayload(data),
      });
      if (!doFetch && data.homepage_items && data.homepage_items.length) {
        fillBatchLinksText(data.homepage_items.map((x) => x.url).filter(Boolean));
      }
    } catch (err) {
      showError(String(err.message || err));
    } finally {
      setLoading(false);
    }
  }

  async function submitDiscover(doFetch) {
    if (!formDiscover) return;
    hidePlayer();
    hideComments();
    hideWebArticle();
    hideMediaGallery();
    setLoading(true);
    setButtons(false);
    output.textContent = doFetch
      ? "正在从 hub 发现链接并抓取正文…"
      : "正在从 hub 页发现内容链接…";

    const fd = new FormData(formDiscover);
    if (doFetch) fd.set("fetch", "1");

    try {
      const res = await fetch("/api/analyze/discover", { method: "POST", body: fd });
      const data = await res.json();
      if (!data.ok) {
        showError(data.error || res.statusText);
        return;
      }
      applyReportMeta(data);
      let note = data.fetched
        ? `发现 ${data.url_count} 条 · 抓取 ${data.ok_count} 成功` +
          (data.fail_count ? `，${data.fail_count} 失败` : "") +
          (data.media_count ? ` · ${data.media_count} 个图片/视频可预览` : "")
        : `从种子「${data.source || ""}」发现 ${data.url_count} 条链接`;
      note = noteWithEngine(note, data);
      showReport(data.report, null, note, null, null, null, data.homepage_items || null, {
        listType: "discover",
        mediaItems: mediaItemsFromPayload(data),
      });
      if (!doFetch && data.links && data.links.length) {
        fillBatchLinksText(data.links);
      }
    } catch (err) {
      showError(String(err.message || err));
    } finally {
      setLoading(false);
    }
  }

  if (formSearch) {
    formSearch.addEventListener("submit", (e) => {
      e.preventDefault();
      submitSearch(true);
    });
  }
  if (btnSearchPreview) {
    btnSearchPreview.addEventListener("click", (e) => {
      e.preventDefault();
      submitSearch(false);
    });
  }

  if (formDiscover) {
    formDiscover.addEventListener("submit", (e) => {
      e.preventDefault();
      submitDiscover(false);
    });
  }
  if (btnDiscoverFetch) {
    btnDiscoverFetch.addEventListener("click", (e) => {
      e.preventDefault();
      submitDiscover(true);
    });
  }

  if (formBatch) {
    formBatch.addEventListener("submit", async (e) => {
      e.preventDefault();
      hidePlayer();
      hideComments();
      hideWebArticle();
      hideMediaGallery();
      setLoading(true);
      setButtons(false);
      const fileInput = formBatch.querySelector('input[name="links_file"]');
      const textArea = formBatch.querySelector('textarea[name="links_text"]');
      const hasFile = fileInput && fileInput.files && fileInput.files.length > 0;
      const hasText = textArea && String(textArea.value || "").trim();
      if (!hasFile && !hasText) {
        setLoading(false);
        setStatus("请上传链接文件或粘贴链接列表", "error");
        return;
      }
      output.textContent = "正在批量抓取（链接较多时请耐心等待）…";

      const fd = new FormData(formBatch);
      try {
        const res = await fetch("/api/analyze/batch", { method: "POST", body: fd });
        const data = await res.json();
        if (!data.ok) {
          showError(data.error || res.statusText);
          return;
        }
        const note =
          data.url_count != null
            ? `完成：${data.ok_count}/${data.url_count} 成功` +
              (data.fail_count ? `，${data.fail_count} 失败` : "") +
              (data.media_count ? ` · ${data.media_count} 个图片/视频可预览` : "")
            : "";
        applyReportMeta(data);
        showReport(
          data.report,
          null,
          noteWithEngine(note, data),
          null,
          null,
          null,
          data.homepage_items || null,
          { listType: "batch", mediaItems: mediaItemsFromPayload(data) }
        );
      } catch (err) {
        showError(String(err.message || err));
      } finally {
        setLoading(false);
      }
    });
  }

  if (formWeb) {
    formWeb.addEventListener("submit", async (e) => {
      e.preventDefault();
      hidePlayer();
      hideComments();
      setLoading(true);
      setButtons(false);
      output.textContent = "正在抓取并解析网页…";

      const fd = new FormData(formWeb);
      try {
        const res = await fetch("/api/analyze/web", { method: "POST", body: fd });
        const data = await res.json();
        if (!data.ok) {
          showError(data.error || res.statusText);
          return;
        }
        applyReportMeta(data);
        const webNote = noteWithEngine(
          data.fetch_engine ? `引擎: ${data.fetch_engine}` : "",
          data
        );
        showReport(
          data.report,
          null,
          webNote || null,
          null,
          null,
          null,
          data.homepage_items || null,
          {
            listType: "web",
            pageUrl: data.final_url || fd.get("url"),
            articleText: data.article_text || "",
            mediaItems: mediaItemsFromPayload(data),
          }
        );
      } catch (err) {
        showError(String(err.message || err));
      } finally {
        setLoading(false);
      }
    });
  }

  formLocal.addEventListener("submit", async (e) => {
    e.preventDefault();
    hidePlayer();
    hideComments();
    setLoading(true);
    setButtons(false);
    output.textContent = "上传并分析中（Whisper/视觉模型较慢）…";

    const fd = new FormData(formLocal);
    try {
      const res = await fetch("/api/analyze/local", { method: "POST", body: fd });
      const data = await res.json();
      if (!data.ok) {
        showError(data.error || res.statusText);
        return;
      }
      showReport(data.report, data.frame_jpeg_b64 || null, null, null, null, null, null);
    } catch (err) {
      showError(String(err.message || err));
    } finally {
      setLoading(false);
    }
  });

  btnCopy.addEventListener("click", async () => {
    if (!lastReport) return;
    try {
      await navigator.clipboard.writeText(lastReport);
      setStatus("已复制到剪贴板", "loading");
      setTimeout(() => setStatus(""), 2000);
    } catch {
      setStatus("复制失败，请手动选择文本", "error");
    }
  });

  btnDownload.addEventListener("click", () => {
    if (!lastReport) return;
    const isMd = lastReportFormat === "md";
    const mime = isMd ? "text/markdown;charset=utf-8" : "text/plain;charset=utf-8";
    const blob = new Blob([lastReport], { type: mime });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = isMd ? "pachong-report.md" : "pachong-report.txt";
    a.click();
    URL.revokeObjectURL(a.href);
  });
})();
