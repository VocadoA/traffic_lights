const CANONICAL_HOST = "radar.gyeolstudio.app";

export async function onRequest(context) {
  const url = new URL(context.request.url);
  const host = url.hostname.toLowerCase();

  // Force all *.pages.dev requests through the Access-protected custom domain
  if (host.endsWith(".pages.dev")) {
    const baseHeaders = {
      "X-Robots-Tag": "noindex, nofollow",
      "Cache-Control": "no-store",
    };
    if (context.request.method !== "GET" && context.request.method !== "HEAD") {
      return new Response("Forbidden", { status: 403, headers: baseHeaders });
    }
    return new Response(null, {
      status: 301,
      headers: {
        ...baseHeaders,
        Location: `https://${CANONICAL_HOST}${url.pathname}${url.search}`,
      },
    });
  }

  const p = url.pathname;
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
  if (
    p.startsWith("/api/") ||
    p === "/sw.js" ||
    p === "/manifest.json" ||
    contentType.includes("text/html")
  ) {
    headers.set("Cache-Control", "no-store");
  }

  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}
