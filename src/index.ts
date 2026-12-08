export * from "./contracts/capabilities.js";
export * from "./contracts/engine.js";
export * from "./contracts/permissions.js";
export * from "./contracts/records.js";

export { createSnapshotOnlyAdapter } from "./core/adapter.js";
export {
  createOrderFlowEngine,
  runLiveStream,
  runSyntheticReplay
} from "./core/engine.js";
export { convertUnitsToLots, formatIstTime } from "./core/helpers.js";
export {
  createPermissionGate,
  type PermissionGateOptions
} from "./core/permissions.js";
export { inspectMarketDataDiskBytes } from "./node/disk.js";

export class NotImplementedError extends Error {
  constructor(symbolName: string) {
    super(
      `[RED PROOF] ${symbolName} is not implemented yet. Sprint 1 tests are locked before implementation.`
    );
    this.name = "NotImplementedError";
  }
}
