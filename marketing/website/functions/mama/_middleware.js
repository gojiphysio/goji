/**
 * Password gate for /mama/ (the Goji Mama gift page), as a Cloudflare Pages
 * Function. It runs on the server for every request under /mama, so the
 * page's content never reaches a visitor who hasn't entered the code printed
 * on the gift card.
 *
 * The repo is PUBLIC, so nothing secret lives in it. Two Cloudflare Pages
 * settings (Settings → Variables and Secrets, type "Secret", Production):
 *   MAMA_CODE   the card's password (e.g. the one printed on the card).
 *   MAMA_CODES  JSON of partner promo codes by key, e.g. {"kydra":"…","cheak":"…"}.
 *               The built page carries only `__MAMA_CODE_<key>__` placeholders,
 *               which this function fills in for unlocked visitors.
 *
 *   GET  with the unlock cookie  → the real page, codes filled in.
 *   GET  without it              → the /gift-code/ form, served at this URL.
 *   POST code=<right code>       → set the cookie, 303 back to /mama/.
 *   POST code=<wrong code>       → 303 to /mama/?wrong=1 (form shows an error).
 *
 * Fails closed: with MAMA_CODE unset, no code unlocks the page. The cookie
 * holds a hash of the code (never the code), so changing MAMA_CODE locks
 * everyone out until they re-enter it. Responses are `no-store` so Cloudflare's
 * edge never caches the unlocked page for someone without the cookie.
 */

const COOKIE = "goji_mama";
const MAX_AGE = 60 * 60 * 24 * 365; // a year: recipients come back for the codes
const PLACEHOLDER = /__MAMA_CODE_([a-z0-9]+)__/g;
const MISSING = "Ask us on WhatsApp";

async function token(code) {
  const bytes = new TextEncoder().encode(`goji-mama:${code.trim().toUpperCase()}`);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function readCookie(request, name) {
  const header = request.headers.get("Cookie") || "";
  for (const part of header.split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return null;
}

const escapeHtml = (s) =>
  String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function partnerCodes(env) {
  try {
    const parsed = JSON.parse(env.MAMA_CODES || "{}");
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {}; // bad JSON: show the fallback text rather than break the page
  }
}

function headers(response) {
  const h = new Headers(response.headers);
  h.set("Cache-Control", "private, no-store");
  h.set("X-Robots-Tag", "noindex");
  return h;
}

function redirect(url, extraHeaders = {}) {
  return new Response(null, {
    status: 303,
    headers: { Location: url, "Cache-Control": "no-store", ...extraHeaders },
  });
}

export async function onRequest(context) {
  const { request, env, next } = context;
  const url = new URL(request.url);
  const secret = String(env.MAMA_CODE || "").trim();
  const expected = secret ? await token(secret) : null;

  if (request.method === "POST") {
    let given = "";
    try {
      const form = await request.formData();
      given = String(form.get("code") || "");
    } catch {
      /* not a form post: treated as a wrong code */
    }
    if (expected && given.trim() && (await token(given)) === expected) {
      return redirect(new URL("/mama/", url).toString(), {
        "Set-Cookie": `${COOKIE}=${expected}; Path=/mama; Max-Age=${MAX_AGE}; HttpOnly; Secure; SameSite=Lax`,
      });
    }
    return redirect(new URL("/mama/?wrong=1", url).toString());
  }

  if (expected && readCookie(request, COOKIE) === expected) {
    const res = await next();
    const h = headers(res);
    if (!(res.headers.get("Content-Type") || "").includes("text/html")) {
      return new Response(res.body, { status: res.status, headers: h });
    }
    const codes = partnerCodes(env);
    const html = (await res.text()).replace(PLACEHOLDER, (_, key) =>
      escapeHtml(typeof codes[key] === "string" && codes[key].trim() ? codes[key].trim() : MISSING),
    );
    h.delete("Content-Length");
    h.delete("ETag");
    return new Response(html, { status: res.status, headers: h });
  }

  // Locked: serve the code form in place of the page (status 200 so the
  // address bar keeps /mama/ and the form posts straight back here).
  const gate = await env.ASSETS.fetch(new URL("/gift-code/", url));
  return new Response(gate.body, { status: gate.status, headers: headers(gate) });
}
