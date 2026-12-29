import { jsonResponse, loadSavedRows, SAVED_REFRESH_DAYS, sbFetch, utcIso } from "../../_supabase.js";

export async function onRequestPost(context) {
  try {
    const saved = await loadSavedRows(context.env);
    const nowIso = utcIso();
    let refreshed = 0;
    let unavailable = 0;
    const rows = [];

    for (const item of saved) {
      const vid = String(item.video_id || "").trim();
      if (!vid) continue;
      const watchUrl = `https://www.youtube.com/watch?v=${vid}`;
      let status = item.refresh_status || "ok";
      const updated = { ...item };

      try {
        const oe = await fetch(
          `https://www.youtube.com/oembed?url=${encodeURIComponent(watchUrl)}&format=json`
        );
        if (oe.ok) {
          const data = await oe.json();
          if (data.title) updated.title = String(data.title).trim();
          if (data.thumbnail_url) updated.thumbnail_url = String(data.thumbnail_url);
          if (data.author_name && !updated.channel_name) updated.channel_name = String(data.author_name).trim();
          updated.fetched_at = nowIso;
          updated.last_refreshed_at = nowIso;
          updated.refresh_status = "ok";
          status = "ok";
          refreshed += 1;
        } else if (oe.status === 401 || oe.status === 404) {
          updated.last_refreshed_at = nowIso;
          updated.refresh_status = "unavailable";
          status = "unavailable";
          unavailable += 1;
        }
      } catch (_) {
        // Keep previous metadata on transient fetch failure
      }

      rows.push({
        video_id: vid,
        payload: updated,
        saved_at: updated.saved_at || nowIso,
        last_refreshed_at: updated.last_refreshed_at || nowIso,
        refresh_status: status,
      });
    }

    if (rows.length) {
      await sbFetch(context.env, "yt_radar_saved?on_conflict=video_id", {
        method: "POST",
        headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
        body: JSON.stringify(rows),
      });
    }

    const items = await loadSavedRows(context.env);
    return jsonResponse({
      ok: true,
      items,
      stats: { total: saved.length, refreshed, unavailable, refresh_interval_days: SAVED_REFRESH_DAYS },
      refresh_interval_days: SAVED_REFRESH_DAYS,
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}
