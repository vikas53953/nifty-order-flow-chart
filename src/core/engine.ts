import {
  ACCURACY_NOT_MEASURED,
  IRREGULAR_FEED_NOTICE,
  NO_SEQUENCE_WARNING,
  NOT_AVAILABLE_ON_THIS_FEED,
  VOLUME_DURING_BREAK_UNAVAILABLE,
  type GatedOutputKey,
  type LabeledNumber
} from "../contracts/capabilities.js";
import type {
  ChartScreenViewModel,
  DailyReconciliation,
  EngineOptions,
  EngineRunResult,
  GapMarker,
  OrderFlowEngine,
  PricePoint,
  PriceSegment,
  QualityPanelViewModel,
  RuleVersionSet,
  VolumeBar
} from "../contracts/engine.js";
import type {
  ContractMetadata,
  Execution,
  FeedEvent,
  IntervalVolume,
  QualityBreak,
  ReconnectEvent,
  Snapshot
} from "../contracts/records.js";
import {
  convertUnitsToLots,
  formatIstTime,
  formatNumber,
  getIstBarStartUtcMs
} from "./helpers.js";

const DEFAULT_EMPTY_CONTRACT: ContractMetadata = {
  symbol: "NIFTY",
  expiry: "",
  lotSizeUnits: 50,
  priceStep: 0.05,
  sessionStartIst: "09:15:00",
  sessionEndIst: "15:30:00",
  contractListDate: ""
};

interface MutableBar {
  readonly barStartUtcMs: number;
  readonly barStartIst: string;
  readonly barEndIst: string;
  volumeUnits: number;
  notPlacedUnits: number;
  readonly priceRowAllocations: Record<string, "Not available">;
  state: "observed" | "no_data";
}

function cloneRuleVersions(rules: RuleVersionSet): RuleVersionSet {
  return {
    rulesetVersion: rules.rulesetVersion,
    barEdge: { ...rules.barEdge },
    rowSize: { ...rules.rowSize },
    imbalanceCompare: { ...rules.imbalanceCompare },
    valueArea: { ...rules.valueArea },
    estimateRule: { ...rules.estimateRule }
  };
}

function buildUnavailableOutputs(
  options: EngineOptions
): Readonly<Record<GatedOutputKey, string>> {
  const caps = options.adapter.capabilities;
  const fullTapeAvailable = caps.c7EachTradeExact && caps.c8VenueTradeSide;
  const text = fullTapeAvailable ? "Available" : NOT_AVAILABLE_ON_THIS_FEED;
  return {
    footprint_cells: text,
    delta: text,
    cvd: text,
    imbalance: text,
    price_profile: text,
    poc: text,
    tape: text
  };
}

