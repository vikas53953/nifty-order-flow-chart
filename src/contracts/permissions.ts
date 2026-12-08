export type PermissionSwitchId =
  | "display"
  | "recording"
  | "replay_recorded"
  | "estimates"
  | "export";

export const ALL_PERMISSION_SWITCHES: readonly PermissionSwitchId[] = [
  "display",
  "recording",
  "replay_recorded",
  "estimates",
  "export"
] as const;

export interface PermissionRecord {
  readonly switchId: PermissionSwitchId;
  readonly source: string;
  readonly recordedDateIso: string;
  readonly wording: string;
}

export interface PermissionSwitchState {
  readonly id: PermissionSwitchId;
  readonly enabled: boolean;
  readonly statusLabel: "UNVERIFIED" | "RECORDED";
  readonly record: PermissionRecord | null;
}

export type ActiveScreen = "permissions" | "workspace" | "breaks" | "replay";

export interface PermissionGateSnapshot {
  readonly activeScreen: ActiveScreen;
  readonly switches: Readonly<Record<PermissionSwitchId, PermissionSwitchState>>;
  readonly marketDataVisible: boolean;
  readonly exportControlPresent: boolean;
  readonly diskMarketDataBytes: number;
  readonly outboundHosts: readonly string[];
}

export interface PermissionGate {
  getState(): PermissionGateSnapshot;
  tryEnableSwitch(
    switchId: PermissionSwitchId,
    record: PermissionRecord | null
  ): PermissionGateSnapshot;
  canAccessScreen(screen: ActiveScreen, isSyntheticData: boolean): boolean;
  getLogs(): readonly string[];
}
