// Starred stories, shared between your phone and computer.
// Stored in Cloudflare KV (binding STARS). The password page in _middleware.js protects this too.
const KEY = "starred";

export async function onRequestGet({ env }) {
  if (!env.STARS) return Response.json({ sync: false }, { status: 501 });
  const ids = JSON.parse((await env.STARS.get(KEY)) || "[]");
  return Response.json({ sync: true, ids });
}

export async function onRequestPut({ request, env }) {
  if (!env.STARS) return Response.json({ sync: false }, { status: 501 });
  const body = await request.json().catch(() => null);
  const ids = Array.isArray(body && body.ids) ? body.ids.filter((x) => typeof x === "string" && x.length < 80).slice(0, 5000) : null;
  if (!ids) return Response.json({ error: "bad request" }, { status: 400 });
  await env.STARS.put(KEY, JSON.stringify([...new Set(ids)]));
  return Response.json({ sync: true, ids });
}
