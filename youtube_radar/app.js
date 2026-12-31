(() => {
  "use strict";

  const SAVED_STORAGE_KEY = "youtube_radar_saved_v1";
  const HIDDEN_STORAGE_KEY = "youtube_radar_hidden_v1";
  const HIDDEN_RETENTION_MS = 28 * 24 * 60 * 60 * 1000;
  const AUTO_SYNC_COOLDOWN_MS = 3 * 60 * 1000;
  const THEME_STORAGE_KEY = "youtube_radar_theme";
  let lastSyncAt = 0;
  let syncInFlight = false;
  const REG_PAGE_SIZE = 6;
  const SHORTS_PAGE_SIZE = 4;

  const state = {
    feed: null,
    activeView: "feed",
    featuredDateTab: "all",
    featuredFilter: "all",
    collectionFilter: "all",
    collectionRegPage: 0,
    collectionShortsPage: 0,
    radarFilter: "all",
    postsFilter: "all",
    searchQuery: "",
    selectedIds: new Set(),
    savedItems: [],
    savedIdSet: new Set(),
    savedRefreshDays: 25,
    hiddenItems: [],
    hiddenIdSet: new Set(),
    videoIndex: new Map(),
    exportFormat: "urls",
    apiStatus: {
      youtube_api_configured: false,
      gemini_api_configured: false,
    },
    isLocalServer: false,
    pollingTimer: null,
    visibleFeaturedIds: [],
    visibleSavedIds: [],
  };

  const els = {
    fileBanner: document.getElementById("file-protocol-banner"),
    lastUpdated: document.getElementById("last-updated-label"),
    searchInput: document.getElementById("search-input"),
    savedTabBtn: document.getElementById("saved-tab-btn"),
    savedNavCount: document.getElementById("saved-nav-count"),
    hiddenModalBtn: document.getElementById("hidden-modal-btn"),
    hiddenNavCount: document.getElementById("hidden-nav-count"),
    themeToggleBtn: document.getElementById("theme-toggle-btn"),
    apiStatusBtn: document.getElementById("api-status-btn"),
    apiStatusDot: document.getElementById("api-status-dot"),
    apiStatusText: document.getElementById("api-status-text"),
    refreshBtn: document.getElementById("refresh-btn"),
    refreshBtnText: document.getElementById("refresh-btn-text"),

    feedView: document.getElementById("feed-view"),
    savedView: document.getElementById("saved-view"),

    featuredCount: document.getElementById("featured-count"),
    featuredAllCount: document.getElementById("featured-all-count"),
    featuredTodayLabel: document.getElementById("featured-today-label"),
    featuredTodayCount: document.getElementById("featured-today-count"),
    featuredSelectVisibleBtn: document.getElementById("featured-select-visible-btn"),
    featuredFilters: document.getElementById("featured-filters"),
    featuredTrack: document.getElementById("featured-track"),

    collectionCount: document.getElementById("collection-count"),
    collectionFilters: document.getElementById("collection-filters"),
    collectionSplit: document.getElementById("collection-split"),
    collectionRegCount: document.getElementById("collection-reg-count"),
    collectionRegNav: document.getElementById("collection-reg-nav"),
    collectionRegPrev: document.getElementById("collection-reg-prev"),
    collectionRegPage: document.getElementById("collection-reg-page"),
    collectionRegNext: document.getElementById("collection-reg-next"),
    collectionTrack: document.getElementById("collection-track"),

    shortsBlock: document.getElementById("shorts-block"),
    shortsCount: document.getElementById("shorts-count"),
    collectionShortsNav: document.getElementById("collection-shorts-nav"),
    collectionShortsPrev: document.getElementById("collection-shorts-prev"),
    collectionShortsPage: document.getElementById("collection-shorts-page"),
    collectionShortsNext: document.getElementById("collection-shorts-next"),
    shortsTrack: document.getElementById("shorts-track"),

    radarCount: document.getElementById("radar-count"),
    radarFunnelBar: document.getElementById("radar-funnel-bar"),
    radarFilters: document.getElementById("radar-filters"),
    radarContent: document.getElementById("radar-content"),
    radarShortsBlock: document.getElementById("radar-shorts-block"),
    radarShortsCount: document.getElementById("radar-shorts-count"),
    radarShortsTrack: document.getElementById("radar-shorts-track"),
    radarTrack: document.getElementById("radar-track"),

    postsSection: document.getElementById("section-posts"),
    postsCount: document.getElementById("posts-count"),
    postsFilters: document.getElementById("posts-filters"),
    postsGrid: document.getElementById("posts-grid"),

    savedCount: document.getElementById("saved-count"),
    savedBackBtn: document.getElementById("saved-back-btn"),
    savedSelectVisibleBtn: document.getElementById("saved-select-visible-btn"),
    savedRefreshBtn: document.getElementById("saved-refresh-btn"),
    savedGrid: document.getElementById("saved-grid"),

    selectionBar: document.getElementById("selection-bar"),
    selectionCountLabel: document.getElementById("selection-count-label"),
    selCopyUrlsBtn: document.getElementById("sel-copy-urls-btn"),
    selCopyTitleUrlsBtn: document.getElementById("sel-copy-title-urls-btn"),
    selOpenExportBtn: document.getElementById("sel-open-export-btn"),
    selSaveAllBtn: document.getElementById("sel-save-all-btn"),
    selHideAllBtn: document.getElementById("sel-hide-all-btn"),
    selClearBtn: document.getElementById("sel-clear-btn"),

    hiddenModal: document.getElementById("hidden-modal"),
    hiddenModalClose: document.getElementById("hidden-modal-close"),
    hiddenModalDesc: document.getElementById("hidden-modal-desc"),
    hiddenRestoreAllBtn: document.getElementById("hidden-restore-all-btn"),
    hiddenList: document.getElementById("hidden-list"),

    exportModal: document.getElementById("export-modal"),
    exportModalClose: document.getElementById("export-modal-close"),
    exportCloseSecondaryBtn: document.getElementById("export-close-secondary-btn"),
    exportTextarea: document.getElementById("export-textarea"),
    exportCountNote: document.getElementById("export-count-note"),
    exportCopyBtn: document.getElementById("export-copy-btn"),

    playerModal: document.getElementById("player-modal"),
    playerModalBadge: document.getElementById("player-modal-badge"),
    playerModalTitle: document.getElementById("player-modal-title"),
    playerFrameWrap: document.getElementById("player-frame-wrap"),
    playerModalMeta: document.getElementById("player-modal-meta"),
    playerModalLink: document.getElementById("player-modal-link"),
    playerModalClose: document.getElementById("player-modal-close"),

    setupModal: document.getElementById("setup-modal"),
    setupModalClose: document.getElementById("setup-modal-close"),
    modalYtStatus: document.getElementById("modal-yt-status"),
    modalGeminiStatus: document.getElementById("modal-gemini-status"),

    toast: document.getElementById("toast"),
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg, durationMs = 3000, action = null) {
    els.toast.innerHTML = "";
    const textSpan = document.createElement("span");
    textSpan.textContent = msg;
    els.toast.appendChild(textSpan);
    if (action && action.label && typeof action.onClick === "function") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toast-undo-btn";
      btn.textContent = action.label;
      btn.addEventListener("click", () => {
        clearTimeout(showToast._t);
        els.toast.classList.add("hidden");
        action.onClick();
      });
      els.toast.appendChild(btn);
    }
    els.toast.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => {
      els.toast.classList.add("hidden");
    }, durationMs);
  }

  /* Hidden videos helpers */
  function filterActiveHidden(items) {
    const cutoff = Date.now() - HIDDEN_RETENTION_MS;
    return (Array.isArray(items) ? items : []).filter((it) => {
      if (!it || !it.video_id) return false;
      if (!it.hidden_at) return true;
      const t = Date.parse(it.hidden_at);
      return Number.isNaN(t) || t >= cutoff;
    });
  }

  function readHiddenLocalStorage() {
    try {
      const raw = localStorage.getItem(HIDDEN_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return filterActiveHidden(parsed);
    } catch (_) {
      return [];
    }
  }

  function writeHiddenLocalStorage(items) {
    try {
      localStorage.setItem(HIDDEN_STORAGE_KEY, JSON.stringify(items));
    } catch (_) {
      // Ignore quota errors
    }
  }

  function sortHiddenLast(items) {
    const active = [];
    const dimmed = [];
    for (const v of items || []) {
      if (state.hiddenIdSet.has(v.video_id)) dimmed.push(v);
      else active.push(v);
    }
    return active.concat(dimmed);
  }

  function setHiddenItems(items) {
    state.hiddenItems = Array.isArray(items) ? items : [];
    state.hiddenIdSet = new Set(state.hiddenItems.map((it) => it.video_id).filter(Boolean));
    if (els.hiddenNavCount) {
      els.hiddenNavCount.textContent = String(state.hiddenItems.length);
    }
    writeHiddenLocalStorage(state.hiddenItems);
  }

  async function loadHidden() {
    if (state.isLocalServer) {
      try {
        const resp = await fetch("/api/hidden", { cache: "no-store" });
        if (resp.ok) {
          const data = await resp.json();
          setHiddenItems(data.items || []);
          renderAll();
          return;
        }
      } catch (_) {
        // Fallback below
      }
    }
    setHiddenItems(readHiddenLocalStorage());
    renderAll();
  }

  async function hideVideosBatch(videos, showUndo = true) {
    const cleanList = (videos || []).filter((v) => v && v.video_id);
    if (!cleanList.length) return;
    const hideIds = cleanList.map((v) => v.video_id);
    hideIds.forEach((id) => state.selectedIds.delete(id));
    updateSelectionBar();

    if (state.isLocalServer) {
      try {
        const resp = await fetch("/api/hidden", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ videos: cleanList }),
        });
        if (resp.ok) {
          const data = await resp.json();
          setHiddenItems(data.items || []);
          renderAll();
          if (showUndo) {
            showToast(
              cleanList.length === 1
                ? "음영 처리해 맨 뒤로 보냈습니다."
                : `${cleanList.length}개 영상을 음영 처리해 맨 뒤로 보냈습니다.`,
              5000,
              { label: "되돌리기", onClick: () => restoreHiddenIds(hideIds) }
            );
          }
          return;
        }
      } catch (_) {
        // Fallback below
      }
    }

    const nowIso = new Date().toISOString();
    const byId = new Map(state.hiddenItems.map((it) => [it.video_id, it]));
    cleanList.forEach((v) => {
      const existing = byId.get(v.video_id) || {};
      byId.set(v.video_id, {
        video_id: v.video_id,
        title: v.title || existing.title || v.video_id,
        channel_label: v.channel_label || v.channel_name || existing.channel_label || "",
        url: videoUrlOf(v),
        published_at: v.published_at || existing.published_at || "",
        hidden_at: existing.hidden_at || nowIso,
      });
    });
    const merged = Array.from(byId.values()).sort((a, b) =>
      String(b.hidden_at || "").localeCompare(String(a.hidden_at || ""))
    );
    setHiddenItems(merged);
    renderAll();
    if (showUndo) {
      showToast(
        cleanList.length === 1
          ? "음영 처리해 맨 뒤로 보냈습니다."
          : `${cleanList.length}개 영상을 음영 처리해 맨 뒤로 보냈습니다.`,
        5000,
        { label: "되돌리기", onClick: () => restoreHiddenIds(hideIds) }
      );
    }
  }

  async function restoreHiddenIds(ids, restoreAll = false) {
    if (state.isLocalServer) {
      try {
        const body = restoreAll ? { all: true } : { video_ids: ids };
        const resp = await fetch("/api/hidden/restore", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (resp.ok) {
          const data = await resp.json();
          setHiddenItems(data.items || []);
          renderAll();
          showToast(restoreAll ? "모든 숨김을 해제했습니다." : "숨김을 해제했습니다.");
          return;
        }
      } catch (_) {
        // Fallback below
      }
    }

    if (restoreAll) {
      setHiddenItems([]);
    } else {
      const rm = new Set(ids || []);
      setHiddenItems(state.hiddenItems.filter((it) => !rm.has(it.video_id)));
    }
    renderAll();
    showToast(restoreAll ? "모든 숨김을 해제했습니다." : "숨김을 해제했습니다.");
  }

  function renderHiddenList() {
    const items = state.hiddenItems;
    els.hiddenModalDesc.textContent = items.length
      ? `총 ${items.length}개 영상이 숨겨져 있습니다. (숨김 후 28일 뒤 자동 삭제)`
      : "숨긴 영상이 없습니다. (숨김 후 28일 뒤 자동 삭제)";
    els.hiddenRestoreAllBtn.classList.toggle("hidden", items.length === 0);

    if (!items.length) {
      els.hiddenList.innerHTML = `<div class="empty-state">숨김 처리된 영상이 없습니다.</div>`;
      return;
    }

    els.hiddenList.innerHTML = items
      .map((it) => {
        const href = it.url || `https://www.youtube.com/watch?v=${it.video_id}`;
        const thumb =
          it.thumbnail_url ||
          state.videoIndex.get(it.video_id)?.thumbnail_url ||
          `https://i.ytimg.com/vi/${encodeURIComponent(it.video_id)}/mqdefault.jpg`;
        const cached = state.videoIndex.get(it.video_id);
        const pubIso = it.published_at || cached?.published_at || "";
        const pubLabel = it.published_label || cached?.published_label || "";
        const pubText = formatKoreanDateTime(pubIso, pubLabel);
        const dateNote = pubText
          ? `게시 ${pubText}`
          : `숨김 ${formatKoreanDate(it.hidden_at, "")}`;
        return `
        <div class="hidden-row">
          <a class="hidden-row-thumb" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">
            <img src="${escapeHtml(thumb)}" alt="" loading="lazy" />
          </a>
          <div class="hidden-row-info">
            <a class="hidden-row-title" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.title || it.video_id)}</a>
            <span class="hidden-row-meta">${escapeHtml(it.channel_label || "YouTube")} · ${escapeHtml(dateNote)}</span>
          </div>
          <button type="button" class="hidden-restore-btn" data-restore-id="${escapeHtml(it.video_id)}">복원</button>
        </div>
      `;
      })
      .join("");

    els.hiddenList.querySelectorAll("[data-restore-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        restoreHiddenIds([btn.dataset.restoreId]);
      });
    });
  }

  function openHiddenModal() {
    renderHiddenList();
    els.hiddenModal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeHiddenModal() {
    els.hiddenModal.classList.add("hidden");
    document.body.style.overflow = "";
  }

  function localDateKey(d) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function isPublishedToday(video) {
    const todayKey = localDateKey(new Date());
    if (video.published_at) {
      const d = new Date(video.published_at);
      if (!Number.isNaN(d.getTime())) {
        return localDateKey(d) === todayKey;
      }
    }
    const label = String(video.published_label || "").trim();
    if (!label) return false;
    if (/방금|초\s*전|분\s*전|just\s*now|second|minute/i.test(label)) {
      return true;
    }
    const hMatch = label.match(/(\d+)\s*(?:시간\s*전|hours?\s*ago)/i);
    if (hMatch) {
      const approx = new Date(Date.now() - Number(hMatch[1]) * 3600 * 1000);
      return localDateKey(approx) === todayKey;
    }
    return false;
  }

  function formatKoreanDate(isoStr, fallbackLabel) {
    if (isoStr) {
      const d = new Date(isoStr);
      if (!Number.isNaN(d.getTime())) {
        return `${d.getMonth() + 1}월 ${d.getDate()}일`;
      }
    }
    return fallbackLabel || "";
  }

  function formatKoreanDateTime(isoStr, fallbackLabel) {
    if (isoStr) {
      const d = new Date(isoStr);
      if (!Number.isNaN(d.getTime())) {
        const hh = String(d.getHours()).padStart(2, "0");
        const mi = String(d.getMinutes()).padStart(2, "0");
        return `${d.getMonth() + 1}월 ${d.getDate()}일 ${hh}:${mi}`;
      }
    }
    return fallbackLabel || "";
  }

  function formatUpdatedAt(isoStr) {
    if (!isoStr) return "업데이트 정보 없음";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return isoStr;
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mi = String(d.getMinutes()).padStart(2, "0");
    return `최근 수집 ${yyyy}.${mm}.${dd} ${hh}:${mi} · 로그인 불필요`;
  }

  function formatViews(views) {
    if (views === null || views === undefined || Number.isNaN(Number(views))) return "";
    const n = Number(views);
    if (n >= 100000000) return `조회수 ${(n / 100000000).toFixed(1)}억회`;
    if (n >= 10000) return `조회수 ${(n / 10000).toFixed(n >= 100000 ? 0 : 1)}만회`;
    if (n >= 1000) return `조회수 ${(n / 1000).toFixed(1)}천회`;
    return `조회수 ${n.toLocaleString()}회`;
  }

  function formatDuration(sec) {
    if (!sec || Number.isNaN(Number(sec))) return "";
    const s = Math.max(0, Math.floor(Number(sec)));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
    return `${m}:${String(r).padStart(2, "0")}`;
  }

  function isNewVideo(isoStr) {
    if (!isoStr) return false;
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return false;
    return Date.now() - d.getTime() < 24 * 3600 * 1000;
  }

  function accentClass(accent) {
    const allowed = new Set(["blue", "indigo", "red", "emerald", "amber", "violet", "slate", "teal", "orange"]);
    return `accent-${allowed.has(accent) ? accent : "blue"}`;
  }

  function avatarMarkup(avatarUrl, name, className, fallbackClass) {
    const initial = escapeHtml((name || "Y").trim().slice(0, 1));
    if (avatarUrl) {
      return `<img class="${className}" src="${escapeHtml(avatarUrl)}" alt="" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='inline-flex';" /><span class="${fallbackClass}" style="display:none">${initial}</span>`;
    }
    return `<span class="${fallbackClass}">${initial}</span>`;
  }

  function registerVideos(list) {
    if (!Array.isArray(list)) return;
    list.forEach((v) => {
      if (v && v.video_id) {
        state.videoIndex.set(v.video_id, v);
      }
    });
  }

  function videoUrlOf(video) {
    return video.url || `https://www.youtube.com/watch?v=${video.video_id}`;
  }

  function matchesSearch(item) {
    const q = state.searchQuery.trim().toLowerCase();
    if (!q) return true;
    const hay = [
      item.title,
      item.channel_name,
      item.channel_label,
      item.badge,
      item.headline_quote,
      item.context_note,
      ...(item.key_points || []),
      ...(item.tickers || []),
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  }

  function renderFilterPills(container, items, activeId, onChange) {
    container.innerHTML = items
      .map(
        (it) =>
          `<button type="button" role="tab" aria-selected="${it.id === activeId}" class="filter-pill ${
            it.id === activeId ? "active" : ""
          }" data-filter-id="${escapeHtml(it.id)}">${escapeHtml(it.label)}</button>`
      )
      .join("");

    container.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        onChange(btn.dataset.filterId);
      });
    });
  }

  /* Local storage helpers for saved fallback */
  function readSavedLocalStorage() {
    try {
      const raw = localStorage.getItem(SAVED_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function writeSavedLocalStorage(items) {
    try {
      localStorage.setItem(SAVED_STORAGE_KEY, JSON.stringify(items));
    } catch (_) {
      // Ignore quota errors
    }
  }

  function setSavedItems(items) {
    state.savedItems = Array.isArray(items) ? items : [];
    state.savedIdSet = new Set(state.savedItems.map((it) => it.video_id).filter(Boolean));
    registerVideos(state.savedItems);
    els.savedNavCount.textContent = String(state.savedItems.length);
    els.savedCount.textContent = String(state.savedItems.length);
    writeSavedLocalStorage(state.savedItems);
  }

  async function loadSaved() {
    if (state.isLocalServer) {
      try {
        const resp = await fetch("/api/saved", { cache: "no-store" });
        if (resp.ok) {
          const data = await resp.json();
          if (data.refresh_interval_days) {
            state.savedRefreshDays = Number(data.refresh_interval_days);
          }
          setSavedItems(data.items || []);
          renderAll();
          return;
        }
      } catch (_) {
        // Fallback below
      }
    }
    setSavedItems(readSavedLocalStorage());
    renderAll();
  }

  async function saveVideosBatch(videos) {
    const cleanList = (videos || []).filter((v) => v && v.video_id);
    if (!cleanList.length) return;

    if (state.isLocalServer) {
      try {
        const resp = await fetch("/api/saved", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ videos: cleanList }),
        });
        if (resp.ok) {
          const data = await resp.json();
          setSavedItems(data.items || []);
          renderAll();
          showToast(`${cleanList.length}개 영상을 저장함에 보관했습니다.`);
          return;
        }
      } catch (_) {
        // Fallback to localStorage
      }
    }

    const nowIso = new Date().toISOString();
    const byId = new Map(state.savedItems.map((it) => [it.video_id, it]));
    cleanList.forEach((v) => {
      const existing = byId.get(v.video_id) || {};
      byId.set(v.video_id, {
        ...existing,
        ...v,
        url: videoUrlOf(v),
        saved_at: existing.saved_at || nowIso,
        fetched_at: v.fetched_at || nowIso,
        last_refreshed_at: existing.last_refreshed_at || nowIso,
        refresh_status: existing.refresh_status || "ok",
      });
    });
    const merged = Array.from(byId.values()).sort((a, b) =>
      String(b.saved_at || "").localeCompare(String(a.saved_at || ""))
    );
    setSavedItems(merged);
    renderAll();
    showToast(`${cleanList.length}개 영상을 브라우저 저장함에 보관했습니다.`);
  }

  async function removeSavedIds(ids) {
    const idList = (ids || []).filter(Boolean);
    if (!idList.length) return;

    if (state.isLocalServer) {
      try {
        const resp = await fetch("/api/saved/remove", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ video_ids: idList }),
        });
        if (resp.ok) {
          const data = await resp.json();
          setSavedItems(data.items || []);
          renderAll();
          showToast("저장함에서 해제했습니다.");
          return;
        }
      } catch (_) {
        // Fallback below
      }
    }

    const removeSet = new Set(idList);
    setSavedItems(state.savedItems.filter((it) => !removeSet.has(it.video_id)));
    renderAll();
    showToast("저장함에서 해제했습니다.");
  }

  async function toggleSaveById(videoId) {
    const video = state.videoIndex.get(videoId);
    if (!video) return;
    if (state.savedIdSet.has(videoId)) {
      await removeSavedIds([videoId]);
    } else {
      await saveVideosBatch([video]);
    }
  }

  async function triggerSavedRefresh() {
    if (!state.isLocalServer) {
      showToast("메타데이터 자동 갱신은 로컬 서버(유튜브_레이더.bat) 실행 중일 때 동작합니다.", 3800);
      return;
    }
    els.savedRefreshBtn.disabled = true;
    els.savedRefreshBtn.textContent = "갱신 중…";
    try {
      const resp = await fetch("/api/saved/refresh", { method: "POST" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      setSavedItems(data.items || []);
      renderAll();
      const st = data.stats || {};
      showToast(
        `저장 영상 갱신 완료: 정상 ${Number(st.refreshed || 0)}개` +
          (st.unavailable ? ` · 접근불가 ${Number(st.unavailable)}개` : ""),
        3800
      );
    } catch (_) {
      showToast("저장 영상 메타데이터 갱신에 실패했습니다.", 3500);
    } finally {
      els.savedRefreshBtn.disabled = false;
      els.savedRefreshBtn.textContent = "메타데이터 지금 갱신";
    }
  }

  /* Selection & Link Export */
  function updateSelectionBar() {
    const count = state.selectedIds.size;
    els.selectionBar.classList.toggle("hidden", count === 0);
    els.selectionCountLabel.textContent = `선택된 영상 ${count}개`;
    if (!els.exportModal.classList.contains("hidden")) {
      refreshExportModalContent();
    }
  }

  function toggleSelect(videoId) {
    if (!videoId) return;
    if (state.selectedIds.has(videoId)) {
      state.selectedIds.delete(videoId);
    } else {
      state.selectedIds.add(videoId);
    }
    updateSelectionBar();
    renderAll();
  }

  function selectMany(ids) {
    const valid = (ids || []).filter(Boolean);
    if (!valid.length) return;
    const allSelected = valid.every((id) => state.selectedIds.has(id));
    if (allSelected) {
      valid.forEach((id) => state.selectedIds.delete(id));
      showToast(`현재 목록 ${valid.length}개 선택 해제`);
    } else {
      valid.forEach((id) => state.selectedIds.add(id));
      showToast(`현재 목록 ${valid.length}개 선택됨`);
    }
    updateSelectionBar();
    renderAll();
  }

  function clearSelection() {
    state.selectedIds.clear();
    updateSelectionBar();
    renderAll();
  }

  function getSelectedVideos() {
    const out = [];
    state.selectedIds.forEach((id) => {
      const v = state.videoIndex.get(id);
      if (v) out.push(v);
    });
    return out;
  }

  function buildExportText(format) {
    const videos = getSelectedVideos();
    if (format === "title_url") {
      return videos
        .map((v) => `[${v.channel_label || v.channel_name || "YouTube"}] ${v.title || ""}\n${videoUrlOf(v)}`)
        .join("\n\n");
    }
    if (format === "markdown") {
      return videos
        .map((v) => `- [${v.title || v.video_id} (${v.channel_label || v.channel_name || "YouTube"})](${videoUrlOf(v)})`)
        .join("\n");
    }
    return videos.map((v) => videoUrlOf(v)).join("\n");
  }

  async function copyTextToClipboard(text, successMsg) {
    if (!text) {
      showToast("복사할 영상이 없습니다.");
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error("Clipboard API unavailable");
      }
      showToast(successMsg);
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      try {
        document.execCommand("copy");
        showToast(successMsg);
      } catch (err) {
        openExportModal();
        showToast("자동 복사 대신 링크 추출 창을 열었습니다.");
      } finally {
        ta.remove();
      }
    }
  }

  function refreshExportModalContent() {
    const videos = getSelectedVideos();
    els.exportTextarea.value = buildExportText(state.exportFormat);
    els.exportCountNote.textContent = `총 ${videos.length}개 영상`;
    document.querySelectorAll("[data-export-format]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.exportFormat === state.exportFormat);
    });
  }

  function openExportModal() {
    if (state.selectedIds.size === 0) {
      showToast("먼저 추출할 영상을 선택해 주세요.");
      return;
    }
    refreshExportModalContent();
    els.exportModal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    els.exportTextarea.focus();
    els.exportTextarea.select();
  }

  function closeExportModal() {
    els.exportModal.classList.add("hidden");
    document.body.style.overflow = "";
  }

  function setActiveView(view) {
    state.activeView = view === "saved" ? "saved" : "feed";
    const isSaved = state.activeView === "saved";
    els.feedView.classList.toggle("hidden", isSaved);
    els.savedView.classList.toggle("hidden", !isSaved);
    els.savedTabBtn.classList.toggle("active", isSaved);
    if (isSaved) {
      renderSaved();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function cardActionButtonsMarkup(videoId, isSavedView = false) {
    const isSelected = state.selectedIds.has(videoId);
    const isSaved = state.savedIdSet.has(videoId);
    return `
      <div class="card-actions">
        <button type="button" class="btn-chip-select ${isSelected ? "active" : ""}" data-select-id="${escapeHtml(videoId)}" aria-pressed="${isSelected}">
          ${isSelected ? "✓ 선택됨" : "☐ 선택"}
        </button>
        <button type="button" class="btn-chip-save ${isSaved ? "active" : ""}" data-save-id="${escapeHtml(videoId)}" aria-pressed="${isSaved}">
          ${isSavedView ? "★ 저장 해제" : isSaved ? "★ 저장됨" : "☆ 저장"}
        </button>
        ${
          !isSavedView
            ? `<button type="button" class="btn-chip-hide" data-hide-id="${escapeHtml(videoId)}" title="확인 완료 — 피드에서 숨기기">✓ 숨김</button>`
            : ""
        }
      </div>
    `;
  }

  function wireCardActionButtons(container) {
    container.querySelectorAll("[data-select-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleSelect(btn.dataset.selectId);
      });
    });
    container.querySelectorAll("[data-save-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleSaveById(btn.dataset.saveId);
      });
    });
    container.querySelectorAll("[data-hide-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const vid = btn.dataset.hideId;
        if (state.hiddenIdSet.has(vid)) {
          restoreHiddenIds([vid]);
        } else {
          const video = state.videoIndex.get(vid);
          if (video) hideVideosBatch([video], true);
        }
      });
    });
  }

  function buildCompactVideoCard(video, options = {}) {
    const {
      isRadar = false,
      isSavedView = false,
      embedInline = false,
    } = options;
    const channelLabel = video.channel_label || video.channel_name || "";
    const channelName = video.channel_name || channelLabel;
    const dateText = formatKoreanDateTime(video.published_at, video.published_label);
    const viewsRaw = formatViews(video.views).replace(/^조회수\s*/, "");
    const durText = formatDuration(video.duration_sec);
    const thumb = video.thumbnail_url || `https://i.ytimg.com/vi/${video.video_id}/hqdefault.jpg`;
    const isSelected = state.selectedIds.has(video.video_id);
    const isSaved = state.savedIdSet.has(video.video_id);
    const isDimmed = !isSavedView && state.hiddenIdSet.has(video.video_id);
    const isMembers = Boolean(video.is_members_only);

    const badgeMarkup = isRadar && video.ai_verified
      ? `<span class="yt-badge-mini accent-emerald">AI검증</span>`
      : video.badge
      ? `<span class="yt-badge-mini ${accentClass(video.accent)}">${escapeHtml(video.badge)}</span>`
      : "";

    const membersBadgeMarkup = isMembers
      ? `<span class="yt-badge-mini accent-members">★ 회원전용</span>`
      : "";

    const topLeftBadges = [
      isDimmed ? `<span class="yt-dim-pill">숨김</span>` : "",
      !isDimmed && isNewVideo(video.published_at) ? `<span class="yt-new-pill">NEW</span>` : "",
      isMembers ? `<span class="yt-members-pill">★ 회원전용</span>` : "",
    ]
      .filter(Boolean)
      .join("");

    const metaParts = [viewsRaw, dateText].filter(Boolean).join(" · ");

    const savedStrip = isSavedView
      ? (() => {
          const savedDate = formatKoreanDate(video.saved_at, "") || "오늘";
          const refreshedDate = formatKoreanDate(video.last_refreshed_at || video.fetched_at, "") || "오늘";
          const unavailable = video.refresh_status === "unavailable";
          return `
            <div class="yt-saved-strip">
              <span>저장 ${escapeHtml(savedDate)} · 갱신 ${escapeHtml(refreshedDate)}</span>
              <span class="saved-status-chip ${unavailable ? "unavailable" : "ok"}">${unavailable ? "불가" : "정상"}</span>
            </div>
          `;
        })()
      : "";

    const thumbAttr = isMembers
      ? `data-external-url="${escapeHtml(videoUrlOf(video))}"`
      : embedInline
      ? `data-embed-id="${escapeHtml(video.video_id)}" data-embed-title="${escapeHtml(video.title)}"`
      : `data-open-modal-id="${escapeHtml(video.video_id)}"`;
    const thumbTitle = isMembers ? "회원전용 영상 — 클릭 시 YouTube에서 바로 열기" : "클릭해서 영상 재생";

    return `
      <article class="yt-card ${isSelected ? "is-selected" : ""} ${isDimmed ? "is-dimmed" : ""}" data-video-id="${escapeHtml(video.video_id)}">
        <div class="yt-thumb" ${thumbAttr} title="${thumbTitle}">
          <img src="${escapeHtml(thumb)}" alt="${escapeHtml(video.title)}" loading="lazy" />
          ${topLeftBadges ? `<div class="yt-thumb-top-left">${topLeftBadges}</div>` : ""}
          <div class="yt-hover-play" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor">
              <path d="M8 5v14l11-7z"/>
            </svg>
          </div>
          ${durText ? `<span class="yt-dur-pill">${escapeHtml(durText)}</span>` : ""}
        </div>

        <div class="yt-card-body">
          <div class="yt-head-row">
            ${avatarMarkup(video.channel_avatar, channelName, "yt-avatar", "yt-avatar-fallback")}
            <div class="yt-head-text">
              <h3 class="yt-title" ${thumbAttr} title="${escapeHtml(video.title)}">${escapeHtml(video.title || "")}</h3>
              <div class="yt-meta-line">
                ${isRadar ? `<span class="yt-channel-name">${escapeHtml(channelLabel)}</span>` : ""}
                ${membersBadgeMarkup}
                ${isRadar ? badgeMarkup : ""}
                ${metaParts ? `<span>${isRadar ? "· " : ""}${escapeHtml(metaParts)}</span>` : ""}
              </div>
            </div>
          </div>

          ${savedStrip}

          <div class="yt-micro-actions">
            <div class="yt-micro-left">
              <button type="button" class="btn-chip-select ${isSelected ? "active" : ""}" data-select-id="${escapeHtml(video.video_id)}" aria-pressed="${isSelected}">
                ${isSelected ? "✓ 선택" : "☐ 선택"}
              </button>
              <button type="button" class="btn-chip-save ${isSaved ? "active" : ""}" data-save-id="${escapeHtml(video.video_id)}" aria-pressed="${isSaved}">
                ${isSavedView ? "★ 해제" : isSaved ? "★ 저장됨" : "☆ 저장"}
              </button>
              ${
                !isSavedView
                  ? `<button type="button" class="btn-chip-hide ${isDimmed ? "active" : ""}" data-hide-id="${escapeHtml(video.video_id)}" title="${isDimmed ? "숨김 해제" : "음영 처리 후 맨 뒤로"}">${isDimmed ? "↩ 해제" : "✓ 숨김"}</button>`
                  : ""
              }
            </div>
            <a class="yt-ext-link" href="${escapeHtml(videoUrlOf(video))}" target="_blank" rel="noopener noreferrer">원문 ↗</a>
          </div>
        </div>
      </article>
    `;
  }

  function wireCompactCardInteractions(container, videoList = []) {
    container.querySelectorAll("[data-embed-id]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("button, a")) return;
        const vid = el.dataset.embedId;
        const card = el.closest(".yt-card");
        const box = el.classList.contains("yt-thumb") ? el : card?.querySelector(".yt-thumb");
        if (!box || box.querySelector("iframe")) return;
        const title = el.dataset.embedTitle || "YouTube video";
        const iframe = document.createElement("iframe");
        iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(vid)}?autoplay=1&rel=0`;
        iframe.title = title;
        iframe.allow = "accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share";
        iframe.allowFullscreen = true;
        box.innerHTML = "";
        box.appendChild(iframe);
      });
    });

    container.querySelectorAll("[data-open-modal-id]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("button, a")) return;
        const vid = el.dataset.openModalId;
        const video = videoList.find((x) => x.video_id === vid) || state.videoIndex.get(vid);
        if (video) openPlayerModal(video, false);
      });
    });

    container.querySelectorAll("[data-external-url]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("button, a")) return;
        const url = el.dataset.externalUrl;
        if (url) window.open(url, "_blank", "noopener,noreferrer");
      });
    });

    wireCardActionButtons(container);
  }

  function renderFeatured() {
    const feed = state.feed;
    if (!feed) return;
    const channels = feed.channels?.featured || [];
    const pillItems = [{ id: "all", label: "전체" }, ...channels.map((c) => ({ id: c.id, label: c.label }))];

    const now = new Date();
    els.featuredTodayLabel.textContent = `오늘 올라온 영상 · ${now.getMonth() + 1}월 ${now.getDate()}일`;

    renderFilterPills(els.featuredFilters, pillItems, state.featuredFilter, (id) => {
      state.featuredFilter = id;
      renderFeatured();
    });

    const baseItems = (feed.featured || []).filter((v) => {
      if (v.is_short || v.is_live) return false;
      return matchesSearch(v);
    });
    const activeBase = baseItems.filter((v) => !state.hiddenIdSet.has(v.video_id));
    const allCount = activeBase.length;
    const todayCount = activeBase.filter((v) => isPublishedToday(v)).length;
    els.featuredAllCount.textContent = String(allCount);
    els.featuredTodayCount.textContent = String(todayCount);

    document.querySelectorAll("[data-featured-date-tab]").forEach((tabBtn) => {
      const active = tabBtn.dataset.featuredDateTab === state.featuredDateTab;
      tabBtn.classList.toggle("active", active);
      tabBtn.setAttribute("aria-selected", String(active));
    });

    const items = sortHiddenLast(
      baseItems.filter((v) => {
        if (state.featuredDateTab === "today" && !isPublishedToday(v)) return false;
        if (state.featuredFilter !== "all" && v.channel_key !== state.featuredFilter) return false;
        return true;
      })
    );

    state.visibleFeaturedIds = items.filter((v) => !state.hiddenIdSet.has(v.video_id)).map((v) => v.video_id);
    els.featuredCount.textContent = String(state.visibleFeaturedIds.length);

    const allVisSelected =
      state.visibleFeaturedIds.length > 0 && state.visibleFeaturedIds.every((id) => state.selectedIds.has(id));
    els.featuredSelectVisibleBtn.textContent = allVisSelected ? "보이는 영상 선택 해제" : "보이는 영상 전체 선택";

    if (!items.length) {
      els.featuredTrack.innerHTML =
        state.featuredDateTab === "today"
          ? `<div class="empty-state">오늘(${now.getMonth() + 1}월 ${now.getDate()}일) 새로 올라온 핵심 채널 영상이 아직 없습니다. ‘전체 기간’ 탭에서 이전 브리핑을 확인해 주세요.</div>`
          : `<div class="empty-state">조건에 맞는 핵심 채널 영상이 없습니다.</div>`;
      return;
    }

    els.featuredTrack.innerHTML = items
      .map((v) => buildCompactVideoCard(v, { embedInline: true }))
      .join("");
    wireCompactCardInteractions(els.featuredTrack, items);
  }

  function renderCollection() {
    const feed = state.feed;
    if (!feed) return;
    const channels = feed.channels?.collection || [];
    const pillItems = [{ id: "all", label: "전체" }, ...channels.map((c) => ({ id: c.id, label: c.label }))];

    renderFilterPills(els.collectionFilters, pillItems, state.collectionFilter, (id) => {
      state.collectionFilter = id;
      state.collectionRegPage = 0;
      state.collectionShortsPage = 0;
      renderCollection();
    });

    const allFiltered = (feed.collection || []).filter((v) => {
      if (v.is_live) return false;
      if (state.collectionFilter !== "all" && v.channel_key !== state.collectionFilter) return false;
      return matchesSearch(v);
    });

    const regular = sortHiddenLast(allFiltered.filter((v) => !v.is_short));
    const shorts = sortHiddenLast(allFiltered.filter((v) => v.is_short));
    const activeRegCount = regular.filter((v) => !state.hiddenIdSet.has(v.video_id)).length;
    const activeShortsCount = shorts.filter((v) => !state.hiddenIdSet.has(v.video_id)).length;

    els.collectionCount.textContent = String(activeRegCount + activeShortsCount);
    els.collectionRegCount.textContent = String(activeRegCount);

    const regTotalPages = Math.max(1, Math.ceil(regular.length / REG_PAGE_SIZE));
    if (state.collectionRegPage >= regTotalPages) state.collectionRegPage = regTotalPages - 1;
    if (state.collectionRegPage < 0) state.collectionRegPage = 0;

    const regStart = state.collectionRegPage * REG_PAGE_SIZE;
    const regSlice = regular.slice(regStart, regStart + REG_PAGE_SIZE);

    els.collectionRegPage.textContent = `${state.collectionRegPage + 1}/${regTotalPages}`;
    els.collectionRegPrev.disabled = state.collectionRegPage <= 0;
    els.collectionRegNext.disabled = state.collectionRegPage >= regTotalPages - 1;
    els.collectionRegNav.classList.toggle("hidden", regular.length <= REG_PAGE_SIZE);

    if (!regular.length) {
      els.collectionTrack.innerHTML = `<div class="empty-state">표시할 일반 영상이 없습니다.</div>`;
    } else {
      els.collectionTrack.innerHTML = regSlice
        .map((v) => buildCompactVideoCard(v, { embedInline: false }))
        .join("");
      wireCompactCardInteractions(els.collectionTrack, regSlice);
    }

    if (shorts.length > 0) {
      els.collectionSplit.classList.remove("no-shorts");
      els.shortsBlock.classList.remove("hidden");
      els.shortsCount.textContent = String(activeShortsCount);

      const shortsTotalPages = Math.max(1, Math.ceil(shorts.length / SHORTS_PAGE_SIZE));
      if (state.collectionShortsPage >= shortsTotalPages) state.collectionShortsPage = shortsTotalPages - 1;
      if (state.collectionShortsPage < 0) state.collectionShortsPage = 0;

      const sStart = state.collectionShortsPage * SHORTS_PAGE_SIZE;
      const shortsSlice = shorts.slice(sStart, sStart + SHORTS_PAGE_SIZE);

      els.collectionShortsPage.textContent = `${state.collectionShortsPage + 1}/${shortsTotalPages}`;
      els.collectionShortsPrev.disabled = state.collectionShortsPage <= 0;
      els.collectionShortsNext.disabled = state.collectionShortsPage >= shortsTotalPages - 1;
      els.collectionShortsNav.classList.toggle("hidden", shorts.length <= SHORTS_PAGE_SIZE);

      els.shortsTrack.innerHTML = shortsSlice
        .map((v) => {
          const thumb = v.thumbnail_url || `https://i.ytimg.com/vi/${v.video_id}/hqdefault.jpg`;
          const label = v.channel_label || v.channel_name || "";
          const isSelected = state.selectedIds.has(v.video_id);
          const isSaved = state.savedIdSet.has(v.video_id);
          const isDimmed = state.hiddenIdSet.has(v.video_id);
          return `
            <article class="short-card ${isSelected ? "is-selected" : ""} ${isDimmed ? "is-dimmed" : ""}" data-open-short-id="${escapeHtml(v.video_id)}">
              <img src="${escapeHtml(thumb)}" alt="${escapeHtml(v.title)}" loading="lazy" />
              <div class="short-action-bar">
                <button type="button" class="short-action-btn select ${isSelected ? "active" : ""}" data-select-id="${escapeHtml(v.video_id)}" title="선택">${isSelected ? "✓" : "☐"}</button>
                <button type="button" class="short-action-btn save ${isSaved ? "active" : ""}" data-save-id="${escapeHtml(v.video_id)}" title="저장">${isSaved ? "★" : "☆"}</button>
                <button type="button" class="short-action-btn hide ${isDimmed ? "active" : ""}" data-hide-id="${escapeHtml(v.video_id)}" title="${isDimmed ? "숨김 해제" : "음영 처리 후 맨 뒤로"}">${isDimmed ? "↩" : "×"}</button>
              </div>
              <div class="short-gradient"></div>
              <div class="short-content">
                <div class="short-badges">
                  <span class="short-channel-pill">${escapeHtml(label)}</span>
                  <span class="short-type-pill">쇼츠</span>
                </div>
                <h4 class="short-title">${escapeHtml(v.title)}</h4>
                <div class="short-footer">${escapeHtml(formatKoreanDateTime(v.published_at, v.published_label) || label)}</div>
              </div>
            </article>
          `;
        })
        .join("");

      els.shortsTrack.querySelectorAll("[data-open-short-id]").forEach((card) => {
        card.addEventListener("click", () => {
          const video = shortsSlice.find((x) => x.video_id === card.dataset.openShortId);
          if (video) openPlayerModal(video, true);
        });
      });
      wireCardActionButtons(els.shortsTrack);
    } else {
      els.collectionSplit.classList.add("no-shorts");
      els.shortsBlock.classList.add("hidden");
      els.shortsTrack.innerHTML = "";
    }
  }

  function renderRadar() {
    const feed = state.feed;
    if (!feed) return;
    const stats = feed.radar_stats || {};
    const radarItems = feed.radar || [];
    const radarShortItems = feed.radar_shorts || [];

    els.radarContent.innerHTML = "";
    els.radarFunnelBar.classList.add("hidden");

    if (stats.status === "missing_youtube_api" && radarItems.length === 0 && radarShortItems.length === 0) {
      els.radarCount.textContent = "설정 필요";
      if (els.radarFilters) els.radarFilters.innerHTML = "";
      if (els.radarShortsBlock) els.radarShortsBlock.classList.add("hidden");
      if (els.radarShortsTrack) els.radarShortsTrack.innerHTML = "";
      els.radarTrack.innerHTML = "";
      els.radarContent.innerHTML = `
        <div class="setup-empty-card">
          <div class="setup-empty-text">
            <h3>주제별 급상승 + AI 필터 레이더 준비됨</h3>
            <p>
              <code>미국 증시</code> · <code>반도체/AI</code> · <code>연준/금리</code> · <code>미국 ETF/배당</code> 관련 최근 ${escapeHtml(stats.lookback_hours || 72)}시간 신규 영상을
              조회수 기준(기본 ${Number(stats.min_views || 10000).toLocaleString()}회 이상)과 AI 품질 필터로 걸러 보여줍니다.<br />
              <strong>개인 유튜브 로그인 없이</strong> 무료 <code>YOUTUBE_API_KEY</code>와 <code>GEMINI_API_KEY</code>를 <code>.env</code>에 추가하면 자동 활성화됩니다.
            </p>
          </div>
          <button type="button" class="setup-cta-btn" id="radar-open-setup-btn">무료 API 설정 방법 보기</button>
        </div>
      `;
      document.getElementById("radar-open-setup-btn")?.addEventListener("click", openSetupModal);
      return;
    }

    // Funnel bar
    const reasons = Array.isArray(stats.reject_reasons) ? stats.reject_reasons : [];
    const aiLabel = stats.ai_filter_active ? "AI 품질 검증" : "AI 미연결 (조회수 기준)";
    els.radarFunnelBar.classList.remove("hidden");
    els.radarFunnelBar.innerHTML = `
      <div class="funnel-stats">
        <span class="funnel-step">후보 탐색 <strong>${Number(stats.candidates_found || 0)}</strong>개</span>
        <span class="funnel-arrow">→</span>
        <span class="funnel-step">조회수·스팸 필터 <strong>${Number(stats.after_view_filter || 0)}</strong>개</span>
        <span class="funnel-arrow">→</span>
        <span class="funnel-step pass">${escapeHtml(aiLabel)} 통과 <strong>${Number(stats.ai_passed || radarItems.length)}</strong>개</span>
        ${
          stats.shorts_found
            ? `<span class="funnel-arrow">·</span><span class="funnel-step">쇼츠 <strong>${Number(stats.shorts_found)}</strong>개</span>`
            : ""
        }
        ${
          stats.ai_rejected
            ? `<span class="funnel-arrow">·</span><span class="funnel-step drop">자동 제거 <strong>${Number(stats.ai_rejected)}</strong>개</span>`
            : ""
        }
      </div>
      ${
        reasons.length > 0
          ? `<button type="button" class="funnel-toggle" id="funnel-reasons-toggle">제거 사유 보기 (${reasons.length})</button>
             <ul class="funnel-reasons hidden" id="funnel-reasons-list">
               ${reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}
             </ul>`
          : ""
      }
    `;
    document.getElementById("funnel-reasons-toggle")?.addEventListener("click", () => {
      document.getElementById("funnel-reasons-list")?.classList.toggle("hidden");
    });

    const filteredShorts = sortHiddenLast(
      radarShortItems.filter((v) => {
        if (v.is_live) return false;
        return matchesSearch(v);
      })
    );

    const filtered = sortHiddenLast(
      radarItems.filter((v) => {
        if (v.is_live || v.is_short) return false;
        return matchesSearch(v);
      })
    );

    const activeFilteredCount = filtered.filter((v) => !state.hiddenIdSet.has(v.video_id)).length;
    const activeShortsCount = filteredShorts.filter((v) => !state.hiddenIdSet.has(v.video_id)).length;
    els.radarCount.textContent = String(activeFilteredCount + activeShortsCount);

    if (els.radarShortsBlock && els.radarShortsTrack) {
      if (filteredShorts.length > 0) {
        els.radarShortsBlock.classList.remove("hidden");
        if (els.radarShortsCount) els.radarShortsCount.textContent = String(activeShortsCount);
        els.radarShortsTrack.innerHTML = filteredShorts
          .map((v) => {
            const thumb = v.thumbnail_url || `https://i.ytimg.com/vi/${v.video_id}/hqdefault.jpg`;
            const label = v.channel_label || v.channel_name || "";
            const isSelected = state.selectedIds.has(v.video_id);
            const isSaved = state.savedIdSet.has(v.video_id);
            const isDimmed = state.hiddenIdSet.has(v.video_id);
            return `
              <article class="short-card ${isSelected ? "is-selected" : ""} ${isDimmed ? "is-dimmed" : ""}" data-open-short-id="${escapeHtml(v.video_id)}">
                <img src="${escapeHtml(thumb)}" alt="${escapeHtml(v.title)}" loading="lazy" />
                <div class="short-action-bar">
                  <button type="button" class="short-action-btn select ${isSelected ? "active" : ""}" data-select-id="${escapeHtml(v.video_id)}" title="선택">${isSelected ? "✓" : "☐"}</button>
                  <button type="button" class="short-action-btn save ${isSaved ? "active" : ""}" data-save-id="${escapeHtml(v.video_id)}" title="저장">${isSaved ? "★" : "☆"}</button>
                  <button type="button" class="short-action-btn hide ${isDimmed ? "active" : ""}" data-hide-id="${escapeHtml(v.video_id)}" title="${isDimmed ? "숨김 해제" : "음영 처리 후 맨 뒤로"}">${isDimmed ? "↩" : "×"}</button>
                </div>
                <div class="short-gradient"></div>
                <div class="short-content">
                  <div class="short-badges">
                    <span class="short-channel-pill">${escapeHtml(label)}</span>
                    <span class="short-type-pill">쇼츠</span>
                  </div>
                  <h4 class="short-title">${escapeHtml(v.title)}</h4>
                  <div class="short-footer">${escapeHtml([v.channel_name || label, formatKoreanDateTime(v.published_at, v.published_label)].filter(Boolean).join(" · "))}</div>
                </div>
              </article>
            `;
          })
          .join("");
        els.radarShortsTrack.querySelectorAll("[data-open-short-id]").forEach((card) => {
          card.addEventListener("click", () => {
            const video = filteredShorts.find((x) => x.video_id === card.dataset.openShortId);
            if (video) openPlayerModal(video, true);
          });
        });
        wireCardActionButtons(els.radarShortsTrack);
      } else {
        els.radarShortsBlock.classList.add("hidden");
        els.radarShortsTrack.innerHTML = "";
      }
    }

    if (!filtered.length) {
      els.radarTrack.innerHTML = `<div class="empty-state">필터 조건을 통과한 레이더 영상이 없습니다.</div>`;
      return;
    }

    els.radarTrack.innerHTML = filtered
      .map((v) => buildCompactVideoCard(v, { isRadar: true, embedInline: false }))
      .join("");
    wireCompactCardInteractions(els.radarTrack, filtered);
  }

  function renderSaved() {
    const filtered = state.savedItems.filter((v) => matchesSearch(v));
    state.visibleSavedIds = filtered.map((v) => v.video_id);
    els.savedCount.textContent = String(state.savedItems.length);

    const allVisSelected = filtered.length > 0 && filtered.every((v) => state.selectedIds.has(v.video_id));
    els.savedSelectVisibleBtn.textContent = allVisSelected ? "보이는 영상 선택 해제" : "보이는 영상 전체 선택";

    if (!filtered.length) {
      els.savedGrid.innerHTML = state.savedItems.length
        ? `<div class="empty-state">검색어와 일치하는 저장 영상이 없습니다.</div>`
        : `<div class="empty-state">아직 저장한 영상이 없습니다. 각 카드의 <strong>☆ 저장</strong> 버튼을 누르면 이곳에 모아두고 25일 주기로 자동 갱신됩니다.</div>`;
      return;
    }

    els.savedGrid.innerHTML = filtered
      .map((v) => buildCompactVideoCard(v, { isSavedView: true, embedInline: false }))
      .join("");
    wireCompactCardInteractions(els.savedGrid, filtered);
  }

  function renderPosts() {
    const feed = state.feed;
    if (!feed || !els.postsGrid) return;
    const channels = feed.posts_channels || [];
    const posts = feed.posts || [];
    const pillItems = [{ id: "all", label: "전체" }, ...channels.map((c) => ({ id: c.id, label: c.label }))];

    if (els.postsFilters) {
      renderFilterPills(els.postsFilters, pillItems, state.postsFilter, (id) => {
        state.postsFilter = id;
        renderPosts();
      });
    }

    const q = (state.searchQuery || "").trim().toLowerCase();
    const filtered = posts.filter((p) => {
      if (state.postsFilter !== "all" && p.channel_key !== state.postsFilter) return false;
      if (!q) return true;
      return `${p.content || ""} ${p.channel_label || ""} ${p.channel_name || ""}`.toLowerCase().includes(q);
    });

    if (els.postsCount) els.postsCount.textContent = String(filtered.length);
    if (!filtered.length) {
      els.postsGrid.innerHTML = `<div class="empty-state">수집된 커뮤니티 글이 없습니다.</div>`;
      return;
    }

    els.postsGrid.innerHTML = filtered
      .map((p) => {
        const label = p.channel_label || p.channel_name || "";
        const content = String(p.content || "");
        const needsToggle = content.length > 220 || content.split("\n").length > 5;
        const imgs = Array.isArray(p.images) ? p.images : [];
        const poll = Array.isArray(p.poll_choices) ? p.poll_choices : [];
        const postUrl = p.url || "#";
        return `
          <article class="post-card">
            <div class="post-head">
              <div class="post-author">
                ${avatarMarkup(p.channel_avatar, label, "post-avatar", "yt-avatar-fallback")}
                <div class="post-author-meta">
                  <div class="post-author-row">
                    <span class="post-channel-name">${escapeHtml(label)}</span>
                    ${p.badge ? `<span class="yt-badge-mini ${accentClass(p.accent)}">${escapeHtml(p.badge)}</span>` : ""}
                    ${p.is_members_only ? `<span class="yt-badge-mini accent-members">★ 회원전용</span>` : ""}
                  </div>
                  <span class="post-date">${escapeHtml(p.published_label || formatKoreanDate(p.published_at, ""))}</span>
                </div>
              </div>
            </div>
            ${content ? `<div class="post-body">${escapeHtml(content)}</div>` : ""}
            ${needsToggle ? `<button type="button" class="post-toggle-btn" data-post-toggle="1">더보기</button>` : ""}
            ${
              imgs.length
                ? `<div class="post-images">${imgs
                    .map(
                      (src) =>
                        `<a class="post-image-link" href="${escapeHtml(postUrl)}" target="_blank" rel="noopener noreferrer"><img src="${escapeHtml(src)}" alt="" loading="lazy" /></a>`
                    )
                    .join("")}</div>`
                : ""
            }
            ${
              poll.length
                ? `<div class="post-poll"><span class="post-poll-title">투표 항목</span>${poll
                    .map((c) => `<div class="post-poll-item">${escapeHtml(c)}</div>`)
                    .join("")}</div>`
                : ""
            }
            ${
              p.attached_video_id
                ? `<a class="post-video-chip" href="https://www.youtube.com/watch?v=${escapeHtml(p.attached_video_id)}" target="_blank" rel="noopener noreferrer">▶ ${escapeHtml(p.attached_video_title || "첨부 영상 보기")}</a>`
                : ""
            }
            <div class="post-footer">
              <span>${p.likes_label ? `👍 ${escapeHtml(p.likes_label)}` : "커뮤니티 글"}</span>
              <a class="yt-ext-link" href="${escapeHtml(postUrl)}" target="_blank" rel="noopener noreferrer">YouTube 원문 ↗</a>
            </div>
          </article>
        `;
      })
      .join("");

    els.postsGrid.querySelectorAll("[data-post-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const body = btn.closest(".post-card")?.querySelector(".post-body");
        if (!body) return;
        const expanded = body.classList.toggle("expanded");
        btn.textContent = expanded ? "접기" : "더보기";
      });
    });
  }

  function renderAll() {
    if (state.feed) {
      renderFeatured();
      renderCollection();
      renderRadar();
      renderPosts();
    }
    if (state.activeView === "saved") {
      renderSaved();
    }
  }

  function updateApiStatusUI() {
    const yt = Boolean(state.apiStatus.youtube_api_configured);
    const gm = Boolean(state.apiStatus.gemini_api_configured);

    els.apiStatusDot.classList.remove("ok", "partial", "off");
    if (yt && gm) {
      els.apiStatusDot.classList.add("ok");
      els.apiStatusText.textContent = "API 전체 연결됨";
    } else if (yt || gm) {
      els.apiStatusDot.classList.add("partial");
      els.apiStatusText.textContent = yt ? "YouTube API 연결됨" : "Gemini AI 연결됨";
    } else {
      els.apiStatusDot.classList.add("off");
      els.apiStatusText.textContent = "RSS 모드 (AI 미연결)";
    }

    els.modalYtStatus.textContent = yt ? "연결됨" : "미설정";
    els.modalYtStatus.classList.toggle("ok", yt);
    els.modalGeminiStatus.textContent = gm ? "연결됨" : "미설정";
    els.modalGeminiStatus.classList.toggle("ok", gm);
  }

  function openPlayerModal(video, isShort) {
    els.playerModalBadge.className = `badge-pill ${accentClass(video.accent)}`;
    els.playerModalBadge.textContent = video.badge || (isShort ? "쇼츠" : "영상");
    els.playerModalTitle.textContent = video.title || "";
    const metaParts = [
      video.channel_name || video.channel_label,
      formatKoreanDate(video.published_at, video.published_label),
      formatViews(video.views),
    ]
      .filter(Boolean)
      .join(" · ");
    els.playerModalMeta.textContent = metaParts;
    els.playerModalLink.href = videoUrlOf(video);

    els.playerFrameWrap.classList.toggle("short-aspect", Boolean(isShort));
    els.playerFrameWrap.innerHTML = `
      <iframe
        src="https://www.youtube.com/embed/${encodeURIComponent(video.video_id)}?autoplay=1&rel=0"
        title="${escapeHtml(video.title)}"
        allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
        allowfullscreen
      ></iframe>
    `;
    els.playerModal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closePlayerModal() {
    els.playerModal.classList.add("hidden");
    els.playerFrameWrap.innerHTML = "";
    document.body.style.overflow = "";
  }

  function openSetupModal() {
    updateApiStatusUI();
    els.setupModal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeSetupModal() {
    els.setupModal.classList.add("hidden");
    document.body.style.overflow = "";
  }

  function setRefreshing(running) {
    els.refreshBtn.disabled = running;
    els.refreshBtn.classList.toggle("loading", running);
    els.refreshBtnText.textContent = running ? "수집 중…" : "업데이트";
  }

  async function loadFeed() {
    try {
      let resp = await fetch(`/api/feed?t=${Date.now()}`, { cache: "no-store" });
      if (!resp.ok) {
        resp = await fetch(`./data/feed.json?t=${Date.now()}`, { cache: "no-store" });
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      state.feed = data;
      registerVideos(data.featured);
      registerVideos(data.collection);
      registerVideos(data.radar);
      registerVideos(data.radar_shorts);
      if (data.api_status) {
        state.apiStatus.youtube_api_configured = Boolean(data.api_status.youtube_api_configured);
        state.apiStatus.gemini_api_configured = Boolean(data.api_status.gemini_api_configured);
      }
      if (data.saved_refresh?.refresh_interval_days) {
        state.savedRefreshDays = Number(data.saved_refresh.refresh_interval_days);
      }
      els.lastUpdated.textContent = formatUpdatedAt(data.updated_at);
      updateApiStatusUI();
      lastSyncAt = Date.now();
      renderAll();
    } catch (err) {
      els.lastUpdated.textContent = "feed.json을 불러오지 못했습니다.";
      els.featuredTrack.innerHTML = `<div class="empty-state">수집 데이터가 아직 없습니다. <code>유튜브_레이더.bat</code>으로 서버를 켜고 업데이트 버튼을 눌러주세요.</div>`;
    }
  }

  function dataSignature() {
    return `${state.feed?.updated_at || ""}|${state.hiddenItems.map((x) => x.video_id).join(",")}|${state.savedItems.map((x) => x.video_id).join(",")}`;
  }

  async function syncLatestIfStale() {
    if (syncInFlight || !lastSyncAt || !state.isLocalServer) return;
    if (Date.now() - lastSyncAt < AUTO_SYNC_COOLDOWN_MS) return;
    syncInFlight = true;
    const prevSig = dataSignature();
    try {
      const [rf, rSav, rHid] = await Promise.all([
        fetch(`/api/feed?t=${Date.now()}`, { cache: "no-store" }),
        fetch("/api/saved", { cache: "no-store" }),
        fetch("/api/hidden", { cache: "no-store" }),
      ]);
      if (rf.ok) {
        const data = await rf.json();
        state.feed = data;
        registerVideos(data.featured);
        registerVideos(data.collection);
        registerVideos(data.radar);
        registerVideos(data.radar_shorts);
        if (data.api_status) {
          state.apiStatus.youtube_api_configured = Boolean(data.api_status.youtube_api_configured);
          state.apiStatus.gemini_api_configured = Boolean(data.api_status.gemini_api_configured);
        }
        if (data.saved_refresh?.refresh_interval_days) {
          state.savedRefreshDays = Number(data.saved_refresh.refresh_interval_days);
        }
        els.lastUpdated.textContent = formatUpdatedAt(data.updated_at);
        updateApiStatusUI();
      }
      if (rSav.ok) {
        const dSav = await rSav.json();
        if (dSav.refresh_interval_days) state.savedRefreshDays = Number(dSav.refresh_interval_days);
        setSavedItems(dSav.items || []);
      }
      if (rHid.ok) {
        const dHid = await rHid.json();
        setHiddenItems(dHid.items || []);
      }
      if (dataSignature() !== prevSig) {
        renderAll();
      }
    } catch (_) {
      // Silent background sync failure; user can retry via manual refresh
    } finally {
      syncInFlight = false;
      lastSyncAt = Date.now();
    }
  }

  async function checkServerStatus() {
    if (location.protocol === "file:") {
      els.fileBanner.classList.remove("hidden");
      await Promise.all([loadSaved(), loadHidden()]);
      return;
    }
    try {
      const resp = await fetch("/api/status", { cache: "no-store" });
      if (!resp.ok) {
        await Promise.all([loadSaved(), loadHidden()]);
        return;
      }
      const data = await resp.json();
      if (data && data.ok) {
        state.isLocalServer = true;
        state.apiStatus.youtube_api_configured = Boolean(data.youtube_api_configured);
        state.apiStatus.gemini_api_configured = Boolean(data.gemini_api_configured);
        updateApiStatusUI();
        if (data.refresh?.running) {
          setRefreshing(true);
          startPollingRefresh();
        }
      }
    } catch (_) {
      state.isLocalServer = false;
    }
    await Promise.all([loadSaved(), loadHidden()]);
  }

  function startPollingRefresh() {
    clearInterval(state.pollingTimer);
    state.pollingTimer = setInterval(async () => {
      try {
        const resp = await fetch("/api/status", { cache: "no-store" });
        if (!resp.ok) return;
        const data = await resp.json();
        if (!data.refresh?.running) {
          clearInterval(state.pollingTimer);
          setRefreshing(false);
          if (data.refresh?.last_error) {
            showToast(`업데이트 오류: ${data.refresh.last_error}`, 5000);
          } else {
            await loadFeed();
            await loadSaved();
            showToast("최신 유튜브 피드로 업데이트했습니다.");
          }
        }
      } catch (_) {
        clearInterval(state.pollingTimer);
        setRefreshing(false);
      }
    }, 2500);
  }

  async function triggerRefresh() {
    if (!state.isLocalServer) {
      await loadFeed();
      showToast("정적 모드에서는 저장된 최신 feed.json을 다시 불러옵니다. (새 수집은 로컬 서버 실행 필요)", 4000);
      return;
    }
    setRefreshing(true);
    try {
      const resp = await fetch("/api/refresh", { method: "POST" });
      const data = await resp.json();
      showToast(data.message || "업데이트를 시작했습니다.");
      if (data.started !== false) {
        startPollingRefresh();
      } else {
        setRefreshing(false);
      }
    } catch (err) {
      setRefreshing(false);
      showToast("서버에 연결하지 못했습니다.", 3500);
    }
  }

  function applyTheme(theme) {
    const isDark = theme === "dark";
    if (isDark) {
      document.documentElement.dataset.theme = "dark";
    } else {
      delete document.documentElement.dataset.theme;
    }
    if (els.themeToggleBtn) {
      els.themeToggleBtn.textContent = isDark ? "☀️ 라이트" : "🌙 다크";
    }
    try {
      localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
    } catch (_) {
      // Ignore storage errors
    }
  }

  function initTheme() {
    if (new URLSearchParams(location.search).get("preview") === "1") {
      document.getElementById("mobile-preview-link")?.classList.add("hidden");
    }
    let saved = "light";
    try {
      saved = localStorage.getItem(THEME_STORAGE_KEY) || "light";
    } catch (_) {
      saved = "light";
    }
    applyTheme(saved);
  }

  function toggleTheme() {
    const currentlyDark = document.documentElement.dataset.theme === "dark";
    applyTheme(currentlyDark ? "light" : "dark");
  }

  function initEvents() {
    els.themeToggleBtn?.addEventListener("click", toggleTheme);

    els.searchInput.addEventListener("input", (e) => {
      state.searchQuery = e.target.value || "";
      state.collectionRegPage = 0;
      state.collectionShortsPage = 0;
      renderAll();
    });

    els.collectionRegPrev?.addEventListener("click", () => {
      state.collectionRegPage = Math.max(0, state.collectionRegPage - 1);
      renderCollection();
    });
    els.collectionRegNext?.addEventListener("click", () => {
      state.collectionRegPage += 1;
      renderCollection();
    });
    els.collectionShortsPrev?.addEventListener("click", () => {
      state.collectionShortsPage = Math.max(0, state.collectionShortsPage - 1);
      renderCollection();
    });
    els.collectionShortsNext?.addEventListener("click", () => {
      state.collectionShortsPage += 1;
      renderCollection();
    });

    els.savedTabBtn.addEventListener("click", () => {
      setActiveView(state.activeView === "saved" ? "feed" : "saved");
    });

    els.savedBackBtn.addEventListener("click", () => setActiveView("feed"));
    els.savedSelectVisibleBtn.addEventListener("click", () => selectMany(state.visibleSavedIds));
    els.savedRefreshBtn.addEventListener("click", triggerSavedRefresh);

    document.querySelectorAll("[data-featured-date-tab]").forEach((tabBtn) => {
      tabBtn.addEventListener("click", () => {
        state.featuredDateTab = tabBtn.dataset.featuredDateTab;
        renderFeatured();
      });
    });

    els.featuredSelectVisibleBtn.addEventListener("click", () => selectMany(state.visibleFeaturedIds));

    document.querySelectorAll("[data-scroll-target]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = document.getElementById(btn.dataset.scrollTarget);
        if (!target) return;
        const dir = Number(btn.dataset.dir || 1);
        const step = Math.max(320, Math.floor(target.clientWidth * 0.78));
        target.scrollBy({ left: dir * step, behavior: "smooth" });
      });
    });

    els.selCopyUrlsBtn.addEventListener("click", () => {
      const text = buildExportText("urls");
      copyTextToClipboard(text, `링크 ${state.selectedIds.size}개를 클립보드에 복사했습니다.`);
    });
    els.selCopyTitleUrlsBtn.addEventListener("click", () => {
      const text = buildExportText("title_url");
      copyTextToClipboard(text, `제목+링크 ${state.selectedIds.size}개를 클립보드에 복사했습니다.`);
    });
    els.selOpenExportBtn.addEventListener("click", openExportModal);
    els.selSaveAllBtn.addEventListener("click", () => {
      saveVideosBatch(getSelectedVideos());
    });
    els.selHideAllBtn.addEventListener("click", () => {
      hideVideosBatch(getSelectedVideos(), true);
    });
    els.selClearBtn.addEventListener("click", clearSelection);

    if (els.hiddenModalBtn) {
      els.hiddenModalBtn.addEventListener("click", openHiddenModal);
    }
    if (els.hiddenModalClose) {
      els.hiddenModalClose.addEventListener("click", closeHiddenModal);
    }
    if (els.hiddenRestoreAllBtn) {
      els.hiddenRestoreAllBtn.addEventListener("click", () => {
        if (!state.hiddenItems.length) return;
        if (!confirm(`숨긴 영상 ${state.hiddenItems.length}개를 모두 복원할까요?`)) return;
        restoreHiddenIds([], true);
      });
    }
    if (els.hiddenModal) {
      els.hiddenModal.addEventListener("click", (e) => {
        if (e.target === els.hiddenModal) closeHiddenModal();
      });
    }

    document.querySelectorAll("[data-export-format]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.exportFormat = btn.dataset.exportFormat;
        refreshExportModalContent();
      });
    });
    els.exportCopyBtn.addEventListener("click", () => {
      copyTextToClipboard(els.exportTextarea.value, `추출된 링크 ${state.selectedIds.size}개를 복사했습니다.`);
    });
    els.exportModalClose.addEventListener("click", closeExportModal);
    els.exportCloseSecondaryBtn.addEventListener("click", closeExportModal);
    els.exportModal.addEventListener("click", (e) => {
      if (e.target === els.exportModal) closeExportModal();
    });

    els.refreshBtn.addEventListener("click", triggerRefresh);
    els.apiStatusBtn.addEventListener("click", openSetupModal);

    els.playerModalClose.addEventListener("click", closePlayerModal);
    els.playerModal.addEventListener("click", (e) => {
      if (e.target === els.playerModal) closePlayerModal();
    });

    els.setupModalClose.addEventListener("click", closeSetupModal);
    els.setupModal.addEventListener("click", (e) => {
      if (e.target === els.setupModal) closeSetupModal();
    });

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") syncLatestIfStale();
    });
    window.addEventListener("focus", syncLatestIfStale);

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        const sm = document.getElementById("settings-modal");
        if (sm && !sm.classList.contains("hidden")) closeSettingsModal();
        if (els.hiddenModal && !els.hiddenModal.classList.contains("hidden")) closeHiddenModal();
        if (!els.exportModal.classList.contains("hidden")) closeExportModal();
        if (!els.playerModal.classList.contains("hidden")) closePlayerModal();
        if (!els.setupModal.classList.contains("hidden")) closeSetupModal();
      }
    });
  }

  /* Channel Settings Modal */
  const cfgState = { draft: null, tab: "featured", saving: false };

  function cfgAllKnown() {
    if (!cfgState.draft) return [];
    return [
      ...(cfgState.draft.featured_channels || []),
      ...(cfgState.draft.collection_channels || []),
    ];
  }

  function cfgShortUrl(url) {
    try {
      const s = decodeURIComponent(String(url || "").replace(/^https?:\/\/(?:www\.)?youtube\.com/i, ""));
      return s.length > 52 ? s.slice(0, 52) + "…" : s;
    } catch (_) {
      return String(url || "").slice(0, 52);
    }
  }

  function cfgResolvePostItem(entry) {
    if (typeof entry === "string") {
      const found = cfgAllKnown().find((c) => c.id === entry);
      return found
        ? { label: found.label || found.badge || found.id, url: found.url || "", refId: entry, standalone: false }
        : { label: entry, url: "", refId: entry, standalone: false };
    }
    return {
      label: entry.label || entry.badge || cfgShortUrl(entry.url),
      url: entry.url || "",
      refId: entry.id || "",
      standalone: true,
    };
  }

  function renderSettingsModal() {
    const listEl = document.getElementById("cfg-list");
    const noteEl = document.getElementById("cfg-status-note");
    const d = cfgState.draft;
    if (!d) {
      if (listEl) listEl.innerHTML = `<div class="empty-state">설정을 불러오는 중…</div>`;
      return;
    }
    const fList = d.featured_channels || [];
    const cList = d.collection_channels || [];
    const pList = d.posts_channels || [];
    document.getElementById("cfg-tab-featured").textContent = `핵심 (${fList.length})`;
    document.getElementById("cfg-tab-collection").textContent = `모아보기 (${cList.length})`;
    document.getElementById("cfg-tab-posts").textContent = `게시판 (${pList.length})`;
    document.querySelectorAll("[data-cfg-tab]").forEach((b) => {
      b.classList.toggle("active", b.dataset.cfgTab === cfgState.tab);
    });

    const quickSec = document.getElementById("cfg-quick-section");
    const quickChips = document.getElementById("cfg-quick-chips");
    if (cfgState.tab === "posts") {
      const activePostIds = new Set(pList.map((p) => (typeof p === "string" ? p : p.id)).filter(Boolean));
      const avail = cfgAllKnown().filter((c) => c.id && !activePostIds.has(c.id));
      quickSec.classList.toggle("hidden", avail.length === 0);
      quickChips.innerHTML = avail
        .map((c) => `<button type="button" class="filter-pill" data-cfg-qadd="${escapeHtml(c.id)}">+ ${escapeHtml(c.label || c.id)}</button>`)
        .join("");
      quickChips.querySelectorAll("[data-cfg-qadd]").forEach((b) => {
        b.addEventListener("click", () => {
          d.posts_channels.push(b.dataset.cfgQadd);
          if (noteEl) noteEl.textContent = "저장 전 변경사항 있음";
          renderSettingsModal();
        });
      });
    } else {
      quickSec.classList.add("hidden");
    }

    if (cfgState.tab === "posts") {
      if (!pList.length) {
        listEl.innerHTML = `<div class="empty-state">게시판 수집 채널이 없습니다.</div>`;
        return;
      }
      listEl.innerHTML = pList
        .map((raw, i) => {
          const it = cfgResolvePostItem(raw);
          return `
            <div class="cfg-row">
              <div class="cfg-row-info">
                <div class="cfg-row-title">${escapeHtml(it.label)}<span class="cfg-tag">${it.standalone ? "링크전용" : "연동"}</span></div>
                <div class="cfg-row-url">${escapeHtml(cfgShortUrl(it.url) || it.refId)}</div>
              </div>
              <div class="cfg-row-btns">
                <button type="button" class="cfg-mini-btn" data-cfg-up="${i}" ${i === 0 ? "disabled" : ""}>▲</button>
                <button type="button" class="cfg-mini-btn" data-cfg-dn="${i}" ${i === pList.length - 1 ? "disabled" : ""}>▼</button>
                <button type="button" class="cfg-mini-btn del" data-cfg-del="${i}">삭제</button>
              </div>
            </div>
          `;
        })
        .join("");
    } else {
      const arr = cfgState.tab === "featured" ? fList : cList;
      const moveLabel = cfgState.tab === "featured" ? "→ 모아보기" : "→ 핵심";
      if (!arr.length) {
        listEl.innerHTML = `<div class="empty-state">등록된 채널이 없습니다.</div>`;
        return;
      }
      listEl.innerHTML = arr
        .map((c, i) => {
          const lbl = c.label || c.badge || cfgShortUrl(c.url);
          const hasFilter = Array.isArray(c.title_include_keywords) && c.title_include_keywords.length > 0;
          return `
            <div class="cfg-row">
              <div class="cfg-row-info">
                <div class="cfg-row-title">${escapeHtml(lbl)}${hasFilter ? `<span class="cfg-tag">필터</span>` : ""}</div>
                <div class="cfg-row-url">${escapeHtml(cfgShortUrl(c.url))}</div>
              </div>
              <div class="cfg-row-btns">
                <button type="button" class="cfg-mini-btn" data-cfg-up="${i}" ${i === 0 ? "disabled" : ""}>▲</button>
                <button type="button" class="cfg-mini-btn" data-cfg-dn="${i}" ${i === arr.length - 1 ? "disabled" : ""}>▼</button>
                <button type="button" class="cfg-mini-btn" data-cfg-move="${i}">${moveLabel}</button>
                <button type="button" class="cfg-mini-btn del" data-cfg-del="${i}">삭제</button>
              </div>
            </div>
          `;
        })
        .join("");
    }

    const key = cfgState.tab === "featured" ? "featured_channels" : cfgState.tab === "collection" ? "collection_channels" : "posts_channels";
    const arr = d[key];
    listEl.querySelectorAll("[data-cfg-up]").forEach((b) => b.addEventListener("click", () => {
      const i = Number(b.dataset.cfgUp);
      if (i > 0) { [arr[i - 1], arr[i]] = [arr[i], arr[i - 1]]; noteEl.textContent = "저장 전 변경사항 있음"; renderSettingsModal(); }
    }));
    listEl.querySelectorAll("[data-cfg-dn]").forEach((b) => b.addEventListener("click", () => {
      const i = Number(b.dataset.cfgDn);
      if (i < arr.length - 1) { [arr[i], arr[i + 1]] = [arr[i + 1], arr[i]]; noteEl.textContent = "저장 전 변경사항 있음"; renderSettingsModal(); }
    }));
    listEl.querySelectorAll("[data-cfg-move]").forEach((b) => b.addEventListener("click", () => {
      const i = Number(b.dataset.cfgMove);
      const [item] = arr.splice(i, 1);
      const targetKey = key === "featured_channels" ? "collection_channels" : "featured_channels";
      d[targetKey].push(item);
      noteEl.textContent = "저장 전 변경사항 있음";
      renderSettingsModal();
    }));
    listEl.querySelectorAll("[data-cfg-del]").forEach((b) => b.addEventListener("click", () => {
      const i = Number(b.dataset.cfgDel);
      const [removed] = arr.splice(i, 1);
      if (key !== "posts_channels" && removed && removed.id) {
        d.posts_channels = (d.posts_channels || []).filter((p) => p !== removed.id);
      }
      noteEl.textContent = "저장 전 변경사항 있음";
      renderSettingsModal();
    }));
  }

  async function openSettingsModal() {
    const modal = document.getElementById("settings-modal");
    const noteEl = document.getElementById("cfg-status-note");
    if (!modal) return;
    modal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    cfgState.draft = null;
    if (noteEl) noteEl.textContent = "불러오는 중…";
    renderSettingsModal();
    try {
      const r = await fetch(`/api/config?t=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const data = await r.json();
      const c = data.config || {};
      cfgState.draft = {
        ...c,
        featured_channels: Array.isArray(c.featured_channels) ? c.featured_channels.map((x) => ({ ...x })) : [],
        collection_channels: Array.isArray(c.collection_channels) ? c.collection_channels.map((x) => ({ ...x })) : [],
        posts_channels: Array.isArray(c.posts_channels) ? c.posts_channels.map((x) => (typeof x === "string" ? x : { ...x })) : [],
      };
      if (noteEl) noteEl.textContent = "변경 후 저장해 주세요";
      renderSettingsModal();
    } catch (_) {
      if (noteEl) noteEl.textContent = "설정 불러오기 실패";
      document.getElementById("cfg-list").innerHTML = `<div class="empty-state">설정을 불러오지 못했습니다.</div>`;
    }
  }

  function closeSettingsModal() {
    const modal = document.getElementById("settings-modal");
    if (!modal) return;
    modal.classList.add("hidden");
    document.body.style.overflow = "";
  }

  function applyConfigToLocalFeed(cfg) {
    if (!state.feed || !cfg) return;
    const reorder = (metaArr, cfgArr, vidArr) => {
      const metaMap = new Map((metaArr || []).map((m) => [m.id, m]));
      const allowed = new Set(cfgArr.map((c) => c.id).filter(Boolean));
      const nextMeta = [];
      for (const c of cfgArr) {
        if (metaMap.has(c.id)) nextMeta.push(metaMap.get(c.id));
      }
      const nextVids = (vidArr || []).filter((v) => allowed.has(v.channel_key));
      return [nextMeta, nextVids];
    };
    const [fMeta, fVids] = reorder(state.feed.channels?.featured, cfg.featured_channels || [], state.feed.featured);
    const [cMeta, cVids] = reorder(state.feed.channels?.collection, cfg.collection_channels || [], state.feed.collection);
    state.feed.channels = { featured: fMeta, collection: cMeta };
    state.feed.featured = fVids;
    state.feed.collection = cVids;

    const postIds = new Set((cfg.posts_channels || []).map((p) => (typeof p === "string" ? p : p.id)).filter(Boolean));
    if (Array.isArray(state.feed.posts_channels)) {
      const pmMap = new Map(state.feed.posts_channels.map((m) => [m.id, m]));
      state.feed.posts_channels = (cfg.posts_channels || [])
        .map((p) => pmMap.get(typeof p === "string" ? p : p.id))
        .filter(Boolean);
    }
    if (Array.isArray(state.feed.posts)) {
      state.feed.posts = state.feed.posts.filter((p) => postIds.has(p.channel_key));
    }
    renderAll();
  }

  async function saveSettings(triggerRefresh) {
    if (!cfgState.draft || cfgState.saving) return;
    cfgState.saving = true;
    const saveBtn = document.getElementById("cfg-save-btn");
    const runBtn = document.getElementById("cfg-save-run-btn");
    const noteEl = document.getElementById("cfg-status-note");
    saveBtn.disabled = true;
    runBtn.disabled = true;
    noteEl.textContent = "저장 중…";
    try {
      const r = await fetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ config: cfgState.draft, trigger_refresh: Boolean(triggerRefresh) }),
      });
      const data = await r.json();
      if (!r.ok || !data.ok) throw new Error(data.error || `HTTP ${r.status}`);
      applyConfigToLocalFeed(data.config);
      closeSettingsModal();
      showToast(data.refresh_message || "채널 설정을 저장했습니다.", 3800);
      if (data.refresh_started) {
        setRefreshing(true);
        startPollingRefresh();
      }
    } catch (err) {
      noteEl.textContent = `저장 실패: ${err.message || err}`;
      showToast("설정 저장에 실패했습니다.");
    } finally {
      cfgState.saving = false;
      saveBtn.disabled = false;
      runBtn.disabled = false;
    }
  }

  function initSettingsEvents() {
    document.getElementById("settings-open-btn")?.addEventListener("click", openSettingsModal);
    document.getElementById("settings-modal-close")?.addEventListener("click", closeSettingsModal);
    document.getElementById("settings-modal")?.addEventListener("click", (e) => {
      if (e.target === e.currentTarget) closeSettingsModal();
    });
    document.querySelectorAll("[data-cfg-tab]").forEach((b) => {
      b.addEventListener("click", () => {
        cfgState.tab = b.dataset.cfgTab;
        renderSettingsModal();
      });
    });
    document.getElementById("cfg-add-btn")?.addEventListener("click", () => {
      if (!cfgState.draft) return;
      const urlIn = document.getElementById("cfg-url-input");
      const labelIn = document.getElementById("cfg-label-input");
      const url = urlIn.value.trim();
      const label = labelIn.value.trim();
      if (!url || !/youtube\.com|youtu\.be|^@/i.test(url)) {
        showToast("유튜브 채널 또는 영상 링크를 입력해 주세요.");
        return;
      }
      const cleanUrl = url.startsWith("@") ? `https://www.youtube.com/${url}` : url;
      const newEntry = {
        id: `ch_${Date.now().toString(36)}`,
        url: cleanUrl,
        label,
        badge: label,
        accent: "blue",
      };
      if (cfgState.tab === "featured") cfgState.draft.featured_channels.push(newEntry);
      else if (cfgState.tab === "collection") cfgState.draft.collection_channels.push(newEntry);
      else cfgState.draft.posts_channels.push(newEntry);
      urlIn.value = "";
      labelIn.value = "";
      document.getElementById("cfg-status-note").textContent = "추가됨 — 저장 & 바로 수집을 눌러주세요";
      renderSettingsModal();
    });
    document.getElementById("cfg-save-btn")?.addEventListener("click", () => saveSettings(false));
    document.getElementById("cfg-save-run-btn")?.addEventListener("click", () => saveSettings(true));
  }

  initTheme();
  initEvents();
  initSettingsEvents();
  checkServerStatus();
  loadFeed();
})();
