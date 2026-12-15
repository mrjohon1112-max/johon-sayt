import { createServerFn } from "@tanstack/react-start";
import { requireSupabaseAuth } from "@/integrations/supabase/auth-middleware";
import { phoneSchema, codeSchema, passwordSchema } from "./telegram-account-security";

export const searchConnectionState = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error || admin !== true) throw new Error("Admin huquqi kerak.");
    const { readSearchSnapshot } = await import("./search-radar.server");
    const { readInternalAccount, readPendingTelegramChallenge } = await import("./telegram-account.server");
    const config = { apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" };
    const [snapshot, account, pendingChallenge] = await Promise.all([readSearchSnapshot(), readInternalAccount(config), readPendingTelegramChallenge(context.userId, config)]);
    return {
      apiIdConfigured: Boolean(process.env["TELEGRAM_API_ID"]),
      apiHashConfigured: Boolean(process.env["TELEGRAM_API_HASH"]),
      sessionConfigured: Boolean(account),
      internalConfigured: Boolean(process.env["TELEGRAM_API_ID"] && process.env["TELEGRAM_API_HASH"] && process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"]),
      account: account ? { maskedPhone: account.maskedPhone, verifiedAt: account.verifiedAt } : null,
      snapshot,
      pendingChallenge,
    };
  });

export const scanGlobalSearch = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error || admin !== true) throw new Error("Admin huquqi kerak.");
    const { runSearchRadar } = await import("./search-radar.server");
    return runSearchRadar({ apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" });
  });

export const requestTelegramCode = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth]).inputValidator((input) => phoneSchema.parse(input))
  .handler(async ({ context, data }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error || admin !== true) throw new Error("Admin huquqi kerak.");
    const { beginTelegramConnection } = await import("./telegram-account.server");
    return beginTelegramConnection(context.userId, data.phone, { apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" });
  });
export const verifyTelegramCode = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth]).inputValidator((input) => codeSchema.parse(input))
  .handler(async ({ context, data }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error || admin !== true) throw new Error("Admin huquqi kerak.");
    const { confirmTelegramCode } = await import("./telegram-account.server");
    return confirmTelegramCode(context.userId, data.challengeId, data.code, { apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" });
  });
export const verifyTelegramPassword = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth]).inputValidator((input) => passwordSchema.parse(input))
  .handler(async ({ context, data }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error || admin !== true) throw new Error("Admin huquqi kerak.");
    const { confirmTelegramPassword } = await import("./telegram-account.server");
    return confirmTelegramPassword(context.userId, data.challengeId, data.password, { apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" });
  });
export const disconnectTelegram = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth]).handler(async ({ context }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error || admin !== true) throw new Error("Admin huquqi kerak.");
    const { disconnectTelegramAccount } = await import("./telegram-account.server");
    return disconnectTelegramAccount(context.userId, { apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" });
  });