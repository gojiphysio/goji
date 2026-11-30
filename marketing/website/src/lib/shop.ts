/**
 * Website shop catalogue (/shop), as collections.
 *
 * Mirrors business-intelligence/scripts/shop/catalog.json, which creates the
 * Stripe Products and Payment Links; keep names and prices in sync. A `buy`
 * option is a tracked `web-pay-<key>` go-link (app.py LINK_SLUGS) that 302s to
 * the item's Payment Link, so only use `buy` once that link exists in
 * SHOP_PAY_URLS. Until then an option is `ask` (price on request, WhatsApp) or
 * `soon` (placeholder, register interest on WhatsApp). Sales are entered into
 * Plato by the front desk (Phase 1), so pack sizes must match the Plato SKUs.
 */
import type { CtaSlug } from "./links.ts";

/**
 * The shop's checkout backend (booking service, POST /api/shop/checkout and
 * /api/shop/confirm). Production builds use PUBLIC_BOOKING_API. Cloudflare branch
 * previews (CF_PAGES_BRANCH != main) use the Stripe-sandbox service instead, so
 * a preview link can be shared for review without taking real money.
 * PUBLIC_SHOP_API overrides both (local testing).
 */
export const SHOP_SANDBOX_API = "https://goji-shop-sandbox-277737358846.asia-southeast1.run.app"; // booking/deploy_sandbox.sh

export function shopBackend(): { api: string; sandbox: boolean } {
  const branch = typeof process !== "undefined" ? process.env.CF_PAGES_BRANCH : undefined;
  const preview = !!branch && branch !== "main";
  const api = (import.meta.env.PUBLIC_SHOP_API as string | undefined)
    || (preview ? SHOP_SANDBOX_API : (import.meta.env.PUBLIC_BOOKING_API as string | undefined)) || "";
  const sandbox = preview || import.meta.env.PUBLIC_SHOP_SANDBOX === "1";
  return { api: api.replace(/\/$/, ""), sandbox };
}

/** "$1,229" -> 122900; undefined for "From $50" / no price. */
export function priceCents(price?: string): number | undefined {
  const m = price?.match(/^\$([\d,]+(?:\.\d{2})?)$/);
  return m ? Math.round(parseFloat(m[1].replace(/,/g, "")) * 100) : undefined;
}

export const VOUCHER_AMOUNTS = [50, 100, 150, 200, 300, 500];

/** Flat delivery fee (SGD), once per order, waived when the order holds an item
 *  with `deliveryIncluded` (the gift box). Display only: the booking service
 *  (shop.py DELIVERY_FEE_CENTS, FREE_DELIVERY_KEYS) prices it. */
export const DELIVERY_FEE = 20;

export type ShopStatus = "buy" | "ask" | "soon";

/** A buyable version of a product card (e.g. grip or non-grip sole). */
export interface ShopVariant {
  key: string;
  label: string;
  price?: string;
  status: ShopStatus;
  slug?: CtaSlug;
}

export interface ShopOption {
  key: string;
  name: string;
  detail?: string;
  /** Display price; omitted for `ask` / `soon` options. */
  price?: string;
  status: ShopStatus;
  /** Required when status is "buy". */
  slug?: CtaSlug;
  /** Product shots (first is the main image); turns the collection into product cards. */
  photos?: { src: string; alt: string }[];
  /** A short, playful line above the description, on product cards. */
  tagline?: string;
  /** A short product description, shown on product cards. */
  blurb?: string;
  /** Specifications, shown small under the description. */
  specs?: string[];
  /** Versions to pick between on a product card; each has its own price and link. */
  variants?: ShopVariant[];
  /** Price-list rows sharing a group ("1:1" / "2:1") show under a group switch. */
  group?: string;
  /** Sessions in a pack. The page works out the per-session price and the saving
   *  against the group's ala-carte session from the published prices. */
  sessions?: number;
  /** Full name for the cart line when `name` only reads well under its group. */
  cartName?: string;
}

export interface ShopCollection {
  /** Physical goods: the cart asks Pick Up or Delivery. */
  physical?: boolean;
  /** Labels and hints for the group switch, in order (first is selected). */
  groups?: { id: string; label: string; hint?: string }[];
  id: string;
  title: string;
  /** A short line under the title. */
  tagline?: string;
  /** "Instructor-led" / "Physiotherapist-led": who runs the session, shown first. */
  ledBy?: string;
  lead: string;
  /** Further paragraphs after the lead. */
  more?: string[];
  /** Small facts line, e.g. "55 minutes · Instructor-led". */
  meta?: string[];
  /** A quiet line under the purchase options. */
  note?: string;
  /** A discreet WhatsApp prompt under the purchase options. */
  ask?: string;
  /** A small policy link under the purchase options. */
  policy?: { href: string; label: string };
  /** A photo, or a watercolour bloom when there's no photo yet. */
  photo?: { src: string; alt: string; position?: string };
  bloom?: "berry" | "flower" | "ripen" | "sprig";
  /** Shown under the art when the collection has no photo yet. */
  artCaption?: string;
  options: ShopOption[];
}