export function createOrderFlowEngine(options: EngineOptions): OrderFlowEngine {
  const frozenRuleVersions = cloneRuleVersions(options.ruleVersions);
  const barDurationMs = options.barDurationSeconds * 1000;

  const snapshots: Snapshot[] = [];
  const executions: Execution[] = [];
  const breaks: QualityBreak[] = [];
  const intervalVolumes: IntervalVolume[] = [];

  let activeContract: ContractMetadata = DEFAULT_EMPTY_CONTRACT;
  let prevSnapshot: Snapshot | null = null;
  let pendingReconnect: ReconnectEvent | null = null;

  let repeatCount = 0;
  let initialLateStartNotSeenUnits = 0;
  let hasInitialLateStart = false;

  // Active contract chart & reconciliation state (reset on expiry roll)
  let activeBars = new Map<number, MutableBar>();
  let activeSegments: PricePoint[][] = [];
  let activeGapMarkers: GapMarker[] = [];
  let activeBarUnits = 0;
  let activeEdgeUnits = 0;
  let activeBreakUnits = 0;
  let activeNotSeenUnits = 0;
  let activeFirstUtcMs: number | null = null;
  let activeLastUtcMs: number | null = null;
  let activeGapDurationMs = 0;

  function ensureBar(utcMs: number, price: number): MutableBar {
    const barStartUtcMs = getIstBarStartUtcMs(utcMs, options.barDurationSeconds);
    let bar = activeBars.get(barStartUtcMs);
    if (!bar) {
      bar = {
        barStartUtcMs,
        barStartIst: formatIstTime(barStartUtcMs),
        barEndIst: formatIstTime(barStartUtcMs + barDurationMs),
        volumeUnits: 0,
        notPlacedUnits: 0,
        priceRowAllocations: {},
        state: "observed"
      };
      activeBars.set(barStartUtcMs, bar);
    }
    bar.priceRowAllocations[String(price)] = "Not available";
    return bar;
  }

  function makePricePoint(snap: Snapshot): PricePoint {
    return {
      exchangeTimeUtcMs: snap.exchangeTimeUtcMs,
      exchangeTimeIst: formatIstTime(snap.exchangeTimeUtcMs),
      price: snap.lastPrice,
      sideLabel: "unknown",
      priceLabel: "exact"
    };
  }

  function pushPointToCurrentSegment(snap: Snapshot): void {
    const point = makePricePoint(snap);
    if (activeSegments.length === 0) {
      activeSegments.push([point]);
    } else {
      activeSegments[activeSegments.length - 1]!.push(point);
    }
  }

  function startNewSegment(snap: Snapshot): void {
    activeSegments.push([makePricePoint(snap)]);
  }

  function resetActiveContractState(snap: Snapshot): void {
    activeBars = new Map<number, MutableBar>();
    activeSegments = [];
    activeGapMarkers = [];
    activeBarUnits = 0;
    activeEdgeUnits = 0;
    activeBreakUnits = 0;
    activeNotSeenUnits = snap.dayVolumeUnits;
    activeFirstUtcMs = snap.exchangeTimeUtcMs;
    activeLastUtcMs = snap.exchangeTimeUtcMs;
    activeGapDurationMs = 0;
  }

  function handleSnapshot(snap: Snapshot): void {
    snapshots.push(snap);
    activeContract = snap.contract;

    if (prevSnapshot === null) {
      activeFirstUtcMs = snap.exchangeTimeUtcMs;
      activeLastUtcMs = snap.exchangeTimeUtcMs;
      activeNotSeenUnits = snap.dayVolumeUnits;
      ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
      startNewSegment(snap);

      if (snap.dayVolumeUnits > 0) {
        hasInitialLateStart = true;
        initialLateStartNotSeenUnits = snap.dayVolumeUnits;
        breaks.push({
          recordType: "QualityBreak",
          kind: "late_start",
          startUtcMs: snap.exchangeTimeUtcMs,
          endUtcMs: snap.exchangeTimeUtcMs,
          volumeDuringBreakUnits: snap.dayVolumeUnits,
          volumeDuringBreakText: `Not seen: ${formatNumber(snap.dayVolumeUnits)}`,
          sideLabel: "unknown",
          priceLabel: "not_placed"
        });
      }

      prevSnapshot = snap;
      pendingReconnect = null;
      return;
    }

    // Pending reconnect takes precedence for the first snapshot after disconnect (SP-13)
    if (pendingReconnect !== null) {
      const recon = pendingReconnect;
      pendingReconnect = null;

      const sameContract =
        prevSnapshot.contract.symbol === snap.contract.symbol &&
        prevSnapshot.contract.expiry === snap.contract.expiry;
      const sameSession = prevSnapshot.sessionId === snap.sessionId;
      const comparable =
        sameContract &&
        sameSession &&
        prevSnapshot.counterId === snap.counterId &&
        snap.dayVolumeUnits >= prevSnapshot.dayVolumeUnits;

      const delta = comparable
        ? snap.dayVolumeUnits - prevSnapshot.dayVolumeUnits
        : null;

      breaks.push({
        recordType: "QualityBreak",
        kind: "reconnect",
        startUtcMs: recon.disconnectedAtUtcMs,
        endUtcMs: recon.reconnectedAtUtcMs,
        volumeDuringBreakUnits: delta,
        volumeDuringBreakText:
          delta !== null
            ? `Volume during break: ${formatNumber(delta)} units (not placed, no side)`
            : VOLUME_DURING_BREAK_UNAVAILABLE,
        sideLabel: "unknown",
        priceLabel: "not_placed",
        comparableCounters: comparable
      });

      if (delta !== null) {
        activeBreakUnits += delta;
      } else {
        activeNotSeenUnits = snap.dayVolumeUnits;
        activeBarUnits = 0;
        activeEdgeUnits = 0;
        activeBreakUnits = 0;
      }
      activeGapDurationMs += Math.max(
        0,
        snap.exchangeTimeUtcMs - prevSnapshot.exchangeTimeUtcMs
      );
      activeLastUtcMs = snap.exchangeTimeUtcMs;
      ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
      startNewSegment(snap);
      prevSnapshot = snap;
      return;
    }

    // Contract expiry roll (SP-02, SP-14)
    if (
      snap.contract.expiry !== prevSnapshot.contract.expiry ||
      snap.contract.symbol !== prevSnapshot.contract.symbol
    ) {
      breaks.push({
        recordType: "QualityBreak",
        kind: "roll",
        startUtcMs: prevSnapshot.exchangeTimeUtcMs,
        endUtcMs: snap.exchangeTimeUtcMs,
        volumeDuringBreakUnits: null,
        volumeDuringBreakText: VOLUME_DURING_BREAK_UNAVAILABLE,
        sideLabel: "unknown",
        priceLabel: "not_placed"
      });
      resetActiveContractState(snap);
      ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
      startNewSegment(snap);
      prevSnapshot = snap;
      return;
    }

    // Session change (SP-14)
    if (snap.sessionId !== prevSnapshot.sessionId) {
      breaks.push({
        recordType: "QualityBreak",
        kind: "session_change",
        startUtcMs: prevSnapshot.exchangeTimeUtcMs,
        endUtcMs: snap.exchangeTimeUtcMs,
        volumeDuringBreakUnits: null,
        volumeDuringBreakText: VOLUME_DURING_BREAK_UNAVAILABLE,
        sideLabel: "unknown",
        priceLabel: "not_placed"
      });
      activeNotSeenUnits = snap.dayVolumeUnits;
      activeBarUnits = 0;
      activeEdgeUnits = 0;
      activeBreakUnits = 0;
      activeLastUtcMs = snap.exchangeTimeUtcMs;
      ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
      startNewSegment(snap);
      prevSnapshot = snap;
      return;
    }

    // Duplicate / non-advancing timestamp (SP-16)
    if (snap.exchangeTimeUtcMs <= prevSnapshot.exchangeTimeUtcMs) {
      repeatCount += 1;
      return;
    }

    // Volume reset (SP-14): counter dropped -> fresh baseline, never negative
    if (snap.dayVolumeUnits < prevSnapshot.dayVolumeUnits) {
      breaks.push({
        recordType: "QualityBreak",
        kind: "volume_reset",
        startUtcMs: prevSnapshot.exchangeTimeUtcMs,
        endUtcMs: snap.exchangeTimeUtcMs,
        volumeDuringBreakUnits: null,
        volumeDuringBreakText: VOLUME_DURING_BREAK_UNAVAILABLE,
        sideLabel: "unknown",
        priceLabel: "not_placed"
      });
      activeNotSeenUnits = snap.dayVolumeUnits;
      activeBarUnits = 0;
      activeEdgeUnits = 0;
      activeBreakUnits = 0;
      activeLastUtcMs = snap.exchangeTimeUtcMs;
      ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
      startNewSegment(snap);
      prevSnapshot = snap;
      return;
    }

    const elapsedSec =
      (snap.exchangeTimeUtcMs - prevSnapshot.exchangeTimeUtcMs) / 1000;
    const delta = snap.dayVolumeUnits - prevSnapshot.dayVolumeUnits;

    // Missing-quote gap (> gapThresholdSeconds) (SP-12)
    if (elapsedSec > options.gapThresholdSeconds) {
      const comparable = prevSnapshot.counterId === snap.counterId;
      breaks.push({
        recordType: "QualityBreak",
        kind: "gap",
        startUtcMs: prevSnapshot.exchangeTimeUtcMs,
        endUtcMs: snap.exchangeTimeUtcMs,
        volumeDuringBreakUnits: comparable ? delta : null,
        volumeDuringBreakText: comparable
          ? `Volume during break: ${formatNumber(delta)} units (not placed, no side)`
          : VOLUME_DURING_BREAK_UNAVAILABLE,
        sideLabel: "unknown",
        priceLabel: "not_placed",
        comparableCounters: comparable
      });

      if (comparable) {
        activeBreakUnits += delta;
      }
      activeGapDurationMs += snap.exchangeTimeUtcMs - prevSnapshot.exchangeTimeUtcMs;
      activeGapMarkers.push({
        startUtcMs: prevSnapshot.exchangeTimeUtcMs,
        endUtcMs: snap.exchangeTimeUtcMs,
        startIst: formatIstTime(prevSnapshot.exchangeTimeUtcMs),
        endIst: formatIstTime(snap.exchangeTimeUtcMs),
        label: "No data"
      });
      activeLastUtcMs = snap.exchangeTimeUtcMs;
      ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
      startNewSegment(snap);
      prevSnapshot = snap;
      return;
    }

    // Normal in-sequence interval
    activeLastUtcMs = snap.exchangeTimeUtcMs;
    const bar = ensureBar(snap.exchangeTimeUtcMs, snap.lastPrice);
    pushPointToCurrentSegment(snap);

    if (delta > 0) {
      const prevBarStart = getIstBarStartUtcMs(
        prevSnapshot.exchangeTimeUtcMs,
        options.barDurationSeconds
      );
      const currBarStart = getIstBarStartUtcMs(
        snap.exchangeTimeUtcMs,
        options.barDurationSeconds
      );

      if (prevBarStart === currBarStart) {
        intervalVolumes.push({
          recordType: "IntervalVolume",
          quantityUnits: delta,
          fromExchangeTimeUtcMs: prevSnapshot.exchangeTimeUtcMs,
          toExchangeTimeUtcMs: snap.exchangeTimeUtcMs,
          placement: "bar",
          barStartUtcMs: currBarStart,
          sideLabel: "unknown",
          priceLabel: "not_placed"
        });
        bar.volumeUnits += delta;
        bar.notPlacedUnits += delta;
        activeBarUnits += delta;
      } else {
        // SP-18: interval crosses bar edge -> assign to edgeVolume, not either bar
        intervalVolumes.push({
          recordType: "IntervalVolume",
          quantityUnits: delta,
          fromExchangeTimeUtcMs: prevSnapshot.exchangeTimeUtcMs,
          toExchangeTimeUtcMs: snap.exchangeTimeUtcMs,
          placement: "edge",
          barStartUtcMs: null,
          sideLabel: "unknown",
          priceLabel: "not_placed"
        });
        activeEdgeUnits += delta;
      }
    }

    prevSnapshot = snap;
  }

  return {
    pushEvent(event: FeedEvent): void {
      const ingested = options.adapter.ingest([event]);
      for (const exec of ingested.executions) {
        executions.push(exec);
      }
      for (const ev of ingested.events) {
        if (ev.recordType === "ReconnectEvent") {
          pendingReconnect = ev;
        } else {
          handleSnapshot(ev);
        }
      }
    },

    getResult(): EngineRunResult {
      const lotSize = activeContract.lotSizeUnits;
      const sortedBars: VolumeBar[] = Array.from(activeBars.values())
        .sort((a, b) => a.barStartUtcMs - b.barStartUtcMs)
        .map((b) => ({
          barStartUtcMs: b.barStartUtcMs,
          barStartIst: b.barStartIst,
          barEndIst: b.barEndIst,
          volumeUnits: b.volumeUnits,
          volumeLots: convertUnitsToLots(b.volumeUnits, lotSize),
          notPlacedUnits: b.notPlacedUnits,
          sideLabel: "unknown" as const,
          priceLabel: "not_placed" as const,
          priceRowAllocations: { ...b.priceRowAllocations },
          state: b.state
        }));

      const priceSegments: PriceSegment[] = activeSegments.map((pts) => ({
        points: [...pts]
      }));

      const dataSourceLabel = options.isSyntheticData
        ? ("Made-up data" as const)
        : ("Live feed" as const);
      const quoteHistoryTitle = "Sampled quote history";

      const allNumbers: LabeledNumber[] = [];
      if (prevSnapshot !== null) {
        allNumbers.push({
          key: "last_price",
          value: prevSnapshot.lastPrice,
          unit: "price",
          sideLabel: "unknown",
          priceLabel: "exact",
          sampled: true
        });
        allNumbers.push({
          key: "day_volume_units",
          value: prevSnapshot.dayVolumeUnits,
          unit: "units",
          sideLabel: "unknown",
          priceLabel: "not_placed",
          sampled: true
        });
        allNumbers.push({
          key: "day_volume_lots",
          value: convertUnitsToLots(prevSnapshot.dayVolumeUnits, lotSize),
          unit: "lots",
          sideLabel: "unknown",
          priceLabel: "not_placed",
          sampled: true
        });
      }

      for (const bar of sortedBars) {
        allNumbers.push({
          key: `bar_${bar.barStartIst}_units`,
          value: bar.volumeUnits,
          unit: "units",
          sideLabel: bar.sideLabel,
          priceLabel: bar.priceLabel,
          sampled: true
        });
        allNumbers.push({
          key: `bar_${bar.barStartIst}_lots`,
          value: bar.volumeLots,
          unit: "lots",
          sideLabel: bar.sideLabel,
          priceLabel: bar.priceLabel,
          sampled: true
        });
      }

      allNumbers.push({
        key: "edge_volume_units",
        value: activeEdgeUnits,
        unit: "units",
        sideLabel: "unknown",
        priceLabel: "not_placed",
        sampled: true
      });
      allNumbers.push({
        key: "break_volume_units",
        value: activeBreakUnits,
        unit: "units",
        sideLabel: "unknown",
        priceLabel: "not_placed",
        sampled: true
      });

      const notSeenForQuality = hasInitialLateStart
        ? initialLateStartNotSeenUnits
        : activeNotSeenUnits;

      const totalElapsedMs =
        activeFirstUtcMs !== null && activeLastUtcMs !== null
          ? Math.max(0, activeLastUtcMs - activeFirstUtcMs)
          : 0;
      const coveragePercent =
        snapshots.length === 0
          ? 0
          : totalElapsedMs === 0
            ? 100
            : Math.max(
                0,
                Math.min(
                  100,
                  Math.round(
                    ((totalElapsedMs - activeGapDurationMs) / totalElapsedMs) * 1000
                  ) / 10
                )
              );

      const sequenceWarning = options.adapter.capabilities.c9SourceSequence
        ? null
        : NO_SEQUENCE_WARNING;

      const visibleScreenText = [
        `${activeContract.symbol} ${activeContract.expiry}`,
        dataSourceLabel,
        quoteHistoryTitle,
        IRREGULAR_FEED_NOTICE,
        ACCURACY_NOT_MEASURED,
        sequenceWarning ?? ""
      ]
        .filter((s) => s.length > 0)
        .join(" | ");

      const chart: ChartScreenViewModel = {
        contractSymbol: activeContract.symbol,
        expiry: activeContract.expiry,
        lotSizeUnits: lotSize,
        dataSourceLabel,
        irregularFeedNotice: IRREGULAR_FEED_NOTICE,
        quoteHistoryTitle,
        visibleScreenText,
        priceSegments,
        gapMarkers: [...activeGapMarkers],
        bars: sortedBars,
        edgeVolumeUnits: activeEdgeUnits,
        edgeVolumeLots: convertUnitsToLots(activeEdgeUnits, lotSize),
        allNumbers,
        ruleVersions: cloneRuleVersions(frozenRuleVersions)
      };

      const quality: QualityPanelViewModel = {
        feedType: options.adapter.feedType,
        capabilities: { ...options.adapter.capabilities },
        snapshotCount: snapshots.length,
        repeatCount,
        breaks: [...breaks],
        breakCount: breaks.length,
        notSeenUnits: notSeenForQuality,
        notSeenLabel: `Not seen: ${formatNumber(notSeenForQuality)}`,
        coveragePercent,
        accuracyNotice: ACCURACY_NOT_MEASURED,
        sequenceWarning,
        unavailableOutputs: buildUnavailableOutputs(options)
      };

      const lastDayVolumeUnits = prevSnapshot ? prevSnapshot.dayVolumeUnits : 0;
      const accountedUnits =
        activeNotSeenUnits + activeBarUnits + activeEdgeUnits + activeBreakUnits;
      const dailyReconciliation: DailyReconciliation = {
        barUnits: activeBarUnits,
        edgeUnits: activeEdgeUnits,
        breakUnits: activeBreakUnits,
        notSeenUnits: activeNotSeenUnits,
        lastDayVolumeUnits,
        differenceUnits: lastDayVolumeUnits - accountedUnits
      };

      return {
        contract: { ...activeContract },
        ruleVersions: cloneRuleVersions(frozenRuleVersions),
        snapshots: [...snapshots],
        executions: [...executions],
        breaks: [...breaks],
        intervalVolumes: [...intervalVolumes],
        chart,
        quality,
        dailyReconciliation
      };
    }
  };
}

export function runLiveStream(
  events: readonly FeedEvent[],
  options: EngineOptions
): EngineRunResult {
  const engine = createOrderFlowEngine(options);
  for (const event of events) {
    engine.pushEvent(event);
  }
  return engine.getResult();
}

export function runSyntheticReplay(
  events: readonly FeedEvent[],
  options: EngineOptions
): EngineRunResult {
  const engine = createOrderFlowEngine(options);
  for (const event of events) {
    engine.pushEvent(event);
  }
  return engine.getResult();
}
