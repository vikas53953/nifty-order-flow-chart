export interface FeedCapabilities {
  readonly c1ContractIdentity: boolean;
  readonly c2LastPrice: boolean;
  readonly c3DayVolume: boolean;
  readonly c4OpenInterest: boolean;
  readonly c5RestingDepth5Levels: boolean;
  readonly c6ExchangeTime: boolean;
  readonly c7EachTradeExact: boolean;
  readonly c8VenueTradeSide: boolean;
  readonly c9SourceSequence: boolean;
  readonly c10TickHistory: boolean;
}

export type SideLabel = "venue-tagged" | "inferred" | "unknown";
export type PriceLabel = "exact" | "not_placed";

export interface LabeledNumber {
  readonly key: string;
  readonly value: number;
  readonly unit: "lots" | "units" | "price";
  readonly sideLabel: SideLabel;
  readonly priceLabel: PriceLabel;
  readonly sampled: boolean;
}

export type GatedOutputKey =
  | "footprint_cells"
  | "delta"
  | "cvd"
  | "imbalance"
  | "price_profile"
  | "poc"
  | "tape";

export const NOT_AVAILABLE_ON_THIS_FEED = "Not available on this feed" as const;
export const ACCURACY_NOT_MEASURED = "Accuracy: not measured" as const;
export const NO_SEQUENCE_WARNING =
  "This feed has no sequence number. A lost update cannot be detected." as const;
export const IRREGULAR_FEED_NOTICE =
  "The feed is irregular. Bar volume has no fixed error bound." as const;
export const VOLUME_DURING_BREAK_UNAVAILABLE =
  "Volume during break: unavailable" as const;