/**
 * A featured item shown above the collections, as one large product block.
 * Set SEASONAL to undefined when the season ends. Its key must exist in
 * catalog.json (and so in Stripe) before checkout can price it.
 */
export interface ShopFeature {
  id: string;
  key: string;
  /** The product name: the heading and cart line. */
  name: string;
  /** The section-nav label. */
  nav: string;
  tagline: string;
  /** Opening paragraphs. */
  blurb: string[];
  /** A titled list of named services with a line each (the teleconsult, the guide). */
  care?: { title: string; items: { name: string; text: string }[] };
  /** Heading over `included` (default "What's inside"). */
  includedTitle?: string;
  /** "What's inside" list. */
  included?: string[];
  /** An extra block after the list (the partner perks). */
  extra?: { title: string; text: string };
  /** Short lines after the list. */
  notes?: string[];
  /** Physical goods: the cart asks Pick Up or Delivery. */
  physical?: boolean;
  /** The cart offers an optional gift message when this is in it. */
  giftMessage?: boolean;
  /** Delivery is in the price: an order with this in it pays no delivery fee.
   *  Display only: shop.py FREE_DELIVERY_KEYS prices it. */
  deliveryIncluded?: boolean;
  price: string;
  /** A previous price, shown struck through beside `price` during a limited
   *  reduction. Display only: Stripe charges `price` (catalog.json). Only use a
   *  price the item was genuinely offered at (misleading reference prices are an
   *  unfair practice under the CPFTA). Remove when the reduction ends. */
  wasPrice?: string;
  /** A small label beside a reduced price. */
  priceNote?: string;
  detail?: string;
  status: ShopStatus;
  photo: { src: string; alt: string };
  /** Site-wide announcement bar above the header, linking to this feature.
   *  Omit to hide the bar; it also goes when SEASONAL is set to undefined. */
  banner?: string;
}

export const SEASONAL: ShopFeature | undefined = {
  id: "postpartum-gift-box",
  key: "gift-box-postpartum",
  name: "The Goji Mama Postpartum Gift Box",
  nav: "Gift Box",
  tagline: "Because when a baby is born, a mum is born too.",
  blurb: [
    "Thoughtfully curated by our women's health physiotherapy team, the Goji Mama Gift Box brings together professional guidance, postpartum essentials, everyday comforts and little treats for both mum and baby.",
    "More than a gift, it's a little extra support for mum as she navigates recovery and a whole new chapter of life.",
  ],
  care: {
    title: "Care from Goji",
    items: [
      {
        name: "15-minute Women's Health Physiotherapy Teleconsult",
        text: "A private, one-to-one consultation with our women's health physiotherapist over Google Meet to discuss postpartum recovery, ask questions and receive personalised guidance on next steps.",
      },
      {
        name: "The Goji Guide to Postpartum Recovery & Diastasis Recti",
        text: "Our exclusive printed guide, developed by Goji's physiotherapy team to help mums understand abdominal muscle separation and navigate postpartum recovery with greater confidence.",
      },
    ],
  },
  includedTitle: "Inside your gift box",
  included: [
    "1 x Signature Goji Girl Crew Socks",
    "1 x Goji Massage Ball for Everyday Muscle Relief",
    "1 x Buttery-soft PlayYard Baby Onesie (3–6 months)",
    "1 x Clinician-formulated Roots² Postpartum Blend (60 capsules)",
  ],
  extra: {
    title: "A little more love",
    text: "Enjoy exclusive perks from Goji and some of our favourite partner brands, including Mitera, cheak, The Needy Socks, Kex Society and more.",
  },
  notes: [
    "Beautifully packaged in our signature Goji Gift Box, with the option to include a personalised message.",
    "For a new mum, a mum-to-be, or a little self-love.",
  ],
  price: "$199",
  wasPrice: "$249",
  priceNote: "Christmas special",
  detail: "Available for in-clinic collection or delivery. Islandwide delivery included.",
  banner: "New: Christmas 2026 Special - $199 The Goji Mama Postpartum Gift Box",
  status: "buy",
  physical: true,
  giftMessage: true,
  deliveryIncluded: true,
  photo: {
    src: "/photos/shop/gift-box-postpartum.webp",
    alt: "The Goji Mama postpartum gift box from Goji in Singapore, a mother and baby gift set: Goji Girl crew socks, a Goji massage ball, a PlayYard baby onesie and Roots² Postpartum Blend in a kraft gift box.",
  },
};

