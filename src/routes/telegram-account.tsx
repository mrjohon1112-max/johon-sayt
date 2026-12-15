import { createFileRoute, Link } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";
import { useServerFn } from "@tanstack/react-start";
import { ArrowLeft, Check, KeyRound, LoaderCircle, Phone, Search, ShieldCheck, Unplug } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { searchConnectionState, requestTelegramCode, verifyTelegramCode, verifyTelegramPassword, disconnectTelegram, scanGlobalSearch } from "@/lib/search-radar.functions";

export const Route = createFileRoute("/telegram-account")({
  head: () => ({ meta: [
    { title: "Telegram akkaunt ulanishi · Johon Sayt" },
    { name: "description", content: "Johon Sayt administratorining Telegram akkauntini xavfsiz ulash va akkaunt qidiruvini tekshirish." },
    { property: "og:title", content: "Telegram akkaunt ulanishi · Johon Sayt" },
    { property: "og:description", content: "Telegram raqam, tasdiqlash kodi va ikki bosqichli parol bilan shaxsiy ulanish." },
    { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" },
  ] }),
  component: TelegramAccountPage,
});

function TelegramAccountPage() {
  const getState = useServerFn(searchConnectionState);
  const requestCode = useServerFn(requestTelegramCode);
  const verifyCode = useServerFn(verifyTelegramCode);
  const verifyPassword = useServerFn(verifyTelegramPassword);
  const disconnect = useServerFn(disconnectTelegram);
  const scan = useServerFn(scanGlobalSearch);
  const [state, setState] = useState<Awaited<ReturnType<typeof searchConnectionState>> | null>(null);
  const [step, setStep] = useState<"phone" | "code" | "password">("phone");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [challengeId, setChallengeId] = useState("");
  const [expiresAt, setExpiresAt] = useState(0);
  const [expired, setExpired] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  useEffect(() => {
    let active = true;
    getState().then((result) => {
      if (!active) return;
      setState(result);
      if (result.pendingChallenge) {
        setChallengeId(result.pendingChallenge.challengeId);
        setExpiresAt(result.pendingChallenge.expiresAt);
        setStep(result.pendingChallenge.step);
      }
    }).catch(() => { if (active) setError("Bu sahifa faqat administrator uchun. Boshqaruv panelida hisobga kiring."); }).finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [getState]);
  useEffect(() => {
    if (!expiresAt) { setExpired(false); return; }
    const check = () => setExpired(Date.now() >= expiresAt);
    check(); const timer = setInterval(check, 1000); return () => clearInterval(timer);
  }, [expiresAt]);
  function reset() { setStep("phone"); setCode(""); setPassword(""); setChallengeId(""); setExpiresAt(0); setError(""); setMessage(""); }
  async function submit(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(""); setMessage("");
    try {
      if (step === "phone") {
        const result = await requestCode({ data: { phone } });
        setChallengeId(result.challengeId); setExpiresAt(result.expiresAt); setStep("code"); setMessage(result.message);
      } else {
        const result = step === "code" ? await verifyCode({ data: { challengeId, code } }) : await verifyPassword({ data: { challengeId, password } });
        setMessage(result.message);
        if (result.step === "password") setStep("password");
        else { setState(await getState()); setStep("phone"); setPhone(""); setChallengeId(""); setExpiresAt(0); }
      }
    } catch (e) { setError(e instanceof Error ? e.message : "Ulanish tasdiqlanmadi."); }
    finally { setCode(""); setPassword(""); setBusy(false); }
  }
  async function runAction(action: "scan" | "disconnect") {
    if (action === "disconnect" && !window.confirm("Telegram akkaunt ulanishini uzasizmi?")) return;
    setBusy(true); setError(""); setMessage("");
    try { setMessage((await (action === "scan" ? scan() : disconnect())).message); setState(await getState()); resetFields(); }
    catch (e) { setError(e instanceof Error ? e.message : "Amal bajarilmadi."); }
    finally { setBusy(false); }
  }
  function resetFields() { setStep("phone"); setCode(""); setPassword(""); setChallengeId(""); setExpiresAt(0); }
  return <main className="min-h-screen bg-background text-foreground">
    <div className="mx-auto max-w-2xl px-5 py-8 sm:px-8 sm:py-12">
      <Button asChild variant="ghost" className="mb-8"><Link to="/"><ArrowLeft />Boshqaruv paneli</Link></Button>
      <div className="mb-8 border-b border-border pb-6">
        <p className="mb-3 flex items-center gap-2 text-sm text-muted-foreground"><ShieldCheck size={18} />Johon Sayt · Shaxsiy ulanish</p>
        <h1 className="text-2xl font-semibold">Telegram akkaunt</h1>
      </div>
      {state && <>
        <div className="mb-8 flex flex-wrap gap-4 text-sm text-muted-foreground">
          <span className="flex items-center gap-2">{state.internalConfigured ? <KeyRound size={16} /> : <Unplug size={16} />}API ma’lumotlari: {state.internalConfigured ? "saqlangan" : "kiritilmagan"}</span>
          <span className="flex items-center gap-2">{state.account ? <Check size={16} /> : <Unplug size={16} />}Akkaunt: {state.account ? "ulangan" : "ulanmagan"}</span>
        </div>
        {state.account && <div className="mb-8 border-b border-border pb-6">
          <h2 className="mb-2 text-lg font-semibold">Ulangan raqam</h2>
          <p className="mb-4 text-muted-foreground">{state.account.maskedPhone}</p>
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy} onClick={() => runAction("scan")}><Search />Qidiruvni tekshirish</Button>
            <Button variant="outline" disabled={busy} onClick={() => runAction("disconnect")}><Unplug />Ulanishni uzish</Button>
          </div>
        </div>}
        <h2 className="mb-4 text-lg font-semibold">{state.account ? "Boshqa raqamni ulash" : "Raqamni ulash"}</h2>
        <form onSubmit={submit} className="space-y-5">
          {step === "phone" ? <div className="space-y-2">
            <label htmlFor="telegram-phone" className="flex items-center gap-2 text-sm font-medium"><Phone size={16} />Telegram raqami</label>
            <Input id="telegram-phone" type="tel" autoComplete="off" inputMode="tel" placeholder="+998901234567" value={phone} onChange={(e) => setPhone(e.target.value)} required disabled={busy} pattern="\+[1-9][0-9]{7,14}" maxLength={16} />
          </div> : step === "code" ? <div className="space-y-2">
            <label htmlFor="telegram-code" className="flex items-center gap-2 text-sm font-medium"><KeyRound size={16} />SMS / Telegram kodi</label>
            <Input id="telegram-code" type="password" autoComplete="one-time-code" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} required disabled={busy || expired} minLength={5} maxLength={8} autoFocus />
          </div> : <div className="space-y-2">
            <label htmlFor="telegram-password" className="flex items-center gap-2 text-sm font-medium"><KeyRound size={16} />Telegram ikki bosqichli paroli</label>
            <Input id="telegram-password" type="password" autoComplete="off" value={password} onChange={(e) => setPassword(e.target.value)} required disabled={busy || expired} maxLength={256} autoFocus />
          </div>}
          {expired && <p role="alert" className="text-sm text-destructive">Kodning muddati tugadi. Yangi kod so‘rang.</p>}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={busy || !state.internalConfigured || (step !== "phone" && expired)}>{busy ? <LoaderCircle className="animate-spin" /> : step === "phone" ? <Phone /> : <Check />}{step === "phone" ? "Kod yuborish" : "Tasdiqlash"}</Button>
            {step !== "phone" && <Button type="button" variant="outline" disabled={busy} onClick={reset}>Qaytadan boshlash</Button>}
          </div>
        </form>
      </>}
      {busy && !state && <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderCircle className="animate-spin" size={18} />Ulanish tekshirilmoqda…</p>}
      {error && <p role="alert" className="mt-5 text-sm text-destructive break-words">{error}</p>}
      {message && <p role="status" className="mt-5 text-sm text-muted-foreground break-words">{message}</p>}
    </div>
  </main>;
}