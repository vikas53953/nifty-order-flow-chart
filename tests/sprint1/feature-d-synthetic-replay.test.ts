import { describe, expect, it } from "vitest";
import {
  createSnapshotOnlyAdapter,
  runLiveStream,
  runSyntheticReplay
} from "../../src/index.js";
import {
  DEFAULT_RULE_VERSIONS,
  HUNDRED_SNAPSHOTS_FIXTURE,
  PRIMARY_SYNTHETIC_SNAPSHOTS,
  UPDATED_RULE_VERSIONS
} from "../fixtures/synthetic-fixtures.js";

describe("Feature D: Made-up data replay (Screen 05 — F24, SP-04, SP-20, SP-21)", () => {
  it("SP-04: 100 made-up snapshots through a snapshot-only adapter produce 0 Execution records", () => {
    const result = runSyntheticReplay(HUNDRED_SNAPSHOTS_FIXTURE, {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: DEFAULT_RULE_VERSIONS,
      isSyntheticData: true
    });

    expect(result.snapshots).toHaveLength(100);
    expect(result.executions).toHaveLength(0);
  });

  it("F24: synthetic replay clearly displays the 'Made-up data' label without any broker connection", () => {
    const result = runSyntheticReplay(PRIMARY_SYNTHETIC_SNAPSHOTS, {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: DEFAULT_RULE_VERSIONS,
      isSyntheticData: true
    });

    expect(result.chart.dataSourceLabel).toBe("Made-up data");
  });

  it("SP-20: running the same fixture live one message at a time and as a replay produces identical bars, breaks, and interval volumes", () => {
    const options = {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: DEFAULT_RULE_VERSIONS,
      isSyntheticData: true
    } as const;

    const livePrimary = runLiveStream(PRIMARY_SYNTHETIC_SNAPSHOTS, options);
    const replayPrimary = runSyntheticReplay(
      PRIMARY_SYNTHETIC_SNAPSHOTS,
      options
    );
    expect(replayPrimary).toEqual(livePrimary);

    const liveHundred = runLiveStream(HUNDRED_SNAPSHOTS_FIXTURE, options);
    const replayHundred = runSyntheticReplay(
      HUNDRED_SNAPSHOTS_FIXTURE,
      options
    );
    expect(replayHundred).toEqual(liveHundred);
  });

  it("SP-20 / SP-21: stores all 5 calculation rule names and versions on the result and displays them on screen", () => {
    const result = runSyntheticReplay(PRIMARY_SYNTHETIC_SNAPSHOTS, {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: DEFAULT_RULE_VERSIONS,
      isSyntheticData: true
    });

    expect(result.ruleVersions).toEqual(DEFAULT_RULE_VERSIONS);
    expect(result.chart.ruleVersions).toEqual(DEFAULT_RULE_VERSIONS);
    expect(result.ruleVersions.barEdge.version).toBe("1.0.0");
    expect(result.ruleVersions.rowSize.version).toBe("1.0.0");
    expect(result.ruleVersions.imbalanceCompare.version).toBe("0.0.0");
    expect(result.ruleVersions.valueArea.version).toBe("0.0.0");
    expect(result.ruleVersions.estimateRule.version).toBe("0.0.0");
  });

  it("SP-21: updating a rule version changes the new result while preserving the old result's version", () => {
    const oldResult = runSyntheticReplay(PRIMARY_SYNTHETIC_SNAPSHOTS, {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: DEFAULT_RULE_VERSIONS,
      isSyntheticData: true
    });

    const newResult = runSyntheticReplay(PRIMARY_SYNTHETIC_SNAPSHOTS, {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: UPDATED_RULE_VERSIONS,
      isSyntheticData: true
    });

    expect(oldResult.ruleVersions.rulesetVersion).toBe("r0.2");
    expect(oldResult.ruleVersions.barEdge.version).toBe("1.0.0");
    expect(newResult.ruleVersions.rulesetVersion).toBe("r0.3");
    expect(newResult.ruleVersions.barEdge.version).toBe("1.1.0");
  });
});
