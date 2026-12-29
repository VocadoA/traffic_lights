import { jsonResponse, utcIso } from "../_supabase.js";

const DEFAULT_REPO = "VocadoA/traffic_lights";
const WORKFLOW_FILE = "youtube_radar.yml";

export async function onRequestPost(context) {
  const env = context.env || {};
  const ghToken = (env.GITHUB_TOKEN || "").trim();
  const ghRepo = (env.GITHUB_REPO || DEFAULT_REPO).trim();
  const ghRef = (env.GITHUB_REF || "main").trim();

  if (!ghToken) {
    return jsonResponse(
      {
        started: false,
        message: "GITHUB_TOKEN 미설정 — GitHub Actions 3시간 자동 수집이 유지됩니다.",
        refresh: { running: false, started_at: null, finished_at: null, last_error: null },
      },
      200
    );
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
      return jsonResponse(
        {
          started: true,
          message: "원격 수집을 시작했습니다 (약 25~40초 소요).",
          refresh: { running: true, started_at: utcIso(), finished_at: null, last_error: null },
        },
        202
      );
    }

    const txt = await r.text();
    return jsonResponse(
      {
        started: false,
        message: `GitHub Actions 호출 실패 (HTTP ${r.status}): ${txt.slice(0, 120)}`,
        refresh: { running: false, started_at: null, finished_at: null, last_error: `HTTP ${r.status}` },
      },
      502
    );
  } catch (err) {
    return jsonResponse(
      {
        started: false,
        message: `원격 수집 요청 오류: ${String(err?.message || err)}`,
        refresh: { running: false, started_at: null, finished_at: null, last_error: String(err?.message || err) },
      },
      500
    );
  }
}
