import { DurableObject } from "cloudflare:workers";

// The same Durable Object runs on a self-hosted workerd cluster and on
// Cloudflare. Only its host changes between those two platforms.
export class LoadActor extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.blockConcurrencyWhile(async () => {
      ctx.storage.sql.exec("CREATE TABLE IF NOT EXISTS writes (slot INTEGER PRIMARY KEY, seq INTEGER NOT NULL, payload TEXT NOT NULL, updated_at INTEGER NOT NULL)");
    });
  }

  async fetch(request) {
    if (request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
      return new Response("WebSocket required", { status: 426 });
    }
    const [client, socket] = Object.values(new WebSocketPair());
    // A regular accepted socket keeps the object resident for its lifetime.
    socket.accept();
    socket.addEventListener("message", (event) => {
      try {
        const message = JSON.parse(event.data);
        if (message.type === "retire") {
          socket.send(JSON.stringify({ type: "retiring" }));
          socket.close(1000, "One-minute workload complete");
          return;
        }
        if (message.type === "inspect") {
          const rows = this.ctx.storage.sql.exec("SELECT COUNT(*) AS rows, MAX(seq) AS last_seq FROM writes").toArray();
          socket.send(JSON.stringify({ type: "inspection", rows }));
          return;
        }
        if (message.type === "ping") {
          socket.send(JSON.stringify({ type: "pong" }));
          return;
        }
        if (message.type !== "write" || !Number.isSafeInteger(message.seq) || typeof message.payload !== "string" || message.payload.length !== 64) {
          throw new Error("Expected a numbered 64-byte write");
        }
        this.ctx.storage.sql.exec(
          "INSERT INTO writes (slot, seq, payload, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(slot) DO UPDATE SET seq=excluded.seq, payload=excluded.payload, updated_at=excluded.updated_at",
          message.seq % 16, message.seq, message.payload, Date.now(),
        );
        // The Durable Object output gate holds this reply until the write is durable.
        socket.send(JSON.stringify({ type: "write_result", seq: message.seq }));
      } catch (error) {
        socket.send(JSON.stringify({ type: "error", message: String(error) }));
      }
    });
    socket.send(JSON.stringify({ type: "connected", actorId: this.ctx.id.toString() }));
    return new Response(null, { status: 101, webSocket: client });
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    // Public deployments carry a shared token; the private cluster sets none.
    if (env.BENCH_TOKEN && url.searchParams.get("token") !== env.BENCH_TOKEN) {
      return new Response("Forbidden", { status: 403 });
    }
    const id = decodeURIComponent(url.pathname.slice(1));
    if (!id) return new Response("Actor name required", { status: 400 });
    return env.ACTORS.getByName(id).fetch(request);
  },
};
