// Tests for the /mama/ password gate (functions/mama/_middleware.js). Run: node --test tests/*.test.mjs
// Test values only: the real code and partner codes live in Cloudflare Pages secrets.
import { test } from "node:test";
import assert from "node:assert/strict";
import { onRequest } from "../functions/mama/_middleware.js";

const PAGE = '<h1>gift</h1><span>__MAMA_CODE_alpha__</span><button data-copy="__MAMA_CODE_alpha__"></button><i>__MAMA_CODE_beta__</i>';
const GATE = "<form>gate</form>";
const ENV = { MAMA_CODE: "TESTCODE", MAMA_CODES: JSON.stringify({ alpha: "ALPHA10", beta: "<b>" }) };

function ctx(request, env = ENV) {
  return {
    request,
    env: { ...env, ASSETS: { fetch: async (u) => new Response(new URL(u).pathname === "/gift-code/" ? GATE : "?") } },
    next: async () =>
      new Response(PAGE, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "public, max-age=600" } }),
  };
}
const URL_ = "https://www.gojiphysio.com/mama/";
const post = (code) => new Request(URL_, { method: "POST", body: new URLSearchParams({ code }) });
async function unlockCookie(env = ENV) {
  const r = await onRequest(ctx(post(env.MAMA_CODE), env));
  return r.headers.get("Set-Cookie").split(";")[0];
}

test("no cookie serves the gate, never the page", async () => {
  const r = await onRequest(ctx(new Request(URL_)));
  assert.equal(r.status, 200);
  assert.equal(await r.text(), GATE);
  assert.equal(r.headers.get("Cache-Control"), "private, no-store");
});

test("wrong code redirects with ?wrong and sets no cookie", async () => {
  const r = await onRequest(ctx(post("nope")));
  assert.equal(r.status, 303);
  assert.equal(r.headers.get("Location"), `${URL_}?wrong=1`);
  assert.equal(r.headers.get("Set-Cookie"), null);
});

test("right code (any case, stray spaces) unlocks with a secure cookie", async () => {
  const r = await onRequest(ctx(post("  testcode ")));
  assert.equal(r.status, 303);
  const cookie = r.headers.get("Set-Cookie");
  assert.match(cookie, /HttpOnly; Secure; SameSite=Lax/);
  assert.match(cookie, /Path=\/mama/);
  assert.doesNotMatch(cookie, /TESTCODE/i, "cookie holds a hash, not the code");
});

test("unlocked page has partner codes filled in, escaped, and is not cached", async () => {
  const pair = await unlockCookie();
  const r = await onRequest(ctx(new Request(URL_, { headers: { Cookie: `x=1; ${pair}` } })));
  const html = await r.text();
  assert.equal(html.match(/ALPHA10/g).length, 2, "text and copy button both filled");
  assert.match(html, /&lt;b&gt;/);
  assert.doesNotMatch(html, /__MAMA_CODE_/);
  assert.equal(r.headers.get("Cache-Control"), "private, no-store");
});

test("a missing or bad MAMA_CODES shows the fallback, not a placeholder", async () => {
  const env = { MAMA_CODE: "TESTCODE", MAMA_CODES: "not json" };
  const pair = await unlockCookie(env);
  const html = await (await onRequest(ctx(new Request(URL_, { headers: { Cookie: pair } }), env))).text();
  assert.doesNotMatch(html, /__MAMA_CODE_/);
  assert.match(html, /Ask us on WhatsApp/);
});

test("fails closed when MAMA_CODE is unset", async () => {
  const env = { MAMA_CODES: "{}" };
  for (const code of ["", "anything", "undefined"]) {
    const r = await onRequest(ctx(post(code), env));
    assert.equal(r.headers.get("Set-Cookie"), null);
  }
  const r = await onRequest(ctx(new Request(URL_, { headers: { Cookie: "goji_mama=" } }), env));
  assert.equal(await r.text(), GATE);
});

test("a forged cookie value does not unlock", async () => {
  const r = await onRequest(ctx(new Request(URL_, { headers: { Cookie: "goji_mama=1" } })));
  assert.equal(await r.text(), GATE);
});
