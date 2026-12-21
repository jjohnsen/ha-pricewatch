// Tar imot FINN-varsler (Email Routing) og lagrer dem rått i KV i 30 dager. Pricewatch henter dem med
// GET /mails (liste med nøkler, eldste først) og GET /mails/<nøkkel> (rå e-post), og sletter dem med
// DELETE /mails/<nøkkel>. Authorization: Bearer <nøkkel>.
// KEY_SHA256 er bare hashen av nøkkelen; selve nøkkelen finnes bare hos appen (FINN_MAIL_KEY).
const SENDERS = ["agent@finn.no", "forwarding-noreply@google.com"]; // den siste: bekreftelsen fra Gmail
const MAX_SIZE = 5 * 1024 * 1024;
const TTL = 30 * 24 * 3600;

async function authorized(request, env) {
  const key = (request.headers.get("authorization") || "").replace(/^Bearer /, "");
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("") === env.KEY_SHA256;
}

export default {
  async email(message, env) {
    const header = (message.headers.get("from") || "").trim().toLowerCase();
    const from = header.match(/<([^<>]+)>$/)?.[1] ?? header;
    if (!SENDERS.includes(from) || message.rawSize > MAX_SIZE) {
      message.setReject("Not accepted");
      return;
    }
    const raw = await new Response(message.raw).arrayBuffer();
    await env.MAILS.put(`${new Date().toISOString()}_${crypto.randomUUID()}`, raw, { expirationTtl: TTL });
  },

  async fetch(request, env) {
    if (!(await authorized(request, env))) return new Response("Unauthorized", { status: 401 });
    const path = new URL(request.url).pathname;
    if (request.method === "DELETE" && path.startsWith("/mails/")) {
      await env.MAILS.delete(decodeURIComponent(path.slice(7)));
      return new Response(null, { status: 204 });
    }
    if (request.method !== "GET") return new Response("Method not allowed", { status: 405 });
    if (path === "/mails") {
      const { keys } = await env.MAILS.list(); // opptil 1000, sortert på nøkkel
      return Response.json(keys.map((k) => k.name));
    }
    if (path.startsWith("/mails/")) {
      const raw = await env.MAILS.get(decodeURIComponent(path.slice(7)), "arrayBuffer");
      if (raw) return new Response(raw, { headers: { "content-type": "message/rfc822" } });
    }
    return new Response("Not found", { status: 404 });
  },
};
