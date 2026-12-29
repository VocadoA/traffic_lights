import { getSupabaseConfig, jsonResponse, sbFetch } from "../_supabase.js";

export async function onRequestGet(context) {
  const cfg = getSupabaseConfig(context.env);
  if (!cfg.configured) {
    return jsonResponse(
      { ok: false, error: "SUPABASE_SERVICE_ROLE_KEY 환경변수가 아직 설정되지 않았습니다." },
      503
    );
  }
  try {
    const res = await sbFetch(
      context.env,
      "yt_radar_feed?select=payload,updated_at&id=eq.latest&limit=1"
    );
    if (!res.ok) {
      return jsonResponse({ ok: false, error: `Supabase HTTP ${res.status}` }, 502);
    }
    const rows = await res.json();
    if (!Array.isArray(rows) || rows.length === 0 || !rows[0]?.payload) {
      return jsonResponse(
        { ok: false, error: "저장된 피드가 아직 없습니다. 수집을 먼저 실행해 주세요." },
        404
      );
    }
    return jsonResponse(rows[0].payload, 200);
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err?.message || err) }, 500);
  }
}
