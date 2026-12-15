import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";

export function sealTelegramValue(value: unknown, secret: string, purpose: string) {
  if (secret.length < 32) throw new Error("Sessiya himoyasi sozlanmagan.");
  const key = createHash("sha256").update(secret).digest();
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", key, iv);
  cipher.setAAD(Buffer.from(purpose));
  const data = Buffer.concat([cipher.update(JSON.stringify(value), "utf8"), cipher.final()]);
  return ["v1", iv.toString("base64"), cipher.getAuthTag().toString("base64"), data.toString("base64")].join(".");
}
export function openTelegramValue(value: string, secret: string, purpose: string): unknown {
  const [version, iv, tag, data] = value.split(".");
  if (version !== "v1" || !iv || !tag || !data || secret.length < 32) throw new Error("Sessiya himoyasi tekshirilmadi.");
  const decipher = createDecipheriv("aes-256-gcm", createHash("sha256").update(secret).digest(), Buffer.from(iv, "base64"));
  decipher.setAAD(Buffer.from(purpose));
  decipher.setAuthTag(Buffer.from(tag, "base64"));
  return JSON.parse(Buffer.concat([decipher.update(Buffer.from(data, "base64")), decipher.final()]).toString("utf8"));
}