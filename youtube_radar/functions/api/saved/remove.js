import { encodeInList, jsonResponse, loadSavedRows, SAVED_REFRESH_DAYS, sbFetch } from "../../_supabase.js";

export async function onRequestPost(context) {
  let payload;
  try {
    payload = await context.request.json();
  } catch (_) {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }

  let ids = Array.isArray(payload?.video_ids) ? payload.video_ids : [];
  if (!ids.length && payload?.video_id) ids = [payload.video_id];
  ids = ids.map((x) => String(x || "").trim()).filter(Boolean);

  try {
    if (ids.length) {
      const del = await sbFetch(context.env, `yt_radar_saved?video_id=in.(${encodeURIComponent(encodeInList(ids))})`, {
        method: "DELETE",
        headers: { Prefer: "return=minimal" },
      });
      if (!del.ok) {
        const txt = await del.text();
        return jsonResponse({ ok: false, error: `Supabase delete HTTP ${del.status}: ${txt.slice(0, 160)}` }, 502);
      }
    }
    const items = await loadSavedRows(context.env);
    return jsonResponse({ ok: true, items, refresh_interval_days: SAVED_REFRESH_DAYS });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}
