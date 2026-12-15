import { Buffer } from "node:buffer";
import { PromisedWebSockets } from "telegram/extensions/PromisedWebSockets";

type AcceptedSocket = WebSocket & { accept: () => void };
const DC_HOSTS: Record<number, string> = { 1: "pluto", 2: "venus", 3: "aurora", 4: "vesta", 5: "flora" };
export function telegramDcHost(id: number) {
  const host = DC_HOSTS[id];
  if (!host) throw new Error("Telegram markazi topilmadi.");
  return `${host}.web.telegram.org`;
}

/** Byte-stream adapter: outbound Worker fetch Upgrade, native WebSocket in dev. */
export class InternalTelegramSocket extends PromisedWebSockets {
  private activeSocket: WebSocket | undefined;
  private buffered = Buffer.alloc(0);
  private ended = false;
  private wake: (() => void) | undefined;

  override async connect(_port: number, host: string, testServers = false) {
    if (!/^(pluto|venus|aurora|vesta|flora)\.web\.telegram\.org$/.test(host) || testServers)
      throw new Error("Telegram transport manzili noto‘g‘ri.");
    const path = `https://${host}/apiws`;
    let socket: WebSocket;
    if ("WebSocketPair" in globalThis) {
      const response = await fetch(path, { headers: { Upgrade: "websocket", "Sec-WebSocket-Protocol": "binary" }, signal: AbortSignal.timeout(10000) });
      const accepted = (response as Response & { webSocket?: AcceptedSocket }).webSocket;
      if (response.status !== 101 || !accepted) throw new Error("Telegram WebSocket ochilmadi.");
      socket = accepted;
      this.bind(socket);
      accepted.accept();
    } else {
      socket = new WebSocket(path.replace("https:", "wss:"), "binary");
      this.bind(socket);
      await new Promise<void>((resolve, reject) => {
        socket.addEventListener("open", () => resolve(), { once: true });
        socket.addEventListener("error", () => reject(new Error("Telegram WebSocket ochilmadi.")), { once: true });
      });
    }
    if (this.ended) { socket.close(); throw new Error("Telegram ulanishi yopildi."); }
    return this;
  }
  private bind(socket: WebSocket) {
    this.activeSocket = socket;
    socket.binaryType = "arraybuffer";
    socket.addEventListener("message", (event: MessageEvent) => {
      if (!(event.data instanceof ArrayBuffer)) { void this.close(); return; }
      this.buffered = Buffer.concat([this.buffered, Buffer.from(event.data)]);
      this.wake?.(); this.wake = undefined;
    });
    const end = () => { this.ended = true; this.wake?.(); this.wake = undefined; };
    socket.addEventListener("close", end);
    socket.addEventListener("error", end);
  }
  override async read(count: number): Promise<Buffer> {
    while (!this.buffered.length && !this.ended) await new Promise<void>((resolve) => { this.wake = resolve; });
    if (this.ended) throw new Error("Telegram ulanishi yopildi.");
    const result = this.buffered.subarray(0, count);
    this.buffered = this.buffered.subarray(result.length);
    return result;
  }
  override async readExactly(count: number): Promise<Buffer> {
    const parts: Buffer[] = [];
    let remaining = count;
    while (remaining > 0) { const part = await this.read(remaining); parts.push(part); remaining -= part.length; }
    return Buffer.concat(parts);
  }
  override async readAll(): Promise<Buffer> { return this.read(this.buffered.length || 65536); }
  override write(data: Buffer) {
    if (this.ended || !this.activeSocket) throw new Error("Telegram ulanishi yopildi.");
    this.activeSocket.send(new Uint8Array(data));
  }
  override async close() {
    this.ended = true;
    this.activeSocket?.close(); this.wake?.(); this.wake = undefined;
  }
}