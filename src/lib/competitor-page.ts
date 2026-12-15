/** Parse only Telegram's public membership block, never online counts or profile text. */
export function parsePublicMemberCount(html: string): number | null {
  const extra = html.match(/<div\b[^>]*class=["'][^"']*\btgme_page_extra\b[^"']*["'][^>]*>([\s\S]*?)<\/div>/i)?.[1];
  if (!extra) return null;
  const text = extra.replace(/<[^>]*>/g, " ").replace(/&(?:nbsp|#160|#x[aA]0);/g, " ");
  const match = text.match(/([\d][\d\s\u00a0\u202f,]*)\s+(?:members|subscribers)\b/i);
  if (!match?.[1]) return null;
  const count = Number(match[1].replace(/[\s\u00a0\u202f,]/g, ""));
  return Number.isSafeInteger(count) && count > 0 ? count : null;
}

/** Read-only, bounded public fetch. Missing membership stays unknown, not zero. */
export async function readPublicCompetitorCount(username: string, request: typeof fetch = fetch): Promise<number | null> {
  if (!/^[a-zA-Z0-9_]{5,32}$/.test(username)) return null;
  try {
    const response = await request(`https://t.me/${username}`, {
      signal: AbortSignal.timeout(2500), redirect: "manual",
    });
    if (!response.ok) return null;
    return parsePublicMemberCount(await response.text());
  } catch {
    return null;
  }
}