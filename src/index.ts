import type {
  EngineOptions,
  EngineRunResult,
  FeedAdapter,
  OrderFlowEngine
} from "./contracts/engine.js";
import type {
  PermissionGate,
  PermissionRecord
} from "./contracts/permissions.js";
import type { FeedEvent } from "./contracts/records.js";

export * from "./contracts/capabilities.js";
export * from "./contracts/engine.js";
export * from "./contracts/permissions.js";
export * from "./contracts/records.js";

export class NotImplementedError extends Error {
  constructor(symbolName: string) {
    super(
      `[RED PROOF] ${symbolName} is not implemented yet. Sprint 1 tests are locked before implementation.`
    );
    this.name = "NotImplementedError";
  }
}

export interface PermissionGateOptions {
  readonly initialRecords?: readonly PermissionRecord[];
  readonly dataDir?: string;
  readonly secrets?: Readonly<Record<string, string>>;
}

export function createPermissionGate(
  _options?: PermissionGateOptions
): PermissionGate {
  throw new NotImplementedError("createPermissionGate");
}

export function createSnapshotOnlyAdapter(): FeedAdapter {
  throw new NotImplementedError("createSnapshotOnlyAdapter");
}

export function createOrderFlowEngine(_options: EngineOptions): OrderFlowEngine {
  throw new NotImplementedError("createOrderFlowEngine");
}

export function runLiveStream(
  _events: readonly FeedEvent[],
  _options: EngineOptions
): EngineRunResult {
  throw new NotImplementedError("runLiveStream");
}

export function runSyntheticReplay(
  _events: readonly FeedEvent[],
  _options: EngineOptions
): EngineRunResult {
  throw new NotImplementedError("runSyntheticReplay");
}

export function formatIstTime(_utcMs: number): string {
  throw new NotImplementedError("formatIstTime");
}

export function convertUnitsToLots(
  _units: number,
  _lotSizeUnits: number
): number {
  throw new NotImplementedError("convertUnitsToLots");
}

export function inspectMarketDataDiskBytes(_dataDir: string): number {
  throw new NotImplementedError("inspectMarketDataDiskBytes");
}
