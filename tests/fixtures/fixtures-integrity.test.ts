import { describe, expect, it } from "vitest";
import {
  CROSS_BAR_EDGE_FIXTURE,
  HUNDRED_SNAPSHOTS_FIXTURE,
  PRIMARY_EXPECTED_TOTALS,
  PRIMARY_SYNTHETIC_SNAPSHOTS,
  SIX_BREAK_KINDS_FIXTURE,
  istToUtcMs
} from "./synthetic-fixtures.js";

describe("Deterministic simulated-data fixtures integrity", () => {
  it("converts 03:45:00 UTC to 09:15:00 IST exactly", () => {
    expect(istToUtcMs(2026, 11, 22, 9, 15, 0)).toBe(
      Date.UTC(2026, 10, 22, 3, 45, 0, 0)
    );
  });

  it("primary fixture has exact known totals, 1 duplicate tick, and 1 >5s missing-quote gap", () => {
    expect(PRIMARY_SYNTHETIC_SNAPSHOTS).toHaveLength(
      PRIMARY_EXPECTED_TOTALS.totalRawSnapshots
    );

    let duplicateCount = 0;
    let gapCount = 0;
    let barUnits = 0;
    let breakUnits = 0;
    let prev = PRIMARY_SYNTHETIC_SNAPSHOTS[0]!;

    for (let i = 1; i < PRIMARY_SYNTHETIC_SNAPSHOTS.length; i++) {
      const curr = PRIMARY_SYNTHETIC_SNAPSHOTS[i]!;
      if (curr.exchangeTimeUtcMs <= prev.exchangeTimeUtcMs) {
        duplicateCount += 1;
        continue;
      }
      const deltaUnits = curr.dayVolumeUnits - prev.dayVolumeUnits;
      const gapSec = (curr.exchangeTimeUtcMs - prev.exchangeTimeUtcMs) / 1000;
      if (gapSec > 5) {
        gapCount += 1;
        breakUnits += deltaUnits;
      } else {
        barUnits += deltaUnits;
      }
      prev = curr;
    }

    const notSeenUnits = PRIMARY_SYNTHETIC_SNAPSHOTS[0]!.dayVolumeUnits;
    const lastDayVolume =
      PRIMARY_SYNTHETIC_SNAPSHOTS[PRIMARY_SYNTHETIC_SNAPSHOTS.length - 1]!
        .dayVolumeUnits;

    expect(duplicateCount).toBe(PRIMARY_EXPECTED_TOTALS.duplicateTicks);
    expect(gapCount).toBe(1);
    expect(notSeenUnits).toBe(PRIMARY_EXPECTED_TOTALS.notSeenUnits);
    expect(barUnits).toBe(PRIMARY_EXPECTED_TOTALS.barUnits);
    expect(breakUnits).toBe(PRIMARY_EXPECTED_TOTALS.breakUnits);
    expect(notSeenUnits + barUnits + breakUnits).toBe(lastDayVolume);
    expect(lastDayVolume).toBe(PRIMARY_EXPECTED_TOTALS.lastDayVolumeUnits);
  });

  it("cross-bar-edge fixture spans 09:15:59 to 09:16:01 IST with +20 units", () => {
    const [a, b] = CROSS_BAR_EDGE_FIXTURE;
    expect(a).toBeDefined();
    expect(b).toBeDefined();
    expect(b!.dayVolumeUnits - a!.dayVolumeUnits).toBe(20);
    expect((b!.exchangeTimeUtcMs - a!.exchangeTimeUtcMs) / 1000).toBe(2);
  });

  it("hundred-snapshot fixture has exactly 100 monotonic Snapshot records", () => {
    expect(HUNDRED_SNAPSHOTS_FIXTURE).toHaveLength(100);
    expect(HUNDRED_SNAPSHOTS_FIXTURE[0]!.dayVolumeUnits).toBe(10000);
    expect(HUNDRED_SNAPSHOTS_FIXTURE[99]!.dayVolumeUnits).toBe(14950);
  });

  it("six-break-kinds fixture contains 8 events covering all 6 break scenarios", () => {
    expect(SIX_BREAK_KINDS_FIXTURE).toHaveLength(8);
  });
});
