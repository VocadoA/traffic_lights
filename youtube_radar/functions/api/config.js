import { getSupabaseConfig, jsonResponse, loadConfigRow, saveConfigRow } from "../_supabase.js";

const DEFAULT_REPO = "VocadoA/traffic_lights";
const WORKFLOW_FILE = "youtube_radar.yml";
const ACCENTS = ["blue", "teal", "violet", "emerald", "amber", "red", "indigo", "orange", "slate"];
const STRIP_PARAMS = new Set(["si", "feature", "pp", "ab_channel", "t", "list", "index"]);

function cleanYouTubeUrl(raw) {
  let s = String(raw || "").trim();
  if (!s) return "";
  if (!/^https?:\/\//i.test(s)) {
    if (s.startsWith("@")) s = `https://www.youtube.com/${s}`;
    else if (/^(?:www\.|m\.)?(?:youtube\.com|youtu\.be)\//i.test(s)) s = `https://${s}`;
    else return "";
  }
  let u;
  try {
    u = new URL(s);
  } catch (_) {
    return "";
  }
  const host = u.hostname.toLowerCase();
  const isYt =
    host === "youtube.com" ||
    host.endsWith(".youtube.com") ||
    host === "youtu.be";
  if (!isYt) return "";
  for (const key of Array.from(u.searchParams.keys())) {
    if (STRIP_PARAMS.has(key.toLowerCase())) {
      u.searchParams.delete(key);
    }
  }
  return u.toString();
}

function makeSlugId(url, prefix, idx) {
  const mChan = url.match(/\/channel\/(UC[A-Za-z0-9_-]{22})/);
  if (mChan) return `${prefix}_${mChan[1].slice(-10).toLowerCase()}`;
  const mHandle = url.match(/\/@([^/?#]+)/);
  if (mHandle) {
    try {
      const dec = decodeURIComponent(mHandle[1]).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
      if (dec) return dec.slice(0, 28);
    } catch (_) {
      // fallback below
    }
  }
  return `${prefix}_${Date.now().toString(36)}_${idx}`;
}

function sanitizeChannelEntry(raw, idx, usedIds, prefix = "ch") {
  if (!raw || typeof raw !== "object") return null;
  const cleanedUrl = cleanYouTubeUrl(raw.url);
  if (!cleanedUrl) return null;

  let id = String(raw.id || "").trim();
  if (!id || usedIds.has(id)) {
    let base = makeSlugId(cleanedUrl, prefix, idx);
    id = base;
    let suffix = 2;
    while (usedIds.has(id)) {
      id = `${base}_${suffix++}`;
    }
  }
  usedIds.add(id);

  const entry = { ...raw };
  entry.id = id;
  entry.url = cleanedUrl;
  const label = String(raw.label || "").trim();
  entry.label = label;
  entry.badge = String(raw.badge || label || "").trim();
  entry.accent = ACCENTS.includes(raw.accent) ? raw.accent : ACCENTS[idx % ACCENTS.length];
  return entry;
}

function sanitizePostsEntry(raw, idx, validChannelIds, usedPostIds) {
  if (typeof raw === "string") {
    const id = raw.trim();
    if (!id || !validChannelIds.has(id) || usedPostIds.has(id)) return null;
    usedPostIds.add(id);
    return id;
  }
  if (raw && typeof raw === "object") {
    const rawId = String(raw.id || "").trim();
    if (rawId && validChannelIds.has(rawId) && !raw.standalone) {
      if (usedPostIds.has(rawId)) return null;
      usedPostIds.add(rawId);
      return rawId;
    }
    const sanitized = sanitizeChannelEntry(raw, idx, usedPostIds, "post");
    if (!sanitized) return null;
    delete sanitized.standalone;
    return sanitized;
  }
  return null;
}

async function dispatchWorkflow(env) {
  const ghToken = (env.GITHUB_TOKEN || "").trim();
  const ghRepo = (env.GITHUB_REPO || DEFAULT_REPO).trim();
  const ghRef = (env.GITHUB_REF || "main").trim();
  if (!ghToken) {
    return {
      started: false,
      message: "설정 저장 완료 — GITHUB_TOKEN 미설정으로 다음 3시간 자동 수집 때 반영됩니다.",
    };
  }
  try {
    const r = await fetch(
      `https://api.github.com/repos/${ghRepo}/actions/workflows/${WORKFLOW_FILE}/dispatches`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${ghToken}`,
          Accept: "application/vnd.github+json",
          "Content-Type": "application/json",
          "User-Agent": "youtube-radar-cf",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        body: JSON.stringify({ ref: ghRef }),
      }
    );
    if (r.status === 204) {
      return { started: true, message: "설정 저장 완료 — 원격 수집을 시작했습니다 (약 25~40초 소요)." };
    }
    return { started: false, message: `설정 저장 완료 — 원격 수집 호출 실패 (HTTP ${r.status})` };
  } catch (err) {
    return { started: false, message: `설정 저장 완료 — 원격 수집 오류: ${String(err?.message || err)}` };
  }
}

export async function onRequestGet(context) {
  const cfg = getSupabaseConfig(context.env);
  if (!cfg.configured) {
    return jsonResponse({ ok: false, error: "Supabase not configured" }, 503);
  }
  try {
    const row = await loadConfigRow(context.env);
    if (!row) {
      return jsonResponse({ ok: false, error: "yt_radar_config row not found" }, 404);
    }
    return jsonResponse({ ok: true, config: row.config, updated_at: row.updated_at });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}

export async function onRequestPost(context) {
  const cfg = getSupabaseConfig(context.env);
  if (!cfg.configured) {
    return jsonResponse({ ok: false, error: "Supabase not configured" }, 503);
  }

  let payload;
  try {
    payload = await context.request.json();
  } catch (_) {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }

  const incoming = payload?.config;
  if (!incoming || typeof incoming !== "object") {
    return jsonResponse({ ok: false, error: "config object is required" }, 400);
  }

  try {
    const existingRow = await loadConfigRow(context.env);
    const existing = (existingRow && existingRow.config) || {};
    const nextConfig = {
      retention_days: existing.retention_days ?? 28,
      per_channel_limit: existing.per_channel_limit ?? 10,
      posts_per_channel_limit: existing.posts_per_channel_limit ?? 5,
      radar_config: existing.radar_config || {},
      featured_channels: Array.isArray(existing.featured_channels) ? existing.featured_channels : [],
      collection_channels: Array.isArray(existing.collection_channels) ? existing.collection_channels : [],
      posts_channels: Array.isArray(existing.posts_channels) ? existing.posts_channels : [],
    };

    const usedIds = new Set();
    if (Array.isArray(incoming.featured_channels)) {
      nextConfig.featured_channels = incoming.featured_channels
        .map((c, idx) => sanitizeChannelEntry(c, idx, usedIds, "feat"))
        .filter(Boolean);
    } else {
      for (const c of nextConfig.featured_channels) if (c?.id) usedIds.add(c.id);
    }

    if (Array.isArray(incoming.collection_channels)) {
      nextConfig.collection_channels = incoming.collection_channels
        .map((c, idx) => sanitizeChannelEntry(c, idx, usedIds, "col"))
        .filter(Boolean);
    } else {
      for (const c of nextConfig.collection_channels) if (c?.id) usedIds.add(c.id);
    }

    if (Array.isArray(incoming.posts_channels)) {
      const usedPostIds = new Set();
      nextConfig.posts_channels = incoming.posts_channels
        .map((p, idx) => sanitizePostsEntry(p, idx, usedIds, usedPostIds))
        .filter(Boolean);
    } else {
      nextConfig.posts_channels = nextConfig.posts_channels.filter(
        (p) => (typeof p === "string" ? usedIds.has(p) : Boolean(p && p.url))
      );
    }

    await saveConfigRow(context.env, nextConfig);

    let refreshStarted = false;
    let refreshMessage = "채널 설정을 저장했습니다.";
    if (payload?.trigger_refresh === true) {
      const disp = await dispatchWorkflow(context.env);
      refreshStarted = disp.started;
      refreshMessage = disp.message;
    }

    return jsonResponse({
      ok: true,
      config: nextConfig,
      refresh_started: refreshStarted,
      refresh_message: refreshMessage,
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}
