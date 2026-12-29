import { jsonResponse, loadSavedRows, SAVED_REFRESH_DAYS, sbFetch, utcIso } from "../_supabase.js";

export async function onRequestGet(context) {
  try {
    const items = await loadSavedRows(context.env);
    return jsonResponse({ ok: true, items, refresh_interval_days: SAVED_REFRESH_DAYS });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}

export async function onRequestPost(context) {
  let payload;
  try {
    payload = await context.request.json();
  } catch (_) {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }

  const incoming = [];
  if (Array.isArray(payload?.videos)) {
    for (const v of payload.videos) {
      if (v && typeof v === "object") incoming.push(v);
    }
  } else if (payload?.video && typeof payload.video === "object") {
    incoming.push(payload.video);
  }
  if (!incoming.length) {
    return jsonResponse({ ok: false, error: "video or videos is required" }, 400);
  }

  try {
    const existing = await loadSavedRows(context.env);
    const byId = new Map(existing.map((it) => [String(it.video_id), it]));
    const nowIso = utcIso();
    const rows = [];

    for (const v of incoming) {
      const vid = String(v.video_id || "").trim();
      if (!vid) continue;
      const prev = byId.get(vid) || {};
      const merged = {
        ...prev,
        ...v,
        video_id: vid,
        url: v.url || prev.url || `https://www.youtube.com/watch?v=${vid}`,
        saved_at: prev.saved_at || nowIso,
        fetched_at: v.fetched_at || nowIso,
        last_refreshed_at: v.last_refreshed_at || prev.last_refreshed_at || nowIso,
        refresh_status: v.refresh_status || prev.refresh_status || "ok",
      };
      rows.push({
        video_id: vid,
        payload: merged,
        saved_at: merged.saved_at,
        last_refreshed_at: merged.last_refreshed_at,
        refresh_status: merged.refresh_status,
      });
    }

    if (rows.length) {
      const up = await sbFetch(context.env, "yt_radar_saved?on_conflict=video_id", {
        method: "POST",
        headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
        body: JSON.stringify(rows),
      });
      if (!up.ok) {
        const txt = await up.text();
        return jsonResponse({ ok: false, error: `Supabase upsert HTTP ${up.status}: ${txt.slice(0, 160)}` }, 502);
      }
    }

    const items = await loadSavedRows(context.env);
    return jsonResponse({ ok: true, items, refresh_interval_days: SAVED_REFRESH_DAYS });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}
