export async function onRequest(context) {
  const url = new URL(context.request.url);
  const p = url.pathname;

  // Block direct static access to backend code, config, docs, and local JSON caches
  const lower = p.toLowerCase();
  if (
    lower.endsWith(".py") ||
    lower === "/channels_config.json" ||
    lower === "/deploy_cloudflare.md" ||
    lower === "/_supabase.js" ||
    lower.startsWith("/data/") ||
    lower.startsWith("/__pycache__/")
  ) {
    return new Response("Not Found", {
      status: 404,
      headers: {
        "X-Robots-Tag": "noindex, nofollow",
        "Cache-Control": "no-store",
      },
    });
  }

  const response = await context.next();
  const headers = new Headers(response.headers);
  headers.set("X-Robots-Tag", "noindex, nofollow");

  const contentType = headers.get("Content-Type") || "";
  if (p.startsWith("/api/") || contentType.includes("text/html")) {
    headers.set("Cache-Control", "no-store");
  }

  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}
