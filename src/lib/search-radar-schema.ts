import { z } from "zod";
import { SEARCH_WORDS } from "./top-one";

export const searchSnapshotSchema = z.object({
  observedAt: z.string().datetime(),
  lists: z.array(z.object({
    keyword: z.enum(SEARCH_WORDS),
    rows: z.array(z.object({
      username: z.string().regex(/^[A-Za-z0-9_]{5,32}$/),
      title: z.string().max(200),
    })).max(10).refine((rows) => new Set(rows.map((r) => r.username.toLowerCase())).size === rows.length),
  })).length(3).refine((lists) => new Set(lists.map((l) => l.keyword)).size === 3),
});

export function validRunnerUrl(value: string) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password && !url.search && !url.hash && !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  } catch { return false; }
}