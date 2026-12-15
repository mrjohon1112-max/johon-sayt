import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ECONOMY_MODES, economyLabels, economyMode } from "@/lib/economy-mode";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useServerFn } from "@tanstack/react-start";
import {
  Activity,
  ArrowDownToLine,
  ArrowRight,
  Bell,
  ChartNoAxesCombined,
  ChevronRight,
  CircleHelp,
  ClipboardList,
  Clock3,
  ExternalLink,
  Eye,
  LayoutDashboard,
  LogOut,
  Play,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  Trash2,
  Users,
  Wallet,
  Zap,
  LockKeyhole,
  Send,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { supabase } from "@/integrations/supabase/client";
import {
  addDemoOrder,
  dashboardState,
  providerAction,
  recordRank,
  removeDemoOrder,
  runSimulation,
  searchDiagnostic,
  saveDashboard,
  conveyorState,
  saveConveyor,
  drainTkBacklog,
} from "@/lib/dashboard.functions";
import { PROVIDERS, providerLabels, providerEndpoints, type DashboardProvider } from "@/lib/dashboard-providers";
import { initialSettings, priceCents, services, type Settings } from "@/lib/dashboard-domain";
import { SearchRadarPanel } from "@/components/search-radar-panel";
import { AdsPanel } from "@/components/ads-panel";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "Johon Sayt · Telegram Ads boshqaruv paneli" },
      {
        name: "description",
        content:
          "Shaxsiy Telegram Ads markazi: kanalga kirgan tirik obunachilar, sarflangan TON va 1 ta obunachi narxi.",
      },
      { property: "og:title", content: "Johon Sayt · Telegram Ads boshqaruv paneli" },
      {
        property: "og:description",
        content: "Telegram Ads trafigi va obunachi narxi uchun shaxsiy boshqaruv markazi.",
      },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary_large_image" },
    ],
  }),
  component: Dashboard,
});
type Event = { id: string; kind: string; created_at: string; payload: unknown };
type Payload = {
  channel?: unknown;
  provider?: unknown;
  amount?: unknown;
  currency?: unknown;
  service_name?: unknown;
  link?: unknown;
  quantity?: unknown;
  cents?: unknown;
  keyword?: unknown;
  rank?: unknown;
  order_id?: unknown;
  status?: unknown;
  post_id?: unknown;
  display?: unknown;
  message?: unknown;
};
type CatalogRow = {
  id: string;
  name: string;
  category: string;
  rate: string;
  min: string;
  max: string;
  type: string;
};
const p = (e: Event) => e.payload as Payload;
const fmt = (n: unknown) => (typeof n === "number" ? n.toLocaleString("en-US") : "—");
const date = (v: string) =>
  new Date(v).toLocaleString("uz-UZ", {
    timeZone: "Asia/Tashkent",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
const toTashkentInput = (iso: string) => {
  if (!iso) return "";
  const value = new Date(iso);
  if (!Number.isFinite(value.getTime())) return "";
  return new Date(value.getTime() + 5 * 3600000).toISOString().slice(0, 16);
};
const fromTashkentInput = (value: string) => {
  if (!value) return "";
  const parsed = new Date(`${value}:00+05:00`);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : "";
};
const nav = [
  { name: "Boshqaruv paneli", icon: LayoutDashboard },
  { name: "Buyurtmalar", icon: ClipboardList },
  { name: "Xizmatlar katalogi", icon: Search },
  { name: "Kanal kuzatuvi", icon: ChartNoAxesCombined },
  { name: "Anti-Attack Qalqon", icon: ShieldCheck },
  { name: "Faoliyat jurnali", icon: Activity },
];
function Field({
  label,
  children,
  full = false,
}: {
  label: string;
  children: ReactNode;
  full?: boolean;
}) {
  return (
    <label className={`field ${full ? "full-field" : ""}`}>
      {label}
      {children}
    </label>
  );
}
function Heading({
  icon: Icon,
  title,
  aside,
}: {
  icon: typeof Zap;
  title: string;
  aside?: ReactNode;
}) {
  return (
    <div className="section-head">
      <h2>
        <Icon />
        {title}
      </h2>
      {aside}
    </div>
  );
}
function Dashboard() {
  const navigate = useNavigate();
  const authPanelRef = useRef<HTMLDivElement>(null);
  const [telegramPending, setTelegramPending] = useState(false);
  const [view, setView] = useState(0),
    [settings, setSettings] = useState<Settings>(initialSettings),
    [events, setEvents] = useState<Event[]>([]),
    [email, setEmail] = useState(""),
    [password, setPassword] = useState(""),
    [sessionEmail, setSessionEmail] = useState(""),
    [admin, setAdmin] = useState(false),
    [authOpen, setAuthOpen] = useState(true),
    [authMode, setAuthMode] = useState<"login" | "signup" | "reset" | "password">("signup"),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState(""),
    [service, setService] = useState("members"),
    [quantity, setQuantity] = useState(1000),
    [link, setLink] = useState(""),
    [rankWord, setRankWord] = useState(""),
    [rank, setRank] = useState(""),
    [provider, setProvider] = useState<DashboardProvider>("telekart"),
    [orderId, setOrderId] = useState(""),
    [catalogProvider, setCatalogProvider] = useState<DashboardProvider>("telekart"),
    [catalog, setCatalog] = useState<CatalogRow[]>([]),
    [query, setQuery] = useState(""),
    [page, setPage] = useState(0),
    [conveyor, setConveyor] = useState<Awaited<ReturnType<typeof conveyorState>> | null>(null),
    [conveyorLink, setConveyorLink] = useState(""),
    [conveyorPost1, setConveyorPost1] = useState(""),
    [conveyorPost2, setConveyorPost2] = useState(""),
    [conveyorStart, setConveyorStart] = useState("");
  const getState = useServerFn(dashboardState),
    save = useServerFn(saveDashboard),
    add = useServerFn(addDemoOrder),
    remove = useServerFn(removeDemoOrder),
    saveRank = useServerFn(recordRank),
    simulate = useServerFn(runSimulation),
    diag = useServerFn(searchDiagnostic),
    api = useServerFn(providerAction),
    getConveyor = useServerFn(conveyorState),
    putConveyor = useServerFn(saveConveyor),
    drain = useServerFn(drainTkBacklog);
  async function reload() {
    const {
      data: { user },
    } = await supabase.auth.getUser();
    setSessionEmail(user?.email ?? "");
    if (!user) {
      setAdmin(false);
      setEvents([]);
      return;
    }
    const data = await getState();
    setAdmin(data.admin);
    if (data.settings) setSettings(data.settings);
    setEvents(data.events);
    if (data.admin) {
      const c = await getConveyor();
      setConveyor(c);
      setConveyorLink((v) => v || c.link);
      setConveyorPost1((v) => v || c.postLink1);
      setConveyorPost2((v) => v || c.postLink2);
      setConveyorStart((v) => v || toTashkentInput(c.startAt));
    }
  }
  useEffect(() => {
    reload().catch(() => {});
    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((event) => {
      if (event === "PASSWORD_RECOVERY") {
        setAuthMode("password");
        setAuthOpen(true);
      }
      if (["SIGNED_IN", "SIGNED_OUT", "USER_UPDATED"].includes(event)) reload().catch(() => {});
    });
    return () => subscription.unsubscribe();
  }, []);
  useEffect(() => {
    if (!admin) return;
    const timer = setInterval(() => reload().catch(() => {}), 30000);
    return () => clearInterval(timer);
  }, [admin]);
  useEffect(() => {
    if (!telegramPending) return;
    if (admin) {
      setTelegramPending(false);
      void navigate({ to: "/telegram-account" });
      return;
    }
    if (authOpen && authMode === "login") {
      authPanelRef.current?.scrollIntoView({ block: "start", behavior: "instant" });
      authPanelRef.current?.querySelector<HTMLInputElement>('input[type="email"]')?.focus({ preventScroll: true });
    }
  }, [telegramPending, admin, authOpen, authMode, navigate]);
  async function act(fn: () => Promise<unknown>, fallback = "Amal bajarildi.") {
    setBusy(true);
    setMessage("");
    try {
      const result = await fn();
      setMessage(
        typeof result === "string"
          ? result
          : result && typeof result === "object" && "message" in result
            ? String(result.message)
            : fallback,
      );
      await reload();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "Amal bajarilmadi.");
    } finally {
      setBusy(false);
    }
  }
  function check() {
    if (!sessionEmail) {
      setAuthOpen(true);
      setMessage("Amalni bajarish uchun hisobingizga kiring.");
      return false;
    }
    if (!admin) {
      setMessage("Admin huquqi hali berilmagan.");
      return false;
    }
    return true;
  }
  function change<K extends keyof Settings>(key: K, value: Settings[K]) {
    setSettings((s) => ({ ...s, [key]: value }));
  }
  function persistConveyor(overrides: { enabled?: boolean; startAt?: string } = {}) {
    if (!check()) return;
    const enabled = overrides.enabled ?? conveyor?.enabled ?? false;
    const live = conveyor?.live ?? false;
    const startAt = overrides.startAt ?? fromTashkentInput(conveyorStart);
    if (
      enabled &&
      live &&
      !startAt &&
      !window.confirm("Keyingi soatlik tekshiruvda haqiqiy pul sarflanadi. Hozir ishga tushirasizmi?")
    )
      return;
    act(() =>
      putConveyor({
        data: {
          enabled,
          live,
          rampEnabled: conveyor?.rampEnabled ?? true,
          autoPosts: conveyor?.autoPosts ?? true,
          monopoly: conveyor?.monopoly ?? false,
          mode: conveyor?.mode ?? "off",
          backupPostText: conveyor?.backupPostText,
          link: conveyorLink.trim(),
          postLink1: conveyorPost1.trim(),
          postLink2: conveyorPost2.trim(),
          startAt,
        },
      }),
    );
  }
  async function login() {
    setBusy(true);
    try {
      let error;
      if (authMode === "signup") {
        ({ error } = await supabase.auth.signUp({
          email,
          password,
          options: { emailRedirectTo: window.location.origin },
        }));
        if (!error) setMessage("Emailingizga tasdiqlash havolasi yuborildi.");
      } else if (authMode === "reset") {
        ({ error } = await supabase.auth.resetPasswordForEmail(email, {
          redirectTo: window.location.origin,
        }));
        if (!error) setMessage("Parolni tiklash havolasi emailingizga yuborildi.");
      } else if (authMode === "password") {
        ({ error } = await supabase.auth.updateUser({ password }));
        if (!error) {
          setAuthOpen(false);
          setMessage("Yangi parol saqlandi.");
        }
      } else {
        ({ error } = await supabase.auth.signInWithPassword({ email, password }));
        if (!error) {
          setAuthOpen(false);
          setMessage("Hisobga kirdingiz.");
        }
      }
      if (error) throw error;
      await reload();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "Kirish amalga oshmadi.");
    } finally {
      setBusy(false);
    }
  }
  const orders = events.filter((e) => e.kind === "demo_order"),
    logs = events.filter((e) => e.kind === "log"),
    ranks = events.filter((e) => e.kind === "rank" && p(e).channel === settings.channel),
    posts = events.filter((e) => e.kind === "post_view" && p(e).channel === settings.channel),
    providerOrders = events.filter((e) => e.kind === "provider_order");
  const latestBalance = (name: string) =>
    events.find((e) => e.kind === "balance" && p(e).provider === name);
  const currentService = services.find((s) => s.id === service);
  const SettingsSection = (
    <section className="section">
      <Heading
        icon={Settings2}
        title="Avtopilot sozlamalari"
        aside={<span className="mode">DEMO REJIMI</span>}
      />
      <div className="fields">
        <Field label="Kanal username’i">
          <input
            value={settings.channel}
            placeholder="@kanal_username"
            onChange={(e) => change("channel", e.target.value)}
          />
        </Field>
        <Field label="Kalit so‘zlar">
          <input
            value={settings.keyword}
            placeholder="Kalit so‘zlarni kiriting"
            maxLength={120}
            onChange={(e) => change("keyword", e.target.value)}
          />
        </Field>
        {(
          [
            { key: "max_cap", label: "Kunlik maksimal limit" },
            { key: "multiplier", label: "Kuchaytirish koeffitsiyenti" },
            { key: "min_subscribers", label: "Minimal obunachilar soni" },
            { key: "current_subscribers", label: "Joriy obunachilar soni" },
          ] as const
        ).map((f) => (
          <Field key={f.key} label={f.label}>
            <input
              type="number"
              min={f.key === "multiplier" ? 1 : 0}
              step={f.key === "multiplier" ? 0.01 : 1}
              value={settings[f.key]}
              onChange={(e) => change(f.key, Number(e.target.value))}
            />
          </Field>
        ))}
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          <Zap size={15} className="text-primary" />
          24/7 demo avtopilot{" "}
          <span className="text-muted-foreground">{settings.enabled ? "Yoqilgan" : "O‘chiq"}</span>
        </span>
        <Switch
          aria-label="24/7 demo avtopilot"
          checked={settings.enabled}
          onCheckedChange={(v) => change("enabled", v)}
        />
      </div>
      <div className="form-actions">
        <Button
          disabled={busy}
          onClick={() => {
            if (check()) act(() => save({ data: settings }));
          }}
        >
          <ArrowDownToLine />
          Sozlamalarni saqlash
        </Button>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => {
            if (check()) act(() => simulate(), "Demo tekshiruv yakunlandi.");
          }}
        >
          <Play />
          Demo tekshiruv
        </Button>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => act(() => diag(), "Diagnostika Telegram botga yuborildi.")}
        >
          <Play />
          Diagnostika o'tkazish
        </Button>
      </div>
    </section>
  );
  const Balances = (
    <section className="section">
      <Heading
        icon={Wallet}
        title="Provayder balanslari"
        aside={
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => {
              if (check())
                act(async () => {
                  const results = await Promise.allSettled(PROVIDERS.map((provider) => api({ data: { action: "balance", provider } })));
                  return results.map((r, i) => `${providerLabels[PROVIDERS[i] ?? "telekart"]}: ${r.status === "fulfilled" ? r.value.message : "tekshirilmadi"}`).join(" · ");
                });
            }}
          >
            <RefreshCw />
            Balansni tekshirish
          </Button>
        }
      />
      {PROVIDERS.map((name) => {
        const b = latestBalance(name);
        return (
          <div className="provider-row" key={name}>
            <div className="provider-title">
              <span className="provider-name">
                <span className="provider-symbol">{providerLabels[name].slice(0, 1)}</span>
                {providerLabels[name]}
              </span>
              <span className="text-muted-foreground text-[10px]">
                {b ? "Tekshirildi" : "Ulanmagan"}
              </span>
            </div>
            <div className="provider-balance">
              {b ? `${Number(p(b).amount).toFixed(2)} ${p(b).currency}` : "— —"}
            </div>
            <p className="provider-caption">
              {b ? `Oxirgi tekshiruv: ${date(b.created_at)}` : "Balans hali tekshirilmagan"}
            </p>
            <div className="form-actions">
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => {
                  if (check()) act(() => api({ data: { action: "balance", provider: name } }));
                }}
              >
                <RefreshCw />
                Balansni yangilash
              </Button>
              <Button asChild variant="outline" size="sm">
                <a
                  href={providerEndpoints[name].replace("/api/v2", "/addfunds")}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <ExternalLink />
                  {name === "telekart" ? "Balansni to‘ldirish" : `${providerLabels[name]} hisobini ochish`}
                </a>
              </Button>
            </div>
          </div>
        );
      })}
      <div className="notice">
        <CircleHelp />
        <span>
          API kalitlari xavfsiz saqlanadi. Balans va mavjud buyurtmalar provayderdan olinadi.
        </span>
      </div>
    </section>
  );
  const Orders = (
    <section className="section">
      <Heading
        icon={ClipboardList}
        title="Demo buyurtmalar"
        aside={<span className="mode">DEMO</span>}
      />
      <form
        className="demo-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (check())
            act(() => add({ data: { service, quantity, link } }), "Demo buyurtma saqlandi.");
        }}
      >
        <Field label="Xizmat turi">
          <select value={service} onChange={(e) => setService(e.target.value)}>
            {services.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Miqdori">
          <input
            type="number"
            min={1}
            max={1000000}
            value={quantity}
            onChange={(e) => setQuantity(Number(e.target.value))}
            required
          />
        </Field>
        <Field label="Kanal yoki post havolasi">
          <input
            type="url"
            placeholder="https://t.me/kanal"
            value={link}
            onChange={(e) => setLink(e.target.value)}
            required
          />
        </Field>
        <Button disabled={busy} type="submit">
          <Plus />
          Saqlash
        </Button>
      </form>
      <div className="demo-price">
        Jami demo narx{" "}
        <strong>${(priceCents(quantity, currentService?.rate ?? 0) / 100).toFixed(2)}</strong>
        <span className="ml-4">Haqiqiy buyurtma yuborilmaydi</span>
      </div>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>BUYURTMA</th>
              <th>XIZMAT</th>
              <th>HAVOLA</th>
              <th>MIQDOR</th>
              <th>NARX</th>
              <th>HOLAT</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {orders.map((e) => (
              <tr key={e.id}>
                <td className="text-muted-foreground">{date(e.created_at)}</td>
                <td>{String(p(e).service_name)}</td>
                <td>
                  <a
                    className="text-info"
                    href={String(p(e).link)}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {String(p(e).link).replace("https://", "")}
                  </a>
                </td>
                <td>{fmt(p(e).quantity)}</td>
                <td>${(Number(p(e).cents) / 100).toFixed(2)}</td>
                <td>
                  <span className="mode">DEMO</span>
                </td>
                <td>
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="Buyurtmani o‘chirish"
                    disabled={busy}
                    onClick={() => act(() => remove({ data: { id: e.id } }))}
                  >
                    <Trash2 />
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!orders.length && (
          <div className="empty">
            <ClipboardList />
            Hozircha buyurtmalar yo‘q
          </div>
        )}
      </div>
    </section>
  );
  const Catalog = (
    <section className="section">
      <Heading
        icon={Search}
        title={`${catalogProvider === "telekart" ? "Telekart" : "Soc-proof"} xizmatlari katalogi`}
      />
      <div className="form-actions mb-5">
        <Field label="Katalog provayderi">
          <select
            value={catalogProvider}
            onChange={(e) => {
              setCatalogProvider(e.target.value === "soc-proof" ? "soc-proof" : "telekart");
              setCatalog([]);
              setPage(0);
            }}
            disabled={busy}
          >
            {PROVIDERS.map((p) => <option key={p} value={p}>{providerLabels[p]}</option>)}
          </select>
        </Field>
        <input
          className="search-input max-w-sm"
          placeholder="Nomi, toifasi yoki ID bo‘yicha qidirish"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setPage(0);
          }}
        />
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => {
            if (check())
              act(async () => {
                const r = await api({ data: { action: "services", provider: catalogProvider } });
                setCatalog("services" in r ? (r.services ?? []) : []);
                setPage(0);
                return r.message;
              });
          }}
        >
          <RefreshCw />
          Katalogni yangilash
        </Button>
      </div>
      <div className="quick-categories">
        {["Barchasi", "Obunachilar", "Premium", "Search Click"].map((s, i) => (
          <Button
            key={s}
            size="sm"
            variant="secondary"
            onClick={() => {
              setQuery(["", "member", "premium", "click"][i] ?? "");
              setPage(0);
            }}
          >
            {s}
          </Button>
        ))}
      </div>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>XIZMAT</th>
              <th>TOIFA</th>
              <th>1 000 TA NARXI</th>
              <th>MIN</th>
              <th>MAX</th>
            </tr>
          </thead>
          <tbody>
            {catalog
              .filter((r) => Object.values(r).join(" ").toLowerCase().includes(query.toLowerCase()))
              .slice(page * 20, (page + 1) * 20)
              .map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td>
                  <td>{r.name}</td>
                  <td>{r.category}</td>
                  <td>{r.rate}</td>
                  <td>{r.min}</td>
                  <td>{r.max}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {!catalog.length ? (
        <div className="empty">
          <Search />
          {catalogProvider === "telekart" ? "Telekart" : "Soc-proof"} katalogi hali tekshirilmagan
        </div>
      ) : (
        <div className="form-actions mt-4">
          <Button
            size="sm"
            variant="outline"
            disabled={!page}
            onClick={() => setPage((v) => v - 1)}
          >
            Oldingi
          </Button>
          <span className="text-xs text-muted-foreground">{page + 1}-sahifa</span>
          <Button
            size="sm"
            variant="outline"
            disabled={
              (page + 1) * 20 >=
              catalog.filter((r) =>
                Object.values(r).join(" ").toLowerCase().includes(query.toLowerCase()),
              ).length
            }
            onClick={() => setPage((v) => v + 1)}
          >
            Keyingi
          </Button>
        </div>
      )}
    </section>
  );
  const Monitor = (
    <section className="section">
      <Heading icon={ChartNoAxesCombined} title="Telegram qidiruvida o‘rinlar" />
      <form
        className="fields"
        onSubmit={(e) => {
          e.preventDefault();
          if (check())
            act(() => saveRank({ data: { keyword: rankWord, rank: rank ? Number(rank) : null } }));
        }}
      >
        <Field label="Kalit so‘z">
          <select value={rankWord} onChange={(e) => setRankWord(e.target.value)} required>
            <option value="">Kalit so‘zni tanlang</option>
            {settings.keyword
              .split(",")
              .map((w) => w.trim())
              .filter(Boolean)
              .map((w) => (
                <option key={w}>{w}</option>
              ))}
          </select>
        </Field>
        <Field label="Qidiruvdagi o‘rin">
          <input
            type="number"
            min={1}
            max={10000}
            placeholder="Topilmadi"
            value={rank}
            onChange={(e) => setRank(e.target.value)}
          />
        </Field>
        <div>
          <Button disabled={busy}>
            <Plus />
            O‘rinni saqlash
          </Button>
        </div>
      </form>
      <div className="mt-6">
        {ranks.length ? (
          ranks.slice(0, 15).map((e) => (
            <div key={e.id} className="log-line">
              <time>{date(e.created_at)}</time>
              <span>
                {String(p(e).keyword)}{" "}
                <strong className="text-primary">
                  {p(e).rank ? `${p(e).rank}-o‘rin` : "Topilmadi"}
                </strong>
              </span>
            </div>
          ))
        ) : (
          <div className="empty">Hozircha o‘rinlar qayd etilmagan</div>
        )}
      </div>
      <div className="divider mt-6" />
      <Heading icon={ClipboardList} title="Mavjud buyurtma holati" />
      <div className="fields">
        <Field label="Provayder">
          <select value={provider} onChange={(e) => setProvider(e.target.value as typeof provider)}>
            {PROVIDERS.map((p) => <option key={p} value={p}>{providerLabels[p]}</option>)}
          </select>
        </Field>
        <Field label="Buyurtma ID’si">
          <input
            value={orderId}
            onChange={(e) => setOrderId(e.target.value)}
            inputMode="numeric"
            placeholder="Buyurtma raqami"
          />
        </Field>
      </div>
      <Button
        className="mt-4"
        variant="outline"
        disabled={busy}
        onClick={() => {
          if (check()) act(() => api({ data: { action: "status", provider, order_id: orderId } }));
        }}
      >
        <RefreshCw />
        Holatni tekshirish
      </Button>
      {providerOrders.slice(0, 10).map((e) => (
        <div key={e.id} className="log-line">
          <time>{date(e.created_at)}</time>
          <span>
            {String(p(e).provider)} #{String(p(e).order_id)} · {String(p(e).status)}
          </span>
        </div>
      ))}
    </section>
  );
  const conveyorScheduled = Boolean(
    conveyor?.enabled && conveyor.startAt && Date.parse(conveyor.startAt) > Date.now(),
  );
  const Conveyor = (
    <section className="section">
      <Heading
        icon={Zap}
        title="24/7 Avto-konveyer"
        aside={
          <span className="mode">
            {!conveyor?.enabled
              ? "TO‘XTATILGAN"
              : conveyorScheduled
                ? `REJADA · ${date(conveyor?.startAt ?? "")}`
                : `${conveyor?.live ? "LIVE" : "DEMO"} · ${conveyor?.day ?? 1}-KUN`}
          </span>
        }
      />
      <div className="notice">
        <Zap />
        <span>
          {conveyor?.live
            ? "LIVE API: belgilangan vaqtdan keyin har soatda haqiqiy buyurtma yuboriladi."
            : "DEMO: hisob-kitob ko‘rsatiladi, haqiqiy buyurtma yuborilmaydi."}
        </span>
      </div>
      <div className="fields mt-4">
        <Field label="Kanal havolasi" full>
          <input
            value={conveyorLink}
            placeholder="https://t.me/kanal"
            onChange={(e) => setConveyorLink(e.target.value)}
          />
        </Field>
        <Field label="1-post havolasi · 751 / 752 / 8312" full>
          <input
            value={conveyorPost1}
            placeholder="https://t.me/kanal/2"
            onChange={(e) => setConveyorPost1(e.target.value)}
          />
        </Field>
        <Field label="2-post havolasi · 751 / 752 / 8312" full>
          <input
            value={conveyorPost2}
            placeholder="https://t.me/kanal/3"
            onChange={(e) => setConveyorPost2(e.target.value)}
          />
        </Field>
        <Field label="Boshlanish vaqti · Toshkent" full>
          <input
            type="datetime-local"
            value={conveyorStart}
            onChange={(e) => setConveyorStart(e.target.value)}
          />
        </Field>
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          24/7 Avtopilotni yoqish{" "}
          <span className="text-muted-foreground">{conveyor?.enabled ? "Yoqilgan" : "O‘chiq"}</span>
        </span>
        <Switch
          aria-label="24/7 Avtopilotni yoqish"
          checked={conveyor?.enabled ?? false}
          onCheckedChange={(v) => setConveyor((c) => (c ? { ...c, enabled: v } : c))}
        />
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          LIVE API rejimi{" "}
          <span className="text-muted-foreground">{conveyor?.live ? "Yoqilgan" : "Demo"}</span>
        </span>
        <Switch
          aria-label="LIVE API rejimi"
          checked={conveyor?.live ?? false}
          onCheckedChange={(v) => setConveyor((c) => (c ? { ...c, live: v } : c))}
        />
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          1–5 kun avto-o‘sish jadvali{" "}
          <span className="text-muted-foreground">{conveyor?.rampEnabled ? "Yoqilgan" : "O‘chiq"}</span>
        </span>
        <Switch
          aria-label="1–5 kun avto-o‘sish jadvali"
          checked={conveyor?.rampEnabled ?? true}
          onCheckedChange={(v) => setConveyor((c) => (c ? { ...c, rampEnabled: v } : c))}
        />
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          Yangi postlarni avtomatik olish{" "}
          <span className="text-muted-foreground">{conveyor?.autoPosts ? "Yoqilgan" : "O‘chiq"}</span>
        </span>
        <Switch
          aria-label="Yangi postlarni avtomatik olish"
          checked={conveyor?.autoPosts ?? true}
          onCheckedChange={(v) => setConveyor((c) => (c ? { ...c, autoPosts: v } : c))}
        />
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          Monopoliya Rejimi (Monopoly Lock){" "}
          <span className="text-muted-foreground">
            {conveyor?.monopoly ? "Yoqilgan · 1.15x, aylanmada 1.35x, raqobatchidan +20%" : "O‘chiq"}
          </span>
        </span>
        <Switch
          aria-label="Monopoliya Rejimi"
          checked={conveyor?.monopoly ?? false}
          onCheckedChange={(v) => setConveyor((c) => (c ? { ...c, monopoly: v } : c))}
        />
      </div>
      <div className="toggle-row">
        <span className="toggle-copy">
          Ish rejimi{" "}
          <span className="text-muted-foreground">
            {conveyor?.mode === "minimal"
              ? "1451 — 1 500 · 5433 — 1 000 · 751 — 3 000 · 8312 — 2 000 kuniga; qolgani to‘xtagan"
              : conveyor?.mode === "sniper"
                ? "540 — 1 500 · 1451 — 2 500 · 5433 — 1 000 · 751 — 4 000 · 752 — 1 500 · 8312 — 2 500 kuniga; qolgani to‘xtagan"
                : conveyor?.mode === "giant"
                  ? "1451 — 3 500 · 5433 — 3 500 · 540 — 2 500 · 17997 — 2 500 · 78 — 5 000 · 751 — 6 000 · 752 — 3 000 · 8312 — 6 000 kuniga; #1 da raqibdan 1.25x"
                  : "O‘chiq · to‘liq jadval"}
          </span>
        </span>
        <select
          aria-label="Tejamkor rejim"
          className="rounded-md border border-input bg-background px-2 py-1 text-sm text-foreground"
          value={conveyor?.mode ?? "off"}
          onChange={(e) => setConveyor((c) => (c ? { ...c, mode: economyMode(e.target.value) } : c))}
        >
          {ECONOMY_MODES.map((m) => (
            <option key={m} value={m}>{economyLabels[m]}</option>
          ))}
        </select>
      </div>
      <div className="notice">
        <RefreshCw />
        <span>
          Yangi ikki ochiq post topilmaguncha mavjud postlarga davom etadi. Yangi post topilgach havolalar avtomatik almashadi.
        </span>
      </div>
      <div className="form-actions mt-4">
        <Button disabled={busy} onClick={() => persistConveyor()}>
          <ArrowDownToLine />
          Sozlamalarni saqlash
        </Button>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => persistConveyor({ enabled: true, startAt: "" })}
        >
          <Play />
          Hozir ishga tushirish
        </Button>
        <Button variant="outline" disabled={busy || !conveyor?.live} onClick={() => { if (check()) act(() => drain()); }}>
          <Send />TK qoldig‘ini yuborish
        </Button>
        {conveyor?.enabled && (
          <Button variant="outline" disabled={busy} onClick={() => persistConveyor({ enabled: false })}>
            To‘xtatish
          </Button>
        )}
      </div>
      <p className="provider-caption mt-3">
        “Hozir ishga tushirish” jadvalni tozalaydi va keyingi soatlik tekshiruvdan hisobni boshlaydi.
      </p>
      {conveyor?.services.map((s) => (
        <div className="log-line" key={s.id}>
          <time>ID {s.id}</time>
          <span>
            {providerLabels[s.provider]} · {s.name} · jami {s.total.toLocaleString()}
            {s.cap ? ` / ${s.cap.toLocaleString()}` : ""} · yig‘gich {Math.floor(s.acc)}
          </span>
        </div>
      ))}
    </section>
  );
  const Shield = (
    <section className="section">
      <Heading
        icon={ShieldCheck}
        title="Anti-Attack Qalqon"
        aside={
          <span className="mode">
            {settings.view_monitor_enabled ? "KUZATUV YOQILGAN" : "KUZATUV O‘CHIQ"}
          </span>
        }
      />
      <div className="toggle-row">
        <span className="toggle-copy">Post ko‘rishlarini kuzatish</span>
        <Switch
          aria-label="Post kuzatuvi"
          checked={settings.view_monitor_enabled}
          onCheckedChange={(v) => {
            change("view_monitor_enabled", v);
            if (check()) act(() => save({ data: { ...settings, view_monitor_enabled: v } }));
          }}
        />
      </div>
      <Button
        variant="outline"
        disabled={busy}
        onClick={() => {
          if (check()) act(() => api({ data: { action: "posts", provider: "telekart" } }));
        }}
      >
        <RefreshCw />
        Hozir tekshirish
      </Button>
      <div className="notice">
        <ShieldCheck />
        <span>
          Oxirgi ikki ochiq post · 20 daqiqalik kuzatuv · 2 000 dan ortiq o‘sishda ogohlantirish
        </span>
      </div>
      {posts.length ? (
        posts.slice(0, 6).map((e) => (
          <div className="log-line" key={e.id}>
            <time>{date(e.created_at)}</time>
            <span>
              Post #{String(p(e).post_id)} · {String(p(e).display)} ko‘rish
            </span>
          </div>
        ))
      ) : (
        <div className="empty">
          <Eye />
          Hozircha post ko‘rishlari o‘lchanmagan
        </div>
      )}
      <div className="divider mt-6" />
      <Heading icon={Bell} title="Telegram bildirishnomalari" />
      <Button
        variant="outline"
        disabled={busy}
        onClick={() => {
          if (check()) act(() => api({ data: { action: "alert", provider: "telekart" } }));
        }}
      >
        <Send />
        Sinov xabari
      </Button>
      <div className="fields mt-6">
        <Field label="Telekart kam balans chegarasi">
          <input
            type="number"
            min={0}
            value={settings.threshold}
            onChange={(e) => change("threshold", Number(e.target.value))}
          />
        </Field>
        <Field label="Soc-proof kam balans chegarasi">
          <input
            type="number"
            min={0}
            value={settings.secondary_threshold ?? ""}
            placeholder="O‘chirilgan"
            onChange={(e) =>
              change("secondary_threshold", e.target.value ? Number(e.target.value) : null)
            }
          />
        </Field>
      </div>
      <Button
        className="mt-4"
        disabled={busy}
        onClick={() => {
          if (check()) act(() => save({ data: settings }));
        }}
      >
        <ArrowDownToLine />
        Saqlash
      </Button>
    </section>
  );
  const snapshot = events.find((e) => e.kind === "competitor_snapshot");
  const snap = snapshot
    ? (p(snapshot) as unknown as {
        rows: { channel: string; count: number; delta1h: number | null; delta24h: number | null }[];
        rotating: boolean;
      })
    : null;
  const fmtDelta = (v: number | null) => (v === null ? "—" : v > 0 ? `+${v.toLocaleString()}` : v.toLocaleString());
  const Competitors = (
    <section className="section">
      <Heading
        icon={Search}
        title="Raqobatchi Monitoringi"
        aside={
          <span className="text-[10px] text-muted-foreground">
            {snap ? (snap.rotating ? "Global aylanma: AYLANMOQDA · 1.35x" : "Global aylanma: BARQAROR") : "Hali o‘lchanmagan"}
          </span>
        }
      />
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>KANAL</th>
              <th>A’ZOLAR</th>
              <th>1 SOAT</th>
              <th>24 SOAT</th>
            </tr>
          </thead>
          <tbody>
            {snap?.rows.length ? (
              snap.rows.map((r) => (
                <tr key={r.channel}>
                  <td>{r.channel.startsWith("-") ? r.channel : `@${r.channel}`}</td>
                  <td>{r.count.toLocaleString()}</td>
                  <td>{fmtDelta(r.delta1h)}</td>
                  <td>{fmtDelta(r.delta24h)}</td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={4}>Birinchi o‘lchov keyingi soatlik tekshiruvda paydo bo‘ladi.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {snapshot && (
        <p className="text-[10px] text-muted-foreground">
          Oxirgi o‘lchov: {new Date(snapshot.created_at).toLocaleString()}
        </p>
      )}
    </section>
  );
  const Logs = (
    <section className="section">
      <Heading
        icon={Activity}
        title="Faoliyat jurnali"
        aside={
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => {
              if (check()) act(() => reload(), "Yangilandi.");
            }}
          >
            <RefreshCw />
            Yangilash
          </Button>
        }
      />
      {logs.length ? (
        logs.slice(0, 50).map((e) => (
          <div className="log-line" key={e.id}>
            <time>{date(e.created_at)}</time>
            <span>{String(p(e).message)}</span>
          </div>
        ))
      ) : (
        <div className="empty">
          <Activity />
          Hozircha faoliyat qayd etilmagan
        </div>
      )}
    </section>
  );
  return (
    <div className="room">
      <aside className="rail">
        <div className="brand">
          <span className="brand-mark">
            <Zap size={23} />
          </span>
          <span>
            johon<span className="text-primary">.</span>
            <small>PRIVATE CONTROL</small>
          </span>
        </div>
        <p className="rail-label">BOSHQARUV MARKAZI</p>
        <nav>
          {nav.map((n, i) => (i === 0 || i === 5) && (
            <Button
              key={n.name}
              variant="ghost"
              className={`nav-item ${view === i ? "active" : ""}`}
              onClick={() => setView(i)}
            >
              <n.icon />
              {n.name}
            </Button>
          ))}
        </nav>
        <div className="rail-bottom">
          <div className="text-xs mb-3">
            <span className="status-dot" />
            Lovable Cloud
          </div>
          <p className="text-[10px] text-muted-foreground">Shaxsiy boshqaruv · v1.0</p>
          <Button variant="ghost" size="sm" className="mt-3" onClick={() => setAuthOpen(true)}>
            <LockKeyhole />
            {sessionEmail ? "Hisob" : "Hisobga kirish"}
          </Button>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="breadcrumb">
            Ish maydoni
            <ChevronRight size={12} />
            <span className="text-foreground">{nav[view]?.name}</span>
          </div>
          <div className="top-actions">
            <span className="text-[10px] text-muted-foreground desktop-only">
              <Clock3 size={12} className="inline mr-1" />
              Toshkent · UTC+5
            </span>
            <Button variant="ghost" size="icon" title="Bildirishnomalar" onClick={() => setView(5)}>
              <Bell />
            </Button>
            {sessionEmail ? (
              <Button
                variant="ghost"
                size="icon"
                title="Chiqish"
                onClick={() =>
                  act(async () => {
                    setEvents([]);
                    setAdmin(false);
                    await supabase.auth.signOut();
                    return "Hisobdan chiqdingiz.";
                  })
                }
              >
                <LogOut />
              </Button>
            ) : (
              <Button variant="outline" size="sm" onClick={() => setAuthOpen(true)}>
                Kirish
                <ArrowRight />
              </Button>
            )}
            <span className="avatar">JM</span>
          </div>
        </header>
        <main className="content">
          <div className="page-heading">
            <div>
              <h1>{view === 0 ? "Telegram Ads Monopoliyasi" : nav[view]?.name}</h1>
              <p>
                {view === 0
                  ? "Faqat rasmiy Telegram Ads: tirik obunachilar, xarajat va 1 ta obunachi narxi."
                  : "Johon Sayt · Shaxsiy boshqaruv markazi"}
              </p>
            </div>
            <span className="mode">
              <span className="status-dot" />
              SHAXSIY PANEL
            </span>
          </div>
          <div className="mb-6 flex flex-wrap items-center gap-3 border-b border-border pb-5">
            {admin ? (
              <Button asChild><Link to="/telegram-account"><Send />Telegram akkauntni ulash<ArrowRight /></Link></Button>
            ) : (
              <Button onClick={() => {
                setAuthMode("login");
                setAuthOpen(true);
                setTelegramPending(true);
                setMessage("Telegram raqamini ulashdan oldin sayt hisobingizga kiring. Keyin ulanish sahifasi ochiladi.");
                authPanelRef.current?.scrollIntoView({ block: "start", behavior: "instant" });
              }}><Send />Telegram akkauntni ulash<ArrowRight /></Button>
            )}
          </div>
          {message && (
            <div className="inline-alert" role="status">
              <CircleHelp size={16} />
              {message}
            </div>
          )}
          {sessionEmail && !admin && (
            <div className="inline-alert">
              <LockKeyhole size={16} />
              Hisobga kirilgan. Admin huquqi berilishi kutilmoqda.
            </div>
          )}
          {authOpen && (
            <div className="auth-panel" ref={authPanelRef}>
              <div className="section-head">
                <h2>
                  {authMode === "signup"
                    ? "Hisob yaratish"
                    : authMode === "reset"
                      ? "Parolni tiklash"
                      : authMode === "password"
                        ? "Yangi parol"
                        : "Shaxsiy kirish"}
                </h2>
                <Button variant="ghost" size="sm" onClick={() => { setAuthOpen(false); setTelegramPending(false); }}>
                  Yopish
                </Button>
              </div>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  login();
                }}
              >
                {authMode !== "password" && (
                  <Field label="Email">
                    <input
                      type="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      required
                      autoComplete="email"
                    />
                  </Field>
                )}
                {authMode !== "reset" && (
                  <Field label="Parol">
                    <input
                      type="password"
                      value={password}
                      minLength={8}
                      onChange={(e) => setPassword(e.target.value)}
                      required
                      autoComplete={authMode === "login" ? "current-password" : "new-password"}
                    />
                  </Field>
                )}
                <Button disabled={busy}>
                  {busy
                    ? "Kutilmoqda…"
                    : authMode === "reset"
                      ? "Havola yuborish"
                      : authMode === "password"
                        ? "Parolni saqlash"
                        : authMode === "signup"
                          ? "Hisob yaratish"
                          : "Kirish"}
                  <ArrowRight />
                </Button>
              </form>
              <div className="form-actions mt-4">
                <Button
                  variant="link"
                  size="sm"
                  onClick={() => setAuthMode(authMode === "signup" ? "login" : "signup")}
                >
                  {authMode === "signup" ? "Kirish" : "Hisob yaratish"}
                </Button>
                <Button variant="link" size="sm" onClick={() => setAuthMode("reset")}>
                  Parolni unutdingizmi?
                </Button>
              </div>
            </div>
          )}
          {view === 0 ? (
            <>
              {admin && <AdsPanel />}
              <div className="divider" />
              {Logs}
            </>
          ) : view === 1 ? (
            <>
              {Orders}
              <div className="divider" />
              {Monitor}
            </>
          ) : view === 2 ? (
            Catalog
          ) : view === 3 ? (
            <>
              {admin && <SearchRadarPanel onUpdated={reload} />}
              {Monitor}
            </>
          ) : view === 4 ? (
            Shield
          ) : (
            Logs
          )}
          <footer className="footer">
            <span>© 2026 Johon Sayt · Shaxsiy boshqaruv</span>
            <span>
              <ShieldCheck size={11} className="inline mr-1" />
              Himoyalangan kirish <span className="mx-2">·</span> {conveyor?.live ? "LIVE API" : "Demo rejimi"}
            </span>
          </footer>
        </main>
      </div>
    </div>
  );
}
