// Low-balance alert rules: fixed thresholds, re-alert every 4h or after recovery.
export const BALANCE_LIMITS = { telekart: 5, "soc-proof": 500 } as const;
export const ALERT_INTERVAL_MS = 4 * 3600000;
export function isLow(provider: keyof typeof BALANCE_LIMITS, amount: number) {
  return amount < BALANCE_LIMITS[provider];
}
export function shouldSendBalanceAlert(
  low: boolean,
  prev: { wasLow: boolean; lastSentAt: number },
  now: number,
) {
  if (!low) return false;
  if (!prev.wasLow) return true;
  return now - prev.lastSentAt >= ALERT_INTERVAL_MS;
}
export function balanceAlertText(telekart: string, socProof: string) {
  return `⚠️ BALANS KAMAYDI ($5 DAN KAM QOLDI)!\n\nTelekart: ${telekart} USD\n\nSoc-proof: ${socProof} RUB\n\nAvtopilot to‘xtab qolmasligi uchun hoziroq to‘lov qiling.`;
}
export const balanceAlertMarkup = JSON.stringify({
  inline_keyboard: [
    [{ text: "💳 Telekart To‘lov", url: "https://telekartsmm.com" }],
    [{ text: "💳 Soc-proof To‘lov", url: "https://soc-proof.su/addfunds" }],
  ],
});
