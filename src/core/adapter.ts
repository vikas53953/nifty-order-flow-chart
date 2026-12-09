import type { FeedCapabilities } from "../contracts/capabilities.js";
import type { FeedAdapter } from "../contracts/engine.js";
import type { Execution, FeedEvent, Snapshot } from "../contracts/records.js";

const SNAPSHOT_ONLY_CAPABILITIES: FeedCapabilities = Object.freeze({
  c1ContractIdentity: true,
  c2LastPrice: true,
  c3DayVolume: true,
  c4OpenInterest: true,
  c5RestingDepth5Levels: true,
  c6ExchangeTime: true,
  c7EachTradeExact: false,
  c8VenueTradeSide: false,
  c9SourceSequence: false,
  c10TickHistory: false
});

export function createSnapshotOnlyAdapter(): FeedAdapter {
  return Object.freeze({
    feedType: "Snapshot-only",
    capabilities: SNAPSHOT_ONLY_CAPABILITIES,
    ingest(rawEvents: readonly FeedEvent[]) {
      const snapshots: Snapshot[] = [];
      const executions: Execution[] = [];
      const events: FeedEvent[] = [];

      for (const event of rawEvents) {
        events.push(event);
        if (event.recordType === "Snapshot") {
          snapshots.push(event);
        }
      }

      return {
        snapshots,
        executions,
        events
      };
    }
  });
}
