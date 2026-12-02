/**
 * CTA link tracking.
 *
 * Repo hard rule (AGENTS.md): every outbound CTA routes through the public
 * redirector `go.gojiphysio.com/<slug>` (the `goji-links` Flask service) so the
 * click is logged and attributable. NEVER publish a raw wa.me / Plato URL.
 *
 * Only the slugs that already exist in `LINK_SLUGS`
 * (business-intelligence/scripts/dashboard/app.py) are exposed here. Adding a
 * new slug means adding it to that map first — the union type below will then
 * stop a typo or an un-wired slug from shipping.
 *
 * Golden-flow attribution: on-site `web-*` CTA links are decorated at runtime by
 * a small inline script in `BaseLayout.astro` that appends `?sid=<booking
 * session>&p=<path>`. The redirector logs those onto `link_click_events` so a
 * WhatsApp/book tap can be tied back to the booking session + page it came from.
 * Nothing to do at each call site — just use `cta()` / the `Button` `slug` prop.
 */

const REDIRECT_BASE = "https://go.gojiphysio.com";

/** Slugs the redirector serves today. Keep in sync with app.py `LINK_SLUGS`.
 * `web-99-wa` is the 9.9 Pilates / S&C promo CTA — a campaign slug, so drop it
 * from this union (and from `LINK_SLUGS`) when the offer ends. `bio-*` are the
 * Instagram link-in-bio CTAs, used only on /links (which replaces bio.site). */
export type CtaSlug =
  | "web-wa" | "web-book" | "web-99-wa" | "bio-wa" | "bio-book"
  // Shop: each redirects to that item's Stripe Payment Link (see lib/shop.ts).
  | "web-pay-pp-1to1-1" | "web-pay-pp-1to1-5" | "web-pay-pp-1to1-10"
  | "web-pay-pp-2to1-1" | "web-pay-pp-2to1-5" | "web-pay-pp-2to1-10"
  | "web-pay-cpsc-1to1-1" | "web-pay-cpsc-1to1-5" | "web-pay-cpsc-1to1-10"
  | "web-pay-cpsc-2to1-1" | "web-pay-cpsc-2to1-5" | "web-pay-cpsc-2to1-10"
  | "web-pay-gift-voucher"
  | "web-pay-socks-girl-grip" | "web-pay-socks-girl-nongrip"
  | "web-pay-socks-gang-grip" | "web-pay-socks-gang-nongrip"
  // Goji Mama gift box (/mama): teleconsult CTA → Plato booking, the Goji
  // first-appointment perk → WhatsApp, and one per partner brand's store.
  // Campaign slugs: drop them (and their LINK_SLUGS entries) when the gift retires.
  | "web-mama-plato" | "web-mama-wa"
  | "web-mama-kydra" | "web-mama-cheak" | "web-mama-kex" | "web-mama-needy"
  | "web-mama-roots2" | "web-mama-mitera";

/** Resolve a slug to its tracked redirect URL. */
export function cta(slug: CtaSlug): string {
  return `${REDIRECT_BASE}/${slug}`;
}

/** Human-friendly defaults for the web CTAs. */
export const CTA = {
  whatsapp: { slug: "web-wa" as CtaSlug, label: "Message us on WhatsApp" },
  book: { slug: "web-book" as CtaSlug, label: "Book an appointment" },
  promo99: { slug: "web-99-wa" as CtaSlug, label: "Claim the 9.9 offer on WhatsApp" },
} as const;
