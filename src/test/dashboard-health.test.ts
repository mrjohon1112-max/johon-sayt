import { describe, expect, it } from "vitest";
import {
  RADAR_CHECK_INTERVAL_MS,
  schedulerAlive,
  secondsUntilNext,
} from "@/lib/dashboard-health";

describe("Radar health timing", () => {
  it("counts 376 seconds from 16:33:44 to the next 20-minute check", () => {
    const now = Date.parse("2026-11-18T16:33:44.000Z");
    expect(secondsUntilNext(now, RADAR_CHECK_INTERVAL_MS)).toBe(376);
  });

  it("counts a full interval when called exactly on a scheduled boundary", () => {
    const now = Date.parse("2026-11-18T16:20:00.000Z");
    expect(secondsUntilNext(now, RADAR_CHECK_INTERVAL_MS)).toBe(1200);
  });

  it("marks the managed worker alive only with a heartbeat no older than 25 minutes", () => {
    const now = Date.parse("2026-11-18T16:40:00.000Z");
    expect(schedulerAlive(now, "2026-11-18T16:20:00.000Z")).toBe(true);
    expect(schedulerAlive(now, "2026-11-18T16:14:59.000Z")).toBe(false);
    expect(schedulerAlive(now, null)).toBe(false);
  });

  it("counts 1576 seconds from 16:33:44 to the next hourly report", () => {
    const now = Date.parse("2026-11-18T16:33:44.000Z");
    expect(secondsUntilNext(now, 60 * 60 * 1000)).toBe(1576);
  });
});
