import { jsonResponse, loadHiddenRows, purgeExpiredHiddenRows, sbFetch, utcIso } from "../_supabase.js";

export async function onRequestGet(context) {
  try {
    if (typeof context.waitUntil === "function") {
      context.waitUntil(purgeExpiredHiddenRows(context.env).catch(() => {}));
    }
    const items = await loadHiddenRows(context.env);
    return jsonResponse({ ok: true, items });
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
    const nowIso = utcIso();
    const rows = incoming
      .map((v) => {
        const vid = String(v.video_id || "").trim();
        if (!vid) return null;
        return {
          video_id: vid,
          title: String(v.title || vid).trim(),
          channel_label: String(v.channel_label || v.channel_name || "").trim(),
          url: String(v.url || `https://www.youtube.com/watch?v=${vid}`).trim(),
          published_at: v.published_at || null,
          hidden_at: v.hidden_at || nowIso,
        };
      })
      .filter(Boolean);

    if (rows.length) {
      const up = await sbFetch(context.env, "yt_radar_hidden?on_conflict=video_id", {
        method: "POST",
        headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
        body: JSON.stringify(rows),
      });
      if (!up.ok) {
        const txt = await up.text();
        return jsonResponse({ ok: false, error: `Supabase upsert HTTP ${up.status}: ${txt.slice(0, 160)}` }, 502);
      }
    }

    const items = await loadHiddenRows(context.env);
    return jsonResponse({ ok: true, items });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}
