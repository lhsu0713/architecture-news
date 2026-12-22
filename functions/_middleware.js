// Password page for the Cloudflare website.
// The password is the Cloudflare secret SITE_PASSWORD (set by the GitHub workflow).
// After the right password, a cookie keeps you signed in for a year on that device.
const COOKIE = "an_auth";

async function token(pw) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("architecture-news:" + pw));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const MAX_TRIES = 10;        // wrong passwords allowed per hour, per internet address
const LOCK_SECONDS = 3600;

function page(wrong, locked) {
  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Architecture News</title>
<link rel="manifest" href="/app/manifest.webmanifest"><link rel="apple-touch-icon" href="/app/apple-touch-icon.png">
<link rel="icon" type="image/png" href="/app/icon-192.png"><meta name="theme-color" content="#7b3fe4">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Arch News">
<style>
:root{color-scheme:light dark}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;
font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:#fafafa;color:#1a1a1a}
@media (prefers-color-scheme:dark){body{background:#141414;color:#f2f2f2}input{background:#1e1e1e;color:#f2f2f2;border-color:#444}}
form{width:100%;max-width:340px;display:flex;flex-direction:column;gap:12px;text-align:center}
h1{font-size:30px;margin:0 0 8px;letter-spacing:-.02em}
input{font:inherit;font-size:17px;padding:13px 14px;border:1px solid #ccc;border-radius:10px}
button{font:inherit;font-size:17px;font-weight:600;padding:13px;border:0;border-radius:10px;background:#7b3fe4;color:#fff;cursor:pointer}
p{margin:0;min-height:1.3em;color:#ff5a36;font-size:14px}
</style></head><body>
<form method="post" action="/__login">
<h1>Architecture News</h1>
<input type="password" name="password" placeholder="Password" autocomplete="current-password" autofocus aria-label="Password">
<button type="submit">Open</button>
<p role="alert">${locked ? "Too many wrong tries. Please wait an hour and try again." : wrong ? "Wrong password, try again." : ""}</p>
</form></body></html>`;
}

const html = (body, status) =>
  new Response(body, { status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow" } });

export async function onRequest({ request, env, next }) {
  const password = env.SITE_PASSWORD;
  if (!password) return new Response("Site password is not set.", { status: 503 });
  const good = await token(password);
  const url = new URL(request.url);
  // The app icon and home-screen settings are public, so phones can show the icon.
  if (url.pathname.startsWith("/app/")) return next();

  if (url.pathname === "/__login" && request.method === "POST") {
    // Limit wrong tries, counted in the same KV store as the stars (when it is switched on).
    const kv = env.STARS;
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const tryKey = `tries:${ip}`;
    const tries = kv ? parseInt((await kv.get(tryKey)) || "0", 10) : 0;
    if (tries >= MAX_TRIES) return html(page(false, true), 429);
    const form = await request.formData();
    if (String(form.get("password") || "") === password) {
      if (kv && tries) await kv.delete(tryKey);
      return new Response(null, {
        status: 303,
        headers: {
          Location: "/",
          "Set-Cookie": `${COOKIE}=${good}; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Lax`,
        },
      });
    }
    if (kv) await kv.put(tryKey, String(tries + 1), { expirationTtl: LOCK_SECONDS });
    return html(page(true, tries + 1 >= MAX_TRIES), 401);
  }

  const cookies = request.headers.get("Cookie") || "";
  if (cookies.split(/;\s*/).includes(`${COOKIE}=${good}`)) {
    const res = await next();
    const out = new Response(res.body, res);
    out.headers.set("Cache-Control", "private, no-store");
    out.headers.set("X-Robots-Tag", "noindex, nofollow");
    return out;
  }
  return html(page(false, false), 401);
}
