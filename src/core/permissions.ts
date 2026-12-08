import {
  ALL_PERMISSION_SWITCHES,
  type ActiveScreen,
  type PermissionGate,
  type PermissionGateSnapshot,
  type PermissionRecord,
  type PermissionSwitchId,
  type PermissionSwitchState
} from "../contracts/permissions.js";

export interface PermissionGateOptions {
  readonly initialRecords?: readonly PermissionRecord[];
  readonly dataDir?: string;
  readonly secrets?: Readonly<Record<string, string>>;
}

function isValidPermissionRecord(
  switchId: PermissionSwitchId,
  record: PermissionRecord | null
): record is PermissionRecord {
  if (record === null) {
    return false;
  }
  return (
    record.switchId === switchId &&
    record.source.trim().length > 0 &&
    record.recordedDateIso.trim().length > 0 &&
    record.wording.trim().length > 0
  );
}

export function createPermissionGate(
  options?: PermissionGateOptions
): PermissionGate {
  const switches: Record<PermissionSwitchId, PermissionSwitchState> = {
    display: { id: "display", enabled: false, statusLabel: "UNVERIFIED", record: null },
    recording: { id: "recording", enabled: false, statusLabel: "UNVERIFIED", record: null },
    replay_recorded: {
      id: "replay_recorded",
      enabled: false,
      statusLabel: "UNVERIFIED",
      record: null
    },
    estimates: { id: "estimates", enabled: false, statusLabel: "UNVERIFIED", record: null },
    export: { id: "export", enabled: false, statusLabel: "UNVERIFIED", record: null }
  };

  const secretValues: string[] = [];
  if (options?.secrets) {
    for (const val of Object.values(options.secrets)) {
      if (val.length > 0) {
        secretValues.push(val);
      }
    }
  }

  const logs: string[] = [];

  function appendLog(message: string): void {
    let safe = message;
    for (const secret of secretValues) {
      if (safe.includes(secret)) {
        safe = safe.split(secret).join("[REDACTED]");
      }
    }
    logs.push(safe);
  }

  appendLog("Permission gate initialized on permissions screen with all 5 switches OFF.");
  if (options?.secrets) {
    const keyCount = Object.keys(options.secrets).length;
    appendLog(`Loaded ${keyCount} redacted credential placeholder(s); values suppressed.`);
  }

  function buildSnapshot(): PermissionGateSnapshot {
    const switchesCopy: Record<PermissionSwitchId, PermissionSwitchState> = {
      display: { ...switches.display },
      recording: { ...switches.recording },
      replay_recorded: { ...switches.replay_recorded },
      estimates: { ...switches.estimates },
      export: { ...switches.export }
    };

    return {
      activeScreen: "permissions",
      switches: switchesCopy,
      marketDataVisible: false,
      exportControlPresent: switches.export.enabled,
      diskMarketDataBytes: 0,
      outboundHosts: []
    };
  }

  function applyRecord(
    switchId: PermissionSwitchId,
    record: PermissionRecord | null
  ): PermissionGateSnapshot {
    if (switchId === "estimates") {
      appendLog(
        `Denied enabling switch "estimates": locked OFF in Sprint 1 (observed values only, Decision D1).`
      );
      return buildSnapshot();
    }

    if (!isValidPermissionRecord(switchId, record)) {
      appendLog(
        `Denied enabling switch "${switchId}": missing source, recordedDateIso, or wording.`
      );
      return buildSnapshot();
    }

    const storedRecord: PermissionRecord = {
      switchId: record.switchId,
      source: record.source.trim(),
      recordedDateIso: record.recordedDateIso.trim(),
      wording: record.wording.trim()
    };

    switches[switchId] = {
      id: switchId,
      enabled: true,
      statusLabel: "RECORDED",
      record: storedRecord
    };

    appendLog(
      `Enabled switch "${switchId}" from source "${storedRecord.source}" (${storedRecord.recordedDateIso}).`
    );
    return buildSnapshot();
  }

  if (options?.initialRecords) {
    for (const record of options.initialRecords) {
      if (ALL_PERMISSION_SWITCHES.includes(record.switchId)) {
        applyRecord(record.switchId, record);
      }
    }
  }

  return {
    getState(): PermissionGateSnapshot {
      return buildSnapshot();
    },

    tryEnableSwitch(
      switchId: PermissionSwitchId,
      record: PermissionRecord | null
    ): PermissionGateSnapshot {
      return applyRecord(switchId, record);
    },

    canAccessScreen(screen: ActiveScreen, isSyntheticData: boolean): boolean {
      if (screen === "permissions") {
        return true;
      }
      if (isSyntheticData) {
        return true;
      }
      if (screen === "replay") {
        return switches.display.enabled && switches.replay_recorded.enabled;
      }
      return switches.display.enabled;
    },

    getLogs(): readonly string[] {
      return [...logs];
    }
  };
}
