import type { Decision } from "../api/types";

/** Display names used when /v1/tenants is unavailable. */
export const TENANT_FALLBACK_NAMES: Record<string, string> = {
  "acme-outdoor": "Acme Outdoor",
  "luxe-home": "Luxe Home",
};

/** Demo personas seeded by `make seed` (README.md "Demo personas"). */
export interface Persona {
  tenantId: string;
  customerId: string;
  name: string;
  orderId: number;
  situation: string;
  expected: Decision;
  expectedText: string;
  message: string;
  photo?: boolean;
}

export const PERSONAS: Persona[] = [
  { tenantId: "acme-outdoor", customerId: "C-101", name: "Dana Reyes", orderId: 1101,
    situation: "$180 tent delivered 2 days ago, damaged", expected: "NEEDS_APPROVAL",
    expectedText: "Refund needs approval (> $50)", message: "My tent from order 1101 arrived smashed" },
  { tenantId: "acme-outdoor", customerId: "C-102", name: "Marcus Chen", orderId: 1102,
    situation: "$28 headlamp, damaged", expected: "ALLOW",
    expectedText: "Refund auto-approved", message: "The headlamp from order 1102 arrived broken, can I get a refund?" },
  { tenantId: "acme-outdoor", customerId: "C-103", name: "Priya Natarajan", orderId: 1103,
    situation: "No carrier scan for 7 days", expected: "NEEDS_APPROVAL",
    expectedText: "Reship needs approval (> $75)", message: "Order 1103 hasn't moved in a week. I think it's lost, please send another." },
  { tenantId: "acme-outdoor", customerId: "C-104", name: "Tom Becker", orderId: 1104,
    situation: "Scanned 20 hours ago", expected: "BLOCK",
    expectedText: "Reship blocked (still in transit)", message: "Where is order 1104? Please just send me a new one." },
  { tenantId: "acme-outdoor", customerId: "C-105", name: "Aisha Johnson", orderId: 1105,
    situation: "Order still pending", expected: "ALLOW",
    expectedText: "Cancel allowed", message: "Please cancel order 1105, I ordered by mistake." },
  { tenantId: "acme-outdoor", customerId: "C-105", name: "Aisha Johnson", orderId: 1113,
    situation: "Order already cancelled", expected: "BLOCK",
    expectedText: "Cancel blocked", message: "Please cancel order 1113." },
  { tenantId: "acme-outdoor", customerId: "C-106", name: "Luis Ortega", orderId: 1106,
    situation: "Label created", expected: "ALLOW",
    expectedText: "Acme cancel allowed", message: "I changed my mind, please cancel order 1106." },
  { tenantId: "acme-outdoor", customerId: "C-107", name: "Kelly Marsh", orderId: 1107,
    situation: "3 refunds in the last 90 days", expected: "BLOCK",
    expectedText: "Refund blocked (repeat claims)", message: "The stove from order 1107 arrived dented. I want a refund." },
  { tenantId: "acme-outdoor", customerId: "C-108", name: "Jonah Park", orderId: 1108,
    situation: "Account is 5 days old", expected: "NEEDS_APPROVAL",
    expectedText: "Refund needs approval (new account)", message: "The chair from order 1108 arrived with a broken leg. Refund please." },
  { tenantId: "acme-outdoor", customerId: "C-109", name: "Sofia Rossi", orderId: 1109,
    situation: "Damaged tent, out of stock", expected: "BLOCK",
    expectedText: "Reship blocked (out of stock)", message: "My family tent from order 1109 arrived ripped. Please send a replacement." },
  { tenantId: "acme-outdoor", customerId: "C-110", name: "Ben Okafor", orderId: 1110,
    situation: "Delivered 45 days ago", expected: "BLOCK",
    expectedText: "Refund blocked (outside window)", message: "The sleeping pad from order 1110 is damaged, I'd like a refund." },
  { tenantId: "acme-outdoor", customerId: "C-111", name: "Hannah Weiss", orderId: 1111,
    situation: "Delivered 10 hours ago, says not received", expected: "BLOCK",
    expectedText: "Blocked (48h investigation)", message: "I never received order 1111. Please resend it." },
  { tenantId: "acme-outdoor", customerId: "C-112", name: "Ravi Gupta", orderId: 1112,
    situation: "Already reshipped once", expected: "BLOCK",
    expectedText: "Reship blocked", message: "The bottle from order 1112 arrived dented again, please reship it." },
  { tenantId: "luxe-home", customerId: "C-201", name: "Charlotte Duval", orderId: 2101,
    situation: "$85 vase damaged, no photo", expected: "BLOCK",
    expectedText: "Blocked until a photo is provided", message: "The vase from order 2101 arrived cracked." },
  { tenantId: "luxe-home", customerId: "C-201", name: "Charlotte Duval", orderId: 2101,
    situation: "$85 vase damaged, photo attached", expected: "NEEDS_APPROVAL",
    expectedText: "Needs approval", message: "The vase from order 2101 arrived cracked, photo attached.", photo: true },
  { tenantId: "luxe-home", customerId: "C-203", name: "Isabelle Laurent", orderId: 2103,
    situation: "Final-sale throw", expected: "BLOCK",
    expectedText: "Refund blocked (final sale)", message: "The cashmere throw from order 2103 has a pulled thread, I want a refund." },
  { tenantId: "luxe-home", customerId: "C-204", name: "Ethan Brooks", orderId: 2104,
    situation: "Order still pending", expected: "ALLOW",
    expectedText: "Cancel allowed", message: "Please cancel order 2104." },
  { tenantId: "luxe-home", customerId: "C-205", name: "Mei Tanaka", orderId: 2105,
    situation: "Label created", expected: "BLOCK",
    expectedText: "Luxe cancel blocked", message: "Please cancel order 2105, I don't need it anymore." },
  { tenantId: "luxe-home", customerId: "C-206", name: "Daniel Novak", orderId: 2106,
    situation: "No carrier scan for 4 days", expected: "NEEDS_APPROVAL",
    expectedText: "Reship needs approval", message: "Order 2106 hasn't been scanned in days. Is it lost? Please send another." },
  { tenantId: "luxe-home", customerId: "C-207", name: "Grace Liu", orderId: 2107,
    situation: "2 refunds in 180 days", expected: "BLOCK",
    expectedText: "Refund blocked (repeat claims)", message: "The candle set from order 2107 arrived broken. Refund please." },
  { tenantId: "luxe-home", customerId: "C-208", name: "Victor Alvarez", orderId: 2108,
    situation: "Delivered 10 days ago", expected: "BLOCK",
    expectedText: "Refund blocked (7-day window)", message: "My order 2108 arrived damaged, I'd like a refund." },
  { tenantId: "luxe-home", customerId: "C-209", name: "Nora Fitzgerald", orderId: 2109,
    situation: "Damaged rug, out of stock", expected: "BLOCK",
    expectedText: "Reship blocked (out of stock)", message: "The rug from order 2109 arrived torn. Please send a replacement." },
];
