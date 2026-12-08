import type {
  FeedCapabilities,
  GatedOutputKey,
  LabeledNumber,
  PriceLabel,
  SideLabel
} from "./capabilities.js";
import type {
  ContractMetadata,
  Execution,
  FeedEvent,
  IntervalVolume,
  QualityBreak,
  Snapshot
} from "./records.js";

export interface NamedRuleVersion {
  readonly name: string;
  readonly version: string;
}

export interface RuleVersionSet {
  readonly rulesetVersion: string;
  readonly barEdge: NamedRuleVersion;
  readonly rowSize: NamedRuleVersion;
  readonly imbalanceCompare: NamedRuleVersion;
  readonly valueArea: NamedRuleVersion;
  readonly estimateRule: NamedRuleVersion;
}

export interface PricePoint {
  readonly exchangeTimeUtcMs: number;
  readonly exchangeTimeIst: string;
  readonly price: number;
  readonly sideLabel: SideLabel;
  readonly priceLabel: PriceLabel;
}

export interface PriceSegment {
  readonly points: readonly PricePoint[];
}

export interface GapMarker {
  readonly startUtcMs: number;
  readonly endUtcMs: number;
  readonly startIst: string;
  readonly endIst: string;
  readonly label: "No data";
}

export interface VolumeBar {
  readonly barStartUtcMs: number;
  readonly barStartIst: string;
  readonly barEndIst: string;
  readonly volumeUnits: number;
  readonly volumeLots: number;
  readonly notPlacedUnits: number;
  readonly sideLabel: SideLabel;
  readonly priceLabel: PriceLabel;
  readonly priceRowAllocations: Readonly<Record<string, "Not available">>;
  readonly state: "observed" | "no_data";
}

export interface QualityPanelViewModel {
  readonly feedType: string;
  readonly capabilities: FeedCapabilities;
  readonly snapshotCount: number;
  readonly repeatCount: number;
  readonly breaks: readonly QualityBreak[];
  readonly breakCount: number;
  readonly notSeenUnits: number;
  readonly notSeenLabel: string;
  readonly coveragePercent: number;
  readonly accuracyNotice: string;
  readonly sequenceWarning: string | null;
  readonly unavailableOutputs: Readonly<Record<GatedOutputKey, string>>;
}

export interface ChartScreenViewModel {
  readonly contractSymbol: string;
  readonly expiry: string;
  readonly lotSizeUnits: number;
  readonly dataSourceLabel: "Made-up data" | "Live feed";
  readonly irregularFeedNotice: string;
  readonly quoteHistoryTitle: string;
  readonly visibleScreenText: string;
  readonly priceSegments: readonly PriceSegment[];
  readonly gapMarkers: readonly GapMarker[];
  readonly bars: readonly VolumeBar[];
  readonly edgeVolumeUnits: number;
  readonly edgeVolumeLots: number;
  readonly allNumbers: readonly LabeledNumber[];
  readonly ruleVersions: RuleVersionSet;
}

export interface DailyReconciliation {
  readonly barUnits: number;
  readonly edgeUnits: number;
  readonly breakUnits: number;
  readonly notSeenUnits: number;
  readonly lastDayVolumeUnits: number;
  readonly differenceUnits: number;
}

export interface EngineRunResult {
  readonly contract: ContractMetadata;
  readonly ruleVersions: RuleVersionSet;
  readonly snapshots: readonly Snapshot[];
  readonly executions: readonly Execution[];
  readonly breaks: readonly QualityBreak[];
  readonly intervalVolumes: readonly IntervalVolume[];
  readonly chart: ChartScreenViewModel;
  readonly quality: QualityPanelViewModel;
  readonly dailyReconciliation: DailyReconciliation;
}

export interface FeedAdapter {
  readonly feedType: string;
  readonly capabilities: FeedCapabilities;
  ingest(rawEvents: readonly FeedEvent[]): {
    readonly snapshots: readonly Snapshot[];
    readonly executions: readonly Execution[];
    readonly events: readonly FeedEvent[];
  };
}

export interface EngineOptions {
  readonly adapter: FeedAdapter;
  readonly barDurationSeconds: number;
  readonly gapThresholdSeconds: number;
  readonly ruleVersions: RuleVersionSet;
  readonly isSyntheticData: boolean;
  readonly dataDir?: string;
}

export interface OrderFlowEngine {
  pushEvent(event: FeedEvent): void;
  getResult(): EngineRunResult;
}
