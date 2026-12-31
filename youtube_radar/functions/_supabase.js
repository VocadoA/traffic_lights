const DEFAULT_SUPABASE_URL = "https://frbraqgcozrtirjxrdxm.supabase.co";
export const SAVED_REFRESH_DAYS = 25;
export const HIDDEN_RETENTION_DAYS = 28;

export function cutoffIsoDaysAgo(days = HIDDEN_RETENTION_DAYS) {
  return new Date(Date.now() - days * 86400 * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function utcIso() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function getSupabaseConfig(env) {
  const key = (env?.SUPABASE_SERVICE_ROLE_KEY || env?.SUPABASE_SECRET_KEY || "").trim();
  const url = ((env?.SUPABASE_URL || (key ? DEFAULT_SUPABASE_URL : "")) + "").trim().replace(/\/+$/, "");
  return { url, key, configured: Boolean(url && key) };
}

export function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Robots-Tag": "noindex, nofollow",
    },
  });
}

export async function sbFetch(env, path, opts = {}) {
  const cfg = getSupabaseConfig(env);
  if (!cfg.configured) {
    throw new Error("Supabase not configured (SUPABASE_SERVICE_ROLE_KEY missing)");
  }
  const headers = {
    apikey: cfg.key,
    Authorization: `Bearer ${cfg.key}`,
    "Content-Type": "application/json",
    ...(opts.headers || {}),
  };
  return fetch(`${cfg.url}/rest/v1/${path}`, {
    method: opts.method || "GET",
    headers,
    body: opts.body,
  });
}

export async function loadSavedRows(env) {
  const res = await sbFetch(
    env,
    "yt_radar_saved?select=video_id,payload,saved_at,last_refreshed_at,refresh_status&order=saved_at.desc"
  );
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`yt_radar_saved GET HTTP ${res.status}: ${txt.slice(0, 160)}`);
  }
  const rows = await res.json();
  if (!Array.isArray(rows)) return [];
  return rows
    .map((row) => {
      const item = { ...(row.payload || {}) };
      item.video_id = row.video_id || item.video_id || "";
      if (row.saved_at) item.saved_at = row.saved_at;
      if (row.last_refreshed_at) item.last_refreshed_at = row.last_refreshed_at;
      if (row.refresh_status) item.refresh_status = row.refresh_status;
      return item;
    })
    .filter((it) => it.video_id);
}

export async function loadHiddenRows(env, retentionDays = HIDDEN_RETENTION_DAYS) {
  const cutoff = encodeURIComponent(cutoffIsoDaysAgo(retentionDays));
  const res = await sbFetch(
    env,
    `yt_radar_hidden?select=video_id,title,channel_label,url,published_at,hidden_at&hidden_at=gte.${cutoff}&order=hidden_at.desc`
  );
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`yt_radar_hidden GET HTTP ${res.status}: ${txt.slice(0, 160)}`);
  }
  const rows = await res.json();
  return Array.isArray(rows) ? rows : [];
}

export async function purgeExpiredHiddenRows(env, retentionDays = HIDDEN_RETENTION_DAYS) {
  const cutoff = encodeURIComponent(cutoffIsoDaysAgo(retentionDays));
  const res = await sbFetch(env, `yt_radar_hidden?hidden_at=lt.${cutoff}`, {
    method: "DELETE",
    headers: { Prefer: "return=minimal" },
  });
  return res.ok;
}

export function encodeInList(ids) {
  return ids.map((id) => `"${String(id).replace(/"/g, "")}"`).join(",");
}

export async function loadConfigRow(env) {
  const res = await sbFetch(
    env,
    "yt_radar_config?select=payload,updated_at&id=eq.default&limit=1"
  );
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`yt_radar_config GET HTTP ${res.status}: ${txt.slice(0, 160)}`);
  }
  const rows = await res.json();
  if (!Array.isArray(rows) || !rows.length || !rows[0]?.payload) return null;
  return { config: rows[0].payload, updated_at: rows[0].updated_at || null };
}

export async function saveConfigRow(env, config) {
  const res = await sbFetch(env, "yt_radar_config?on_conflict=id", {
    method: "POST",
    headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
    body: JSON.stringify({
      id: "default",
      payload: config,
      updated_at: utcIso(),
    }),
  });
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`yt_radar_config POST HTTP ${res.status}: ${txt.slice(0, 160)}`);
  }
  return true;
}
