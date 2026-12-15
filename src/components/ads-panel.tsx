import { useEffect, useState } from "react";
import { useServerFn } from "@tanstack/react-start";
import { Coins, Eye, Megaphone, RotateCcw, Save, TrendingUp, TriangleAlert, UserMinus, Users, Wallet } from "lucide-react";
import { Button } from "@/components/ui/button";
import { adsState, saveAds } from "@/lib/ads.functions";

const when = (at: number | null) => at ? new Date(at).toLocaleString("uz-UZ", { timeZone: "Asia/Tashkent", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
const fmt = (v: number, d = 0) => v.toLocaleString("en-US", { maximumFractionDigits: d });

export function AdsPanel() {
  const load = useServerFn(adsState), save = useServerFn(saveAds);
  const [state, setState] = useState<Awaited<ReturnType<typeof adsState>> | null>(null);
  const [spent, setSpent] = useState("0");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  async function refresh() {
    const next = await load();
    setState(next);
    setSpent(String(next.config.spentTon));
  }
  useEffect(() => { refresh().catch(() => setMessage("Reklama ma’lumotlari olinmadi.")); }, []);
  async function act(restart: boolean) {
    const x = Number(spent.replace(",", "."));
    if (!restart && !(Number.isFinite(x) && x >= 0)) { setMessage("Sarflangan TON miqdorini raqam bilan kiriting."); return; }
    setBusy(true);
    setMessage("");
    try { setMessage(await save({ data: { spentTon: restart ? 0 : x, restart } })); await refresh(); }
    catch (e) { setMessage(e instanceof Error ? e.message : "Amal bajarilmadi."); }
    finally { setBusy(false); }
  }
  const s = state?.stats, c = state?.cabinet;
  const cards = [
    { title: "Jami a’zolar", value: state ? (state.members === null ? "—" : fmt(state.members)) : "…", foot: state ? `@${state.channel}` : "", icon: Users },
    { title: "So‘nggi 1 soat", value: s ? `+${s.hour}` : "…", foot: s ? `Chiqib ketgan: −${s.hourLeft}` : "", icon: TrendingUp },
    { title: "Bugun jami", value: s ? `+${s.today}` : "…", foot: s ? `O‘rtacha ${fmt(s.perHour, 1)}/soat` : "", icon: Megaphone },
    { title: "Bugun chiqib ketgan", value: s ? `−${s.todayLeft}` : "…", foot: s ? `Oxirgi kirish: ${when(s.lastJoin)}` : "", icon: UserMinus },
  ];
  return <>
    <div className="notice"><TriangleAlert /><span>Faqat rasmiy Telegram Ads ishlaydi. Eski SMM xizmatlari (Soc-proof, 1xpanel, smmmain, SMMFollows, Telekart), RichAds va AdsGram butunlay o‘chirilgan.</span></div>
    <section className="section">
      <div className="section-head">
        <h2><Megaphone />Telegram Ads trafigi</h2>
        <small>{state ? `Hisob davri: ${when(state.config.since)} dan` : "Yuklanmoqda"}</small>
      </div>
      {state?.botAdmin === false && <div className="notice mb-3"><TriangleAlert /><span>Bot @{state.channel} kanalida admin emas — kirgan va chiqqanlar sanalmaydi. Botni kanalga admin qiling.</span></div>}
      {state?.stalled && state.botAdmin !== false && <div className="notice mb-3"><TriangleAlert /><span>2 soatdan beri yangi obunachi kirmadi. CPM stavkani +0.1 TON ga oshiring.</span></div>}
      <div className="metrics">
        {cards.map((m) => <div key={m.title} className="metric">
          <div className="metric-top"><span>{m.title}</span><m.icon /></div>
          <strong>{m.value}</strong>
          <div className="metric-foot">{m.foot}</div>
        </div>)}
      </div>
    </section>
    <div className="divider" />
    <section className="section">
      <div className="section-head"><h2><Wallet />Telegram Ads kabineti</h2><small>ads.telegram.org dan avtomatik o‘qiladi</small></div>
      {state && !state.cabinet && <div className="notice mb-3"><TriangleAlert /><span>Kabinet javob bermadi — pastdagi qo‘lda kiritilgan sarf ishlatiladi.</span></div>}
      {state?.cabinet && state.cabinet.activeAds === 0 && <div className="notice mb-3"><TriangleAlert /><span>Bu kabinetda faol e’lon yo‘q.</span></div>}
      <div className="metrics">
        {[
          { title: "Balans", value: c ? `${fmt(c.budget, 2)} TON` : "—", foot: c ? `Faol e’lonlar: ${c.activeAds}` : "", icon: Wallet },
          { title: "Ko‘rishlar", value: c ? fmt(c.views) : "—", foot: "Faol e’lonlar jami", icon: Eye },
          { title: "Sarflangan", value: c ? `${fmt(c.spent, 2)} TON` : "—", foot: "Hisob davrida", icon: Coins },
          { title: "CPA", value: state?.cabinetCpa == null ? "—" : `${fmt(state.cabinetCpa, 3)} TON`, foot: c ? `Yangi obunachilar: ${fmt(c.joins > 0 ? c.joins : s?.live ?? 0)}` : "", icon: TrendingUp },
        ].map((m) => <div key={m.title} className="metric">
          <div className="metric-top"><span>{m.title}</span><m.icon /></div>
          <strong>{state ? m.value : "…"}</strong>
          <div className="metric-foot">{m.foot}</div>
        </div>)}
      </div>
    </section>
    <div className="divider" />
    <section className="section">
      <div className="section-head"><h2><Coins />Qo‘lda xarajat va 1 ta obunachi narxi</h2><small>Sarflangan TON ÷ shu davrda kirib, kanalda qolgan obunachilar</small></div>
      <div className="fields">
        <label className="field">Sarflangan TON
          <input inputMode="decimal" value={spent} onChange={(e) => setSpent(e.target.value)} />
        </label>
        <div className="field">Davrdagi tirik obunachilar
          <strong className="text-lg">{s ? fmt(s.live) : "…"}</strong>
        </div>
        <div className="field">1 ta obunachi narxi
          <strong className="text-lg">{state ? (state.tonPerSub === null ? "—" : `${fmt(state.tonPerSub, 3)} TON`) : "…"}</strong>
        </div>
      </div>
      <p className="mt-2 text-xs text-muted-foreground">Telegram Ads kabinetidagi sarfni o‘zingiz kiritasiz. Telegram botga obunachi reklamadan kelganini aytmaydi, shuning uchun kanalga kirgan barcha yangi obunachilar sanaladi.</p>
      <div className="form-actions mt-3">
        <Button variant="outline" disabled={busy} onClick={() => act(true)}><RotateCcw />Yangi hisob davri</Button>
        <Button disabled={busy} onClick={() => act(false)}><Save />Saqlash</Button>
      </div>
      {message && <p className="mt-3 text-sm" role="status">{message}</p>}
    </section>
  </>;
}
