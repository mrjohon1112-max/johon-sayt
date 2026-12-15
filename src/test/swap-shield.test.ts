import { describe, expect, it } from "vitest";
import { attackDecision, foreignViews, postIdOf } from "@/lib/swap-shield";
describe("auto-swap shield", () => {
  it("counts only views beyond our own orders", () => {
    expect(foreignViews(3000, 1000)).toBe(2000);
    expect(foreignViews(500, 1000)).toBe(0);
  });
  it("3.0x shield above +1500 foreign views in 1h", () => {
    expect(attackDecision(1500, 0).shield).toBe(false);
    expect(attackDecision(1501, 0).shield).toBe(true);
  });
  it("swaps a post above +5000 foreign views", () => {
    expect(attackDecision(0, 5000).swap).toBe(false);
    expect(attackDecision(0, 5001).swap).toBe(true);
  });
  it("reads post id from link", () => {
    expect(postIdOf("https://t.me/Xbet_spinbetter_melbet_mostbet/4")).toBe(4);
    expect(postIdOf("https://t.me")).toBe(null);
  });
});