/** Section-nav labels, by collection id (the session collections share one). */
export const SHOP_NAV: { href: string; label: string }[] = [
  ...(SEASONAL ? [{ href: `#${SEASONAL.id}`, label: SEASONAL.nav }] : []),
  { href: "#goji-gang-merch", label: "Goji Socks" },
  { href: "#more-ways-to-move", label: "Pilates & Strength" },
  { href: "#gift-vouchers", label: "Gift Vouchers" },
];

/** The 1:1 / 2:1 switch on the session collections. */
const SESSION_GROUPS = [
  { id: "1:1", label: "1:1 Solo" },
  { id: "2:1", label: "2:1 Duet", hint: "Prices are for two participants." },
];

export const SHOP: ShopCollection[] = [
  {
    id: "goji-gang-merch",
    physical: true,
    title: "The Goji Sock Club",
    lead: "A little personality for every step, stretch and squat. Meet our signature crew socks, available with or without grip.",
    options: [
      {
        key: "socks-girl",
        name: "Goji Girl Socks",
        detail: "One pair",
        status: "buy",
        tagline: "Strut it, Goji Girl!",
        blurb:
          "Cream and goji-red crew socks starring our very own Pilates-loving Goji Girl. From the reformer to your coffee run.",
        specs: ["Size: EU 35–39", "Crew length: 18 cm", "Material: 85% combed cotton, 10% polyester, 5% spandex"],
        photos: [
          { src: "/photos/shop/socks-girl-art.webp", alt: "A Goji Girl sock from the side under a GOJI GIRL banner: cream rib-knit with a red cuff and an embroidered goji berry doing Pilates on a mat." },
          { src: "/photos/shop/socks-girl-sole.webp", alt: "The grip sole of a Goji Girl sock, covered in grip dots with GOJI spelt out across the middle." },
        ],
        variants: [
          { key: "socks-girl-grip", label: "Grip", price: "$20", status: "buy", slug: "web-pay-socks-girl-grip" },
          { key: "socks-girl-nongrip", label: "Non-grip", price: "$20", status: "buy", slug: "web-pay-socks-girl-nongrip" },
        ],
      },
      {
        key: "socks-gang",
        name: "Goji Gang Socks",
        detail: "One pair",
        status: "buy",
        tagline: "Squat it, Goji Gang!",
        blurb:
          "Oat and cocoa crew socks starring our effortlessly cool Goji Gang. For good moves and good company.",
        specs: ["Size: EU 38–43", "Crew length: 20 cm", "Material: 85% combed cotton, 10% polyester, 5% spandex"],
        photos: [
          { src: "/photos/shop/socks-gang-art.webp", alt: "A Goji Gang sock from the side under a GOJI GANG banner: oat rib-knit with a brown cuff and two embroidered goji berries, one in sunglasses." },
          { src: "/photos/shop/socks-gang-sole.webp", alt: "The grip sole of a Goji Gang sock, covered in grip dots with GOJI spelt out across the middle." },
        ],
        variants: [
          { key: "socks-gang-grip", label: "Grip", price: "$20", status: "buy", slug: "web-pay-socks-gang-grip" },
          { key: "socks-gang-nongrip", label: "Non-grip", price: "$20", status: "buy", slug: "web-pay-socks-gang-nongrip" },
        ],
      },
    ],
  },
  {
    id: "private-pilates",
    title: "Private Pilates",
    tagline: "Good moves. Good feels.",
    ledBy: "Instructor-led",
    lead:
      "Build strength, find your balance and move with greater confidence through personalised reformer and mat Pilates sessions with our STOTT PILATES® certified instructor.",
    more: ["Make it your own with a 1:1 session, or bring someone along for a 2:1 session."],
    meta: ["55 minutes", "Instructor-led", "All experience levels welcome"],
    note: "Packages are valid for six months from your first session.",
    photo: { src: "/photos/services/private-pilates.webp", alt: "A client on the reformer during a Private Pilates session at Goji." },
    groups: SESSION_GROUPS,
    options: [
      { key: "pp-1to1-1", group: "1:1", sessions: 1, name: "Ala-carte", cartName: "Private Pilates 1:1, ala-carte", price: "$160", status: "buy", slug: "web-pay-pp-1to1-1" },
      { key: "pp-1to1-5", group: "1:1", sessions: 5, name: "5-Session Pack", cartName: "Private Pilates 1:1, 5-session pack", price: "$750", status: "buy", slug: "web-pay-pp-1to1-5" },
      { key: "pp-1to1-10", group: "1:1", sessions: 10, name: "10-Session Pack", cartName: "Private Pilates 1:1, 10-session pack", price: "$1,400", status: "buy", slug: "web-pay-pp-1to1-10" },
      { key: "pp-2to1-1", group: "2:1", sessions: 1, name: "Ala-carte", cartName: "Private Pilates 2:1, ala-carte", price: "$210", status: "buy", slug: "web-pay-pp-2to1-1" },
      { key: "pp-2to1-5", group: "2:1", sessions: 5, name: "5-Session Pack", cartName: "Private Pilates 2:1, 5-session pack", price: "$1,000", status: "buy", slug: "web-pay-pp-2to1-5" },
      { key: "pp-2to1-10", group: "2:1", sessions: 10, name: "10-Session Pack", cartName: "Private Pilates 2:1, 10-session pack", price: "$1,900", status: "buy", slug: "web-pay-pp-2to1-10" },
    ],
  },
  {
    id: "clinical-pilates-sc",
    title: "Clinical Pilates & Strength & Conditioning",
    tagline: "Get stronger, with the right support.",
    ledBy: "Physiotherapist-led",
    lead:
      "Whether you're rebuilding strength after pregnancy, recovering from an injury or working towards your next movement milestone, our physiotherapists tailor each session to your body and goals.",
    more: ["Your sessions can combine Clinical Pilates and Strength & Conditioning, adapting as you progress."],
    meta: ["55 minutes", "Physiotherapist-led", "Available in 1:1 and 2:1"],
    note: "Packages are valid for six months from your first session.",
    ask: "New to Clinical Pilates or exercising with an injury? Speak to our team to find the right starting point for you.",
    photo: { src: "/photos/services/strength-conditioning.webp", alt: "A woman training with a kettlebell during a Goji Strength & Conditioning session." },
    groups: SESSION_GROUPS,
    options: [
      { key: "cpsc-1to1-1", group: "1:1", sessions: 1, name: "Ala-carte", cartName: "Clinical Pilates & S&C 1:1, ala-carte", price: "$180", status: "buy", slug: "web-pay-cpsc-1to1-1" },
      { key: "cpsc-1to1-5", group: "1:1", sessions: 5, name: "5-Session Pack", cartName: "Clinical Pilates & S&C 1:1, 5-session pack", price: "$850", status: "buy", slug: "web-pay-cpsc-1to1-5" },
      { key: "cpsc-1to1-10", group: "1:1", sessions: 10, name: "10-Session Pack", cartName: "Clinical Pilates & S&C 1:1, 10-session pack", price: "$1,600", status: "buy", slug: "web-pay-cpsc-1to1-10" },
      { key: "cpsc-2to1-1", group: "2:1", sessions: 1, name: "Ala-carte", cartName: "Clinical Pilates & S&C 2:1, ala-carte", price: "$230", status: "buy", slug: "web-pay-cpsc-2to1-1" },
      { key: "cpsc-2to1-5", group: "2:1", sessions: 5, name: "5-Session Pack", cartName: "Clinical Pilates & S&C 2:1, 5-session pack", price: "$1,100", status: "buy", slug: "web-pay-cpsc-2to1-5" },
      { key: "cpsc-2to1-10", group: "2:1", sessions: 10, name: "10-Session Pack", cartName: "Clinical Pilates & S&C 2:1, 10-session pack", price: "$2,100", status: "buy", slug: "web-pay-cpsc-2to1-10" },
    ],
  },
  {
    id: "gift-vouchers",
    title: "Goji Gift Vouchers",
    tagline: "Give a little Goji.",
    lead:
      "For the ones who spend so much time taking care of everyone else. Give them a little time to take care of themselves.",
    more: ["Choose your gift amount and let them discover the care and movement that feel right for them."],
    note: "Valid for six months from the date of purchase.",
    policy: { href: "/policies/#shop-gift-vouchers", label: "Gift voucher policy" },
    bloom: "ripen",
    options: [
      { key: "gift-voucher", name: "Goji Gift Voucher", price: "$50 to $500", status: "buy", slug: "web-pay-gift-voucher" },
    ],
  },
];

/** The session collections, shown together under "More ways to move". */
export const MOVE_IDS = ["private-pilates", "clinical-pilates-sc"];

/** Per-session price and saving for a pack, against the same group's single
 *  session, worked out from the published prices (never typed in). */
export function packMaths(c: ShopCollection, o: ShopOption): { perSession: number; saving: number } | undefined {
  if (!o.sessions || o.sessions < 2) return undefined;
  const single = c.options.find((x) => x.group === o.group && x.sessions === 1);
  const one = priceCents(single?.price);
  const pack = priceCents(o.price);
  if (!one || !pack) return undefined;
  return { perSession: Math.round(pack / o.sessions), saving: one * o.sessions - pack };
}
