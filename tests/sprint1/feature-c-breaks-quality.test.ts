import { describe, expect, it } from "vitest";
import {
  ACCURACY_NOT_MEASURED,
  NO_SEQUENCE_WARNING,
  NOT_AVAILABLE_ON_THIS_FEED,
  VOLUME_DURING_BREAK_UNAVAILABLE,
  createSnapshotOnlyAdapter,
  runSyntheticReplay,
  type FeedEvent,
  type GatedOutputKey
} from "../../src/index.js";
import {
  DEFAULT_RULE_VERSIONS,
  PRIMARY_EXPECTED_TOTALS,
  PRIMARY_SYNTHETIC_SNAPSHOTS,
  RECONNECT_COMPARABLE_FIXTURE,
  RECONNECT_NON_COMPARABLE_FIXTURE,
  SIX_BREAK_KINDS_FIXTURE
} from "../fixtures/synthetic-fixtures.js";

function runWithDefaults(events: readonly FeedEvent[]) {
  return runSyntheticReplay(events, {
    adapter: createSnapshotOnlyAdapter(),
    barDurationSeconds: 60,
    gapThresholdSeconds: 5,
    ruleVersions: DEFAULT_RULE_VERSIONS,
    isSyntheticData: true
  });
}

describe("Feature C: Breaks and data quality (Screen 03 — F04, F05, SP-08, SP-10, SP-12 to SP-17)", () => {
  it("SP-08: gated footprint outputs show 'Not available on this feed' on a snapshot-only feed and never show 0 or empty string", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);
    const gatedOutputs: readonly GatedOutputKey[] = [
      "footprint_cells",
      "delta",
      "cvd",
      "imbalance",
      "price_profile",
      "poc",
      "tape"
    ];

    for (const key of gatedOutputs) {
      const value = result.quality.unavailableOutputs[key];
      expect(value).toBe(NOT_AVAILABLE_ON_THIS_FEED);
      expect(value).not.toBe("0");
      expect(value).not.toBe("");
    }
  });

  it("SP-10 / F05: quality panel displays coverage percent alongside 'Accuracy: not measured'", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);

    expect(result.quality.coveragePercent).toBeGreaterThanOrEqual(0);
    expect(result.quality.coveragePercent).toBeLessThanOrEqual(100);
    expect(result.quality.accuracyNotice).toBe(ACCURACY_NOT_MEASURED);
  });

  it("SP-12 / F04: stores and marks all 6 break kinds (late_start, gap, reconnect, volume_reset, session_change, roll)", () => {
    const result = runWithDefaults(SIX_BREAK_KINDS_FIXTURE);

    expect(result.quality.breakCount).toBe(6);
    expect(result.breaks).toHaveLength(6);

    const kinds = new Set(result.breaks.map((b) => b.kind));
    expect(kinds).toEqual(
      new Set([
        "late_start",
        "gap",
        "reconnect",
        "volume_reset",
        "session_change",
        "roll"
      ])
    );
  });

  it("SP-12: missing-quote gap (09:15:06 to 09:15:14 IST) breaks the price line into 2 segments and marks 'No data'", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);

    expect(result.chart.priceSegments).toHaveLength(
      PRIMARY_EXPECTED_TOTALS.priceSegmentCount
    );
    expect(result.chart.gapMarkers).toHaveLength(1);
    expect(result.chart.gapMarkers[0]?.startIst).toBe(
      PRIMARY_EXPECTED_TOTALS.gapStartIst
    );
    expect(result.chart.gapMarkers[0]?.endIst).toBe(
      PRIMARY_EXPECTED_TOTALS.gapEndIst
    );
    expect(result.chart.gapMarkers[0]?.label).toBe("No data");
  });

  it("SP-13: comparable reconnect holds break delta (+500) on the break as 'not placed, no side' with no bar/price allocation", () => {
    const result = runWithDefaults(RECONNECT_COMPARABLE_FIXTURE);
    const reconnect = result.breaks.find((b) => b.kind === "reconnect");

    expect(reconnect).toBeDefined();
    expect(reconnect?.comparableCounters).toBe(true);
    expect(reconnect?.volumeDuringBreakUnits).toBe(500);
    expect(reconnect?.priceLabel).toBe("not_placed");
    expect(reconnect?.sideLabel).toBe("unknown");
  });

  it("SP-13: non-comparable reconnect starts a fresh baseline and shows 'Volume during break: unavailable'", () => {
    const result = runWithDefaults(RECONNECT_NON_COMPARABLE_FIXTURE);
    const reconnect = result.breaks.find((b) => b.kind === "reconnect");

    expect(reconnect).toBeDefined();
    expect(reconnect?.comparableCounters).toBe(false);
    expect(reconnect?.volumeDuringBreakUnits).toBeNull();
    expect(reconnect?.volumeDuringBreakText).toBe(
      VOLUME_DURING_BREAK_UNAVAILABLE
    );
  });

  it("SP-14: volume reset (41,000 -> 200), session change, and roll start fresh baselines and never produce a negative volume", () => {
    const result = runWithDefaults(SIX_BREAK_KINDS_FIXTURE);

    for (const iv of result.intervalVolumes) {
      expect(iv.quantityUnits).toBeGreaterThanOrEqual(0);
    }
    for (const bar of result.chart.bars) {
      expect(bar.volumeUnits).toBeGreaterThanOrEqual(0);
    }

    const resetBreak = result.breaks.find((b) => b.kind === "volume_reset");
    expect(resetBreak).toBeDefined();
  });

  it("SP-15: late start at day volume 40,000 creates no initial IntervalVolume and shows 'Not seen: 40,000'", () => {
    const result = runWithDefaults(SIX_BREAK_KINDS_FIXTURE);

    expect(result.quality.notSeenUnits).toBe(40000);
    expect(result.quality.notSeenLabel).toBe("Not seen: 40,000");

    const lateStartBreak = result.breaks.find((b) => b.kind === "late_start");
    expect(lateStartBreak).toBeDefined();
  });

  it("SP-16: duplicate tick at 09:15:04 IST adds 0 volume and increments repeat count to 1", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);

    expect(result.quality.repeatCount).toBe(
      PRIMARY_EXPECTED_TOTALS.duplicateTicks
    );
    expect(result.dailyReconciliation.barUnits).toBe(
      PRIMARY_EXPECTED_TOTALS.barUnits
    );
  });

  it("SP-17: feed without source sequence displays the exact 'no sequence number' warning", () => {
    const result = runWithDefaults(PRIMARY_SYNTHETIC_SNAPSHOTS);

    expect(result.quality.capabilities.c9SourceSequence).toBe(false);
    expect(result.quality.sequenceWarning).toBe(NO_SEQUENCE_WARNING);
  });
});
