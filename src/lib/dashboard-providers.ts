export const PROVIDERS = ["soc-proof", "1xpanel", "smmmain", "smmfollows", "telekart"] as const;
export type DashboardProvider = (typeof PROVIDERS)[number];
export const providerLabels: Record<DashboardProvider, string> = {
  "soc-proof": "Soc-proof", "1xpanel": "1xpanel", smmmain: "SMMMain", smmfollows: "SMMFollows", telekart: "Telekart",
};
export const providerEndpoints: Record<DashboardProvider, string> = {
  "soc-proof": "https://soc-proof.su/api/v2", "1xpanel": "https://1xpanel.com/api/v2",
  smmmain: "https://smmmain.com/api/v2", smmfollows: "https://smmfollows.com/api/v2", telekart: "https://telekartsmm.com/api/v2",
};
export const providerSecrets: Record<DashboardProvider, string> = {
  "soc-proof": "SOC_PROOF_API_KEY", "1xpanel": "ONEXPANEL_API_KEY", smmmain: "SMMMAIN_API_KEY",
  smmfollows: "SMMFOLLOWS_API_KEY", telekart: "TELEKART_API_KEY",
};
export const orderIdentity = (e: { provider?: string; order_id?: string }) => `${e.provider ?? "soc-proof"}:${e.order_id ?? ""}`;