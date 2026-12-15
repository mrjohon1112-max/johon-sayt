# Johon sayt — Replit import

## Replit Agentga beriladigan vazifa

ZIP ichidagi mavjud TanStack Start / React / TypeScript saytni import qiling. Dizayn, Supabase autentifikatsiyasi, Telegram bot, haqiqiy a'zolar monitoringi, qalqonning axborot radari va tarixni saqlang. SMM buyurtmalari va tashqi SMM provayder so'rovlari o'chirilgan; hech qanday avtomatik buyurtma yubormang yoki guruh huquqlarini o'zgartirmang. Mavjud Supabase sxemasini o'zgartirmang. Maxfiy kalitlarni kodga yozmang. Replit muhitida npm install, npm run build va npm run test ni bajarib, build va loglarni tekshiring.

## 1. Import
- Shu ZIPni Replit loyihasiga import qiling. ZIP ildizida package.json va .replit mavjud.
- Run tugmasi dev serverni port 8080 da ochadi. Deployment konfiguratsiyasi Node/Nitro server buildini kutadi.
- Mavjud Supabase loyihasini ulang. Ma'lumotlar bazasi migratsiyalarini tasdiqlamasdan qayta ishlatmang.

## 2. Secrets (qiymatlarni o'zingiz kiriting)
SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY, SUPABASE_SERVICE_ROLE_KEY,
VITE_SUPABASE_URL, VITE_SUPABASE_PUBLISHABLE_KEY,
TELEGRAM_BOT_TOKEN (yoki BOT_TOKEN), TELEGRAM_CHAT_ID (yoki ADMIN_ID),
LOVABLE_CRON_SECRET.

Public Supabase URL va publishable kalit Vite build vaqtida mavjud bo'lsin.
Server service role kaliti va bot tokenini VITE_ prefiksi bilan ishlatmang.
Telegram webhookni ko'chirish kerak bo'lsa TELEGRAM_WEBHOOK_URL ni yangi
HTTPS domenning /api/public/telegram/webhook yo'liga sozlang; avval eski
webhook holatini tekshiring. Token qiymatlarini hech kimga jo'natmang.

## 3. Ishga tushirish va tekshirish
- GET /healthz : HTTP jarayon holati.
- GET /health : Supabase va kuzatuvchi scheduler holati.
- POST /api/public/jobs/report : faqat LOVABLE_CRON_SECRET bilan autentifikatsiyalangan hisobot.
- Bitta managed HTTP scheduler ishlasin. Eski scheduler faol bo'lsa parallel
  yangi scheduler yaratmang. Replit Autoscale doimiy fon jarayonini kafolatlamaydi;
  tashqi autentifikatsiyalangan schedule yoki mos doimiy hosting kerak.
- Replit AI/hosting xarajat limitini tekshiring; paketni import qilish avtomatik
  ravishda doimiy hosting sotib olish degani emas.

## 4. Paket doirasi va test
- Mavjud sayt manbasi, UI, monitoring, Telegram integratsiyasi, DB sxemasi va
  testlar saqlandi.
- Tashqi SMM provider API chaqiruvlari, avtomatik nakrutka, 16 ferma skaneri
  va oldingi mustaqil avtomatik xarajat kodi kiritilmagan/faollashtirilmagan.
- Provider so'rovlari endi tarmoqqa chiqishdan oldin qat'iy rad etiladi;
  tarixni ko'rish uchun mavjud baza yozuvlari saqlanadi.
- .replit sintaksisi va ZIP yaxlitligi tekshirildi. Audit hisoblari oldingi
  lokal Node testida 4 assertiondan o'tgan; to'liq build va Bot live testi
  Replitda qayta bajarilishi kerak (lokal npm tarmog'i mavjud emas).
