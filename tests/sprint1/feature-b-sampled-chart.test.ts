import { describe, expect, it } from "vitest";
import {
  IRREGULAR_FEED_NOTICE,
  convertUnitsToLots,
  createSnapshotOnlyAdapter,
  formatIstTime,
  runSyntheticReplay
} from "../../src/index.js";
import {
  CROSS_BAR_EDGE_FIXTURE,
  DEFAULT_RULE_VERSIONS,
  DEPTH_ONLY_AND_BAR_VOLUME_FIXTURE,
  EXPIRY_ROLL_FIXTURE,
  NIFTY_DEC_CONTRACT,
  NIFTY_NOV_CONTRACT,
  PRIMARY_EXPECTED_TOTALS,
  PRIMARY_SYNTHETIC_SNAPSHOTS,
  VOLUME_JUMP_MISSING_FILLS_FIXTURE
} from "../fixtures/synthetic-fixtures.js";

function runWithDefaults(events: typeof PRIMARY_SYNTHETIC_SNAPSHOTS) {
  return runSyntheticReplay(events, {
    adapter: createSnapshotOnlyAdapter(),
    barDurationSeconds: 60,
    gapThresholdSeconds: 5,
    ruleVersions: DEFAULT_RULE_VERSIONS,
    isSyntheticData: true
  });
}

describe("Feature B: Sampled price and volume chart (Screen 01 — F02, F03, F08–F10, SP-02, SP-03, SP-05–SP-07, SP-09, SP-18, SP-29)", () => {
  it("SP-02 / F02: displays one Nifty future and its expiry on screen; expiry roll resets baseline with 0 carried units", () => {
    const result = runWithDefaults(EXPIRY_ROLL_FIXTURE);

    expect(result.chart.contractSymbol).toBe(NIFTY_DEC_CONTRACT.symbol);
    expect(result.chart.expiry).toBe(NIFTY_DEC_CONTRACT.expiry);
    expect(result.chart.expiry).not.toBe(NIFTY_NOV_CONTRACT.expiry);

    const rollBreaks = result.breaks.filter((b) => b.kind === "roll");
    expect(rollBreaks).toHaveLength(1);

    // Expiry B had dayVolume 500 -> 600 (+100 units), with 0 units carried from Expiry A
    const totalDecBarUnits = result.chart.bars.reduce(
      (sum, bar) => sum + bar.volumeUnits,
      0
    );
    expect(totalDecBarUnits).toBe(100);
  });

  it("SP-03: converts units to lots using daily contract lot size (lot size 50, 150 units -> 3 lots)", () => {
    expect(convertUnitsToLots(150, 50)).toBe(3);
    expect(convertUnitsToLots(25450, 50)).toBe(509);
  });

  it("SP-05: snapshot where only depth changed adds 0 volume and does not recount last fill", () => {
    const result = runWithDefaults(DEPTH_ONLY_AND_BAR_VOLUME_FIXTURE);

    // Snapshot 1 (100) -> Snapshot 2 (115) = +15; Snapshot 3 (115, depth changed) = +0
    const totalBarUnits = result.chart.bars.reduce(
      (sum, bar) => sum + bar.volumeUnits,
      0
    );
    expect(totalBarUnits).toBe(15);
    expect(result.intervalVolumes).toHaveLength(1);
    expect(result.intervalVolumes[0]?.quantityUnits).toBe(15);
  });

  it("SP-06: interval volume goes to bar (+15) and 'not placed' (+15); no price row gets an allocation", () => {
    const result = runWithDefaults(DEPTH_ONLY_AND_BAR_VOLUME_FIXTURE);

    expect(result.chart.bars).toHaveLength(1);
    const bar = result.chart.bars[0]!;
    expect(bar.volumeUnits).toBe(15);
    expect(bar.notPlacedUnits).toBe(15);
    expect(bar.priceLabel).toBe("not_placed");
    expect(bar.sideLabel).toBe("unknown");

    for (const allocation of Object.values(bar.priceRowAllocations)) {
      expect(allocation).toBe("Not available");
    }
  });

  it("SP-07: volume jump (+300) with smaller last fill (75) adds +300 to bar and invents no price or side", () => {
    const result = runWithDefaults(VOLUME_JUMP_MISSING_FILLS_FIXTURE);

    expect(result.chart.bars).toHaveLength(1);
    const bar = result.chart.bars[0]!;
    expect(bar.volumeUnits).toBe(300);
    expect(bar.notPlacedUnits).toBe(300);
    expect(bar.priceLabel).toBe("not_placed");
    expect(bar.sideLabel).toBe("unknown");

    for (const allocation of Object.values(bar.priceRowAllocations)) {
      expect(allocation).toBe("Not available");
    }
  });

  it("SP-09 / F08: every displayed number carries both sideLabel and priceLabel; quote list is 'Sampled quote history' and never 'tape'", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);

    expect(result.chart.allNumbers.length).toBeGreaterThan(0);
    for (const num of result.chart.allNumbers) {
      expect(["venue-tagged", "inferred", "unknown"]).toContain(num.sideLabel);
      expect(["exact", "not_placed"]).toContain(num.priceLabel);
    }

    expect(result.chart.quoteHistoryTitle).toBe("Sampled quote history");
    expect(result.chart.visibleScreenText.toLowerCase()).not.toContain("tape");
  });

  it("SP-18 / F10: cross-bar-edge interval (09:15:59 -> 09:16:01 IST, +20) goes to edge volume, not to either bar, and shows irregular feed notice", () => {
    const result = runWithDefaults(CROSS_BAR_EDGE_FIXTURE);

    const bar0915 = result.chart.bars.find((b) => b.barStartIst === "09:15:00");
    const bar0916 = result.chart.bars.find((b) => b.barStartIst === "09:16:00");

    expect(bar0915?.volumeUnits ?? 0).toBe(0);
    expect(bar0916?.volumeUnits ?? 0).toBe(0);
    expect(result.chart.edgeVolumeUnits).toBe(20);
    expect(result.chart.irregularFeedNotice).toBe(IRREGULAR_FEED_NOTICE);
  });

  it("SP-29 / F03: formats all screen times in IST (03:45:00 UTC -> 09:15:00)", () => {
    const utcMs = Date.UTC(2026, 10, 22, 3, 45, 0, 0);
    expect(formatIstTime(utcMs)).toBe("09:15:00");
  });

  it("computes exact known bar, break, edge, and not-seen totals on the primary deterministic fixture", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);

    expect(result.dailyReconciliation.barUnits).toBe(
      PRIMARY_EXPECTED_TOTALS.barUnits
    );
    expect(result.dailyReconciliation.breakUnits).toBe(
      PRIMARY_EXPECTED_TOTALS.breakUnits
    );
    expect(result.dailyReconciliation.edgeUnits).toBe(
      PRIMARY_EXPECTED_TOTALS.edgeUnits
    );
    expect(result.dailyReconciliation.notSeenUnits).toBe(
      PRIMARY_EXPECTED_TOTALS.notSeenUnits
    );
    expect(result.dailyReconciliation.lastDayVolumeUnits).toBe(
      PRIMARY_EXPECTED_TOTALS.lastDayVolumeUnits
    );
    expect(result.dailyReconciliation.differenceUnits).toBe(0);
  });
});
