export interface ContractMetadata {
  readonly symbol: string;
  readonly expiry: string;
  readonly lotSizeUnits: number;
  readonly priceStep: number;
  readonly sessionStartIst: string;
  readonly sessionEndIst: string;
  readonly contractListDate: string;
}

export interface DepthLevel {
  readonly price: number;
  readonly quantityUnits: number;
}

export interface DepthSnapshot {
  readonly bids: readonly DepthLevel[];
  readonly asks: readonly DepthLevel[];
}

export interface Snapshot {
  readonly recordType: "Snapshot";
  readonly receiveTimeUtcMs: number;
  readonly arrivalNumber: number;
  readonly exchangeTimeUtcMs: number;
  readonly contract: ContractMetadata;
  readonly sessionId: string;
  readonly lastPrice: number;
  readonly lastFillQuantityUnits: number;
  readonly lastFillTimeUtcMs: number;
  readonly dayVolumeUnits: number;
  readonly openInterestUnits: number;
  readonly depth: DepthSnapshot;
  readonly counterId: string;
  readonly sourceSequence: number | null;
}

export interface Execution {
  readonly recordType: "Execution";
  readonly price: number;
  readonly quantityUnits: number;
  readonly exchangeTimeUtcMs: number;
  readonly sourceSequence: number;
  readonly side: "venue-tagged-buy" | "venue-tagged-sell" | "unknown";
}

export type QualityBreakKind =
  | "late_start"
  | "gap"
  | "reconnect"
  | "volume_reset"
  | "session_change"
  | "roll";

export interface QualityBreak {
  readonly recordType: "QualityBreak";
  readonly kind: QualityBreakKind;
  readonly startUtcMs: number;
  readonly endUtcMs: number;
  readonly volumeDuringBreakUnits: number | null;
  readonly volumeDuringBreakText: string;
  readonly sideLabel: "unknown";
  readonly priceLabel: "not_placed";
  readonly comparableCounters?: boolean;
}

export interface IntervalVolume {
  readonly recordType: "IntervalVolume";
  readonly quantityUnits: number;
  readonly fromExchangeTimeUtcMs: number;
  readonly toExchangeTimeUtcMs: number;
  readonly placement: "bar" | "edge";
  readonly barStartUtcMs: number | null;
  readonly sideLabel: "unknown";
  readonly priceLabel: "not_placed";
}

export interface ReconnectEvent {
  readonly recordType: "ReconnectEvent";
  readonly disconnectedAtUtcMs: number;
  readonly reconnectedAtUtcMs: number;
  readonly reason: string;
}

export type FeedEvent = Snapshot | ReconnectEvent;
