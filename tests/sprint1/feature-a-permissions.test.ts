import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  ALL_PERMISSION_SWITCHES,
  createPermissionGate,
  createSnapshotOnlyAdapter,
  inspectMarketDataDiskBytes,
  runSyntheticReplay,
  type PermissionRecord
} from "../../src/index.js";
import {
  DEFAULT_RULE_VERSIONS,
  PRIMARY_SYNTHETIC_SNAPSHOTS
} from "../fixtures/synthetic-fixtures.js";

describe("Feature A: Permissions first (Screen 04 — F07, SP-01, SP-24, SP-26)", () => {
  it("SP-24 / F07: opens on the permission screen only with all five switches OFF and no market data visible", () => {
    const gate = createPermissionGate();
    const state = gate.getState();

    expect(state.activeScreen).toBe("permissions");
    expect(state.marketDataVisible).toBe(false);

    for (const switchId of ALL_PERMISSION_SWITCHES) {
      expect(state.switches[switchId].enabled).toBe(false);
      expect(state.switches[switchId].statusLabel).toBe("UNVERIFIED");
      expect(state.switches[switchId].record).toBeNull();
    }

    expect(gate.canAccessScreen("workspace", false)).toBe(false);
  });

  it("SP-24: refuses to enable any switch without a complete permission record (source, date, wording)", () => {
    const gate = createPermissionGate();

    const afterNull = gate.tryEnableSwitch("display", null);
    expect(afterNull.switches.display.enabled).toBe(false);

    const incompleteRecord: PermissionRecord = {
      switchId: "recording",
      source: "",
      recordedDateIso: "2026-11-22",
      wording: ""
    };
    const afterIncomplete = gate.tryEnableSwitch("recording", incompleteRecord);
    expect(afterIncomplete.switches.recording.enabled).toBe(false);
  });

  it("SP-24: enables only the switch that receives a valid permission record and keeps the other four OFF", () => {
    const gate = createPermissionGate();
    const validRecord: PermissionRecord = {
      switchId: "display",
      source: "Broker terms v1.0",
      recordedDateIso: "2026-11-22",
      wording: "Private display on client's own screen permitted."
    };

    const next = gate.tryEnableSwitch("display", validRecord);
    expect(next.switches.display.enabled).toBe(true);
    expect(next.switches.display.statusLabel).toBe("RECORDED");
    expect(next.switches.display.record).toEqual(validRecord);

    expect(next.switches.recording.enabled).toBe(false);
    expect(next.switches.replay_recorded.enabled).toBe(false);
    expect(next.switches.estimates.enabled).toBe(false);
    expect(next.switches.export.enabled).toBe(false);
  });

  it("SP-24: writes 0 bytes of market data to disk after a simulated session when recording is OFF", () => {
    const dataDir = mkdtempSync(join(tmpdir(), "nifty-chart-sprint1-"));
    try {
      const adapter = createSnapshotOnlyAdapter();
      runSyntheticReplay(PRIMARY_SYNTHETIC_SNAPSHOTS, {
        adapter,
        barDurationSeconds: 60,
        gapThresholdSeconds: 5,
        ruleVersions: DEFAULT_RULE_VERSIONS,
        isSyntheticData: true,
        dataDir
      });

      expect(inspectMarketDataDiskBytes(dataDir)).toBe(0);
    } finally {
      rmSync(dataDir, { recursive: true, force: true });
    }
  });

  it("SP-24: hides export controls completely when export switch is OFF", () => {
    const gate = createPermissionGate();
    const state = gate.getState();

    expect(state.switches.export.enabled).toBe(false);
    expect(state.exportControlPresent).toBe(false);
  });

  it("SP-26: keeps secrets out of logs and makes zero outbound network calls in simulated Sprint 1 mode", () => {
    const fakeKey = "SECRET_TEST_BROKER_KEY_99999";
    const fakeToken = "SECRET_TEST_ACCESS_TOKEN_88888";
    const gate = createPermissionGate({
      secrets: { apiKey: fakeKey, accessToken: fakeToken }
    });

    const joinedLogs = gate.getLogs().join("\n");
    expect(joinedLogs).not.toContain(fakeKey);
    expect(joinedLogs).not.toContain(fakeToken);
    expect(gate.getState().outboundHosts).toEqual([]);
  });

  it("SP-01: snapshot-only adapter is strictly read-only and exposes no order placement, modify, or cancel methods", () => {
    const adapter = createSnapshotOnlyAdapter() as unknown as Record<
      string,
      unknown
    >;

    expect(adapter["placeOrder"]).toBeUndefined();
    expect(adapter["modifyOrder"]).toBeUndefined();
    expect(adapter["cancelOrder"]).toBeUndefined();
    expect(adapter["submitOrder"]).toBeUndefined();
  });
});
