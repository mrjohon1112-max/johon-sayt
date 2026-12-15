import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { useServerFn } from "@tanstack/react-start";
import { Check, RefreshCw, Search, Unplug } from "lucide-react";
import { Button } from "@/components/ui/button";
import { searchConnectionState, scanGlobalSearch } from "@/lib/search-radar.functions";

export function SearchRadarPanel({ onUpdated }: { onUpdated: () => Promise<void> }) {
  const getConnection = useServerFn(searchConnectionState);
  const scan = useServerFn(scanGlobalSearch);
  const [state, setState] = useState<Awaited<ReturnType<typeof searchConnectionState>> | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  async function update(runScan = false) {
    setBusy(true);
    setMessage("");
    try {
      if (runScan) setMessage((await scan()).message);
      setState(await getConnection());
      await onUpdated();
    } catch (e) { setMessage(e instanceof Error ? e.message : "Qidiruv tekshirilmadi."); }
    finally { setBusy(false); }
  }
  const credentials = state ? [
    { label: "API ID", ready: state.apiIdConfigured },
    { label: "API Hash", ready: state.apiHashConfigured },
    { label: "Akkaunt sessiyasi", ready: state.sessionConfigured },
    { label: "Ichki qidiruv", ready: state.internalConfigured },
  ] : [];
  return <section className="section">
    <div className="section-head">
      <h2><Search />Akkaunt qidiruvi · Top-10</h2>
      <Button variant="ghost" size="sm" disabled={busy} onClick={() => update()} aria-label="Qidiruv ulanishini tekshirish" title="Ulanishni tekshirish"><RefreshCw /></Button>
    </div>
    <div className="flex flex-wrap gap-4 py-3">
      {credentials.map((c) => <span className="flex items-center gap-1 text-xs text-muted-foreground" key={c.label}>{c.ready ? <Check size={14} /> : <Unplug size={14} />}{c.label}: {c.ready ? "saqlangan" : "ulanmagan"}</span>)}
      {!state && <span className="text-xs text-muted-foreground">Ulanish holati tekshirilmagan</span>}
    </div>
    <div className="flex flex-wrap gap-2">
      <Button asChild variant="outline"><Link to="/telegram-account">Telegram akkauntni ulash</Link></Button>
      <Button disabled={busy || (state !== null && !state.sessionConfigured)} onClick={() => update(true)}><Search />Qidiruvni tekshirish</Button>
    </div>
    {message && <p role="status" className="mt-3 text-sm text-muted-foreground">{message}</p>}
    {state?.snapshot ? <>
      <p className="mt-4 text-xs text-muted-foreground">Akkaunt kuzatuvi · {new Date(state.snapshot.observedAt).toLocaleString("uz-UZ", { timeZone: "Asia/Tashkent" })}</p>
      {state.snapshot.lists.map((list) => <div key={list.keyword} className="mt-4 table-wrap"><table className="data-table"><thead><tr><th>{list.keyword.toUpperCase()}</th><th>OCHIQ KANAL / GURUH</th></tr></thead><tbody>
        {list.rows.length ? list.rows.map((r, i) => <tr key={r.username}><td>#{i + 1}</td><td><a href={`https://t.me/${r.username}`} target="_blank" rel="noopener noreferrer">@{r.username}</a></td></tr>) : <tr><td colSpan={2}>Kuzatilgan natija yo‘q</td></tr>}
      </tbody></table></div>)}
    </> : <div className="empty mt-4">Akkauntdan qidiruv natijasi kelmagan</div>}
  </section>;
}