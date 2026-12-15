import { providerRequest, ProviderRefusal } from "./dashboard-provider.server";
import { fallbackChain, type RampService } from "./dashboard-ramp";

/** A timeout is ambiguous: never send a second paid order until its outcome is known. */
export async function submitFarmOrder(service: RampService, link: string, quantity: number, deadline = Number.POSITIVE_INFINITY) {
  if (service.premiumDays && (quantity < Math.max(250, service.min) || quantity > 500))
    throw new ProviderRefusal("Premium faqat 250–500 talik mos paketlarda yuboriladi.");
  const candidates = [{ provider: service.provider, service: service.id, min: service.min, name: service.name }, ...fallbackChain(service)];
  for (const [index, candidate] of candidates.entries()) {
    if (quantity < candidate.min) continue;
    if (Date.now() >= deadline) throw new ProviderRefusal("Sikl vaqti tugadi; yuborilmagan miqdor saqlandi.");
    try {
      const result = await providerRequest(candidate.provider, "add", { service: candidate.service, link, quantity: String(quantity) }, deadline);
      if (!result?.order) throw new Error("Buyurtma javobi noaniq; qayta yuborish vaqtincha to‘xtatildi.");
      return { provider: candidate.provider, service: candidate.service, order: String(result.order), fallback: index > 0 };
    } catch (error) {
      if (!(error instanceof ProviderRefusal)) throw error;
    }
  }
  throw new ProviderRefusal("Barcha mos provayderlar rad etdi; miqdor keyingi soatga saqlandi.");
}