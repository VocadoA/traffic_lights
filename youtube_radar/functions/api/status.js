import { getSupabaseConfig, jsonResponse } from "../_supabase.js";

const DEFAULT_REPO = "VocadoA/traffic_lights";
const WORKFLOW_FILE = "youtube_radar.yml";

export async function onRequestGet(context) {
  const env = context.env || {};
  const sb = getSupabaseConfig(env);
  const ghToken = (env.GITHUB_TOKEN || "").trim();
  const ghRepo = (env.GITHUB_REPO || DEFAULT_REPO).trim();

  const refresh = {
    running: false,
    started_at: null,
    finished_at: null,
    last_error: null,
  };

  if (ghToken) {
    try {
      const r = await fetch(
        `https://api.github.com/repos/${ghRepo}/actions/workflows/${WORKFLOW_FILE}/runs?per_page=1`,
        {
          headers: {
            Authorization: `Bearer ${ghToken}`,
            Accept: "application/vnd.github+json",
            "User-Agent": "youtube-radar-cf",
            "X-GitHub-Api-Version": "2022-11-28",
          },
        }
      );
      if (r.ok) {
        const data = await r.json();
        const run = Array.isArray(data?.workflow_runs) ? data.workflow_runs[0] : null;
        if (run) {
          refresh.running = run.status === "queued" || run.status === "in_progress";
          refresh.started_at = run.run_started_at || run.created_at || null;
          refresh.finished_at = run.updated_at || null;
          if (run.status === "completed" && run.conclusion && run.conclusion !== "success") {
            refresh.last_error = `원격 수집 결과: ${run.conclusion}`;
          }
        }
      }
    } catch (_) {
      // Non-fatal status probe failure
    }
  }

  return jsonResponse({
    ok: true,
    mode: "cloudflare",
    supabase_configured: sb.configured,
    remote_refresh_configured: Boolean(ghToken),
    youtube_api_configured: true,
    gemini_api_configured: false,
    refresh,
  });
}
