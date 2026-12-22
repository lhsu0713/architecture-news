// Simple password lock for the Cloudflare website.
// The password is the Cloudflare secret SITE_PASSWORD (set by the GitHub workflow).
// Your browser asks once and then remembers it. Any user name works.
export async function onRequest({ request, env, next }) {
  const password = env.SITE_PASSWORD;
  if (!password) return new Response("Site password is not set.", { status: 503 });
  const header = request.headers.get("Authorization") || "";
  if (header.startsWith("Basic ")) {
    try {
      const decoded = atob(header.slice(6));
      const given = decoded.slice(decoded.indexOf(":") + 1);
      if (given === password) {
        const res = await next();
        const out = new Response(res.body, res);
        out.headers.set("Cache-Control", "private, no-store");
        out.headers.set("X-Robots-Tag", "noindex, nofollow");
        return out;
      }
    } catch (e) { /* fall through */ }
  }
  return new Response("Password needed.", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="Architecture News", charset="UTF-8"' },
  });
}
