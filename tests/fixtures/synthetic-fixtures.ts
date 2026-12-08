import type {
  ContractMetadata,
  DepthSnapshot,
  FeedCapabilities,
  FeedEvent,
  RuleVersionSet,
  Snapshot
} from "../../src/index.js";

/**
 * Helper: convert IST date-time components to UTC epoch milliseconds.
 * IST is strictly UTC+05:30 (no DST).
 */
export function istToUtcMs(
  year: number,
  month1Based: number,
  day: number,
  hourIst: number,
  minuteIst: number,
  secondIst: number,
  ms = 0
): number {
  const istOffsetMs = (5 * 60 + 30) * 60 * 1000;
  return (
    Date.UTC(year, month1Based - 1, day, hourIst, minuteIst, secondIst, ms) -
    istOffsetMs
  );
}

export const SNAPSHOT_ONLY_CAPABILITIES: FeedCapabilities = {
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
};

export const NIFTY_NOV_CONTRACT: ContractMetadata = {
  symbol: "NIFTY",
  expiry: "2026-11-26",
  lotSizeUnits: 50,
  priceStep: 0.05,
  sessionStartIst: "09:15:00",
  sessionEndIst: "15:30:00",
  contractListDate: "2026-11-22"
};

export const NIFTY_DEC_CONTRACT: ContractMetadata = {
  symbol: "NIFTY",
  expiry: "2026-12-31",
  lotSizeUnits: 50,
  priceStep: 0.05,
  sessionStartIst: "09:15:00",
  sessionEndIst: "15:30:00",
  contractListDate: "2026-11-22"
};

export const DEFAULT_RULE_VERSIONS: RuleVersionSet = {
  rulesetVersion: "r0.2",
  barEdge: { name: "bar_edge_no_allocation", version: "1.0.0" },
  rowSize: { name: "row_size_contract_tick", version: "1.0.0" },
  imbalanceCompare: { name: "imbalance_disabled_observed_only", version: "0.0.0" },
  valueArea: { name: "value_area_disabled_observed_only", version: "0.0.0" },
  estimateRule: { name: "estimates_disabled_observed_only", version: "0.0.0" }
};

export const UPDATED_RULE_VERSIONS: RuleVersionSet = {
  ...DEFAULT_RULE_VERSIONS,
  rulesetVersion: "r0.3",
  barEdge: { name: "bar_edge_no_allocation", version: "1.1.0" }
};

export const BASE_DEPTH: DepthSnapshot = {
  bids: [
    { price: 24120, quantityUnits: 900 },
    { price: 24115, quantityUnits: 1200 },
    { price: 24110, quantityUnits: 1550 },
    { price: 24105, quantityUnits: 1350 },
    { price: 24100, quantityUnits: 1100 }
  ],
  asks: [
    { price: 24125, quantityUnits: 550 },
    { price: 24130, quantityUnits: 750 },
    { price: 24135, quantityUnits: 1050 },
    { price: 24140, quantityUnits: 950 },
    { price: 24145, quantityUnits: 1400 }
  ]
};

export const CHANGED_DEPTH: DepthSnapshot = {
  bids: [
    { price: 24120, quantityUnits: 1000 },
    { price: 24115, quantityUnits: 1250 },
    { price: 24110, quantityUnits: 1500 },
    { price: 24105, quantityUnits: 1350 },
    { price: 24100, quantityUnits: 1100 }
  ],
  asks: [
    { price: 24125, quantityUnits: 600 },
    { price: 24130, quantityUnits: 750 },
    { price: 24135, quantityUnits: 1050 },
    { price: 24140, quantityUnits: 950 },
    { price: 24145, quantityUnits: 1400 }
  ]
};

interface MakeSnapshotInput {
  readonly arrivalNumber: number;
  readonly exchangeTimeUtcMs: number;
  readonly lastPrice: number;
  readonly dayVolumeUnits: number;
  readonly lastFillQuantityUnits?: number;
  readonly openInterestUnits?: number;
  readonly contract?: ContractMetadata;
  readonly sessionId?: string;
  readonly depth?: DepthSnapshot;
  readonly counterId?: string;
}

export function makeSnapshot(input: MakeSnapshotInput): Snapshot {
  return {
    recordType: "Snapshot",
    receiveTimeUtcMs: input.exchangeTimeUtcMs + 120,
    arrivalNumber: input.arrivalNumber,
    exchangeTimeUtcMs: input.exchangeTimeUtcMs,
    contract: input.contract ?? NIFTY_NOV_CONTRACT,
    sessionId: input.sessionId ?? "2026-11-22",
    lastPrice: input.lastPrice,
    lastFillQuantityUnits: input.lastFillQuantityUnits ?? 75,
    lastFillTimeUtcMs: input.exchangeTimeUtcMs,
    dayVolumeUnits: input.dayVolumeUnits,
    openInterestUnits: input.openInterestUnits ?? 48250,
    depth: input.depth ?? BASE_DEPTH,
    counterId: input.counterId ?? "day_volume_v1",
    sourceSequence: null
  };
}

/**
 * Primary deterministic Sprint 1 simulated-data fixture.
 * Aligns with Screen 01, Screen 03, Screen 05, and Vikas's PC test:
 * - Late start baseline: 20,000 units (400 lots) at 09:15:00 IST
 * - Duplicate tick at 09:15:04 IST (arrival #4 duplicates arrival #3) -> +0 volume, repeatCount = 1
 * - Missing-quote gap (>5s) from 09:15:06 IST to 09:15:14 IST (+500 units / +10 lots during break)
 * - Known totals:
 *     notSeenUnits       = 20,000 (400 lots)
 *     barUnits           =  4,950 ( 99 lots)
 *     edgeUnits          =      0 (  0 lots)
 *     breakUnits         =    500 ( 10 lots)
 *     lastDayVolumeUnits = 25,450 (509 lots)
 *     differenceUnits    =      0
 */
const primaryRows: readonly {
  readonly sec: number;
  readonly price: number;
  readonly dayVolumeUnits: number;
  readonly lastFillQuantityUnits: number;
}[] = [
  { sec: 0, price: 24100, dayVolumeUnits: 20000, lastFillQuantityUnits: 75 },
  { sec: 2, price: 24105, dayVolumeUnits: 20400, lastFillQuantityUnits: 75 },
  { sec: 4, price: 24102, dayVolumeUnits: 20700, lastFillQuantityUnits: 50 },
  // Exact duplicate tick (SP-16)
  { sec: 4, price: 24102, dayVolumeUnits: 20700, lastFillQuantityUnits: 50 },
  { sec: 6, price: 24108, dayVolumeUnits: 21200, lastFillQuantityUnits: 75 },
  // 8-second missing-quote gap: 09:15:06 -> 09:15:14 IST (SP-12, PC test step 3)
  { sec: 14, price: 24111, dayVolumeUnits: 21700, lastFillQuantityUnits: 75 },
  { sec: 16, price: 24112, dayVolumeUnits: 22300, lastFillQuantityUnits: 75 },
  { sec: 18, price: 24110, dayVolumeUnits: 22750, lastFillQuantityUnits: 50 },
  { sec: 20, price: 24118, dayVolumeUnits: 23450, lastFillQuantityUnits: 75 },
  { sec: 22, price: 24115, dayVolumeUnits: 23800, lastFillQuantityUnits: 75 },
  { sec: 24, price: 24124, dayVolumeUnits: 24600, lastFillQuantityUnits: 50 },
  { sec: 26, price: 24120, dayVolumeUnits: 25050, lastFillQuantityUnits: 75 },
  { sec: 28, price: 24125, dayVolumeUnits: 25450, lastFillQuantityUnits: 75 }
];

export const PRIMARY_SYNTHETIC_SNAPSHOTS: readonly Snapshot[] = primaryRows.map(
  (row, index) =>
    makeSnapshot({
      arrivalNumber: index + 1,
      exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, row.sec),
      lastPrice: row.price,
      dayVolumeUnits: row.dayVolumeUnits,
      lastFillQuantityUnits: row.lastFillQuantityUnits
    })
);

export const PRIMARY_EXPECTED_TOTALS = {
  totalRawSnapshots: 13,
  uniqueSnapshots: 12,
  duplicateTicks: 1,
  lotSizeUnits: 50,
  notSeenUnits: 20000,
  notSeenLots: 400,
  barUnits: 4950,
  barLots: 99,
  edgeUnits: 0,
  edgeLots: 0,
  breakUnits: 500,
  breakLots: 10,
  lastDayVolumeUnits: 25450,
  lastDayVolumeLots: 509,
  gapStartIst: "09:15:06",
  gapEndIst: "09:15:14",
  gapDurationSeconds: 8,
  priceSegmentCount: 2
} as const;

/**
 * SP-05 & SP-06: Same-bar volume +15 and depth-only update (+0 volume).
 */
export const DEPTH_ONLY_AND_BAR_VOLUME_FIXTURE: readonly Snapshot[] = [
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 10),
    lastPrice: 24100,
    dayVolumeUnits: 100,
    lastFillQuantityUnits: 15,
    depth: BASE_DEPTH
  }),
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 12),
    lastPrice: 24100,
    dayVolumeUnits: 115,
    lastFillQuantityUnits: 15,
    depth: BASE_DEPTH
  }),
  // Only depth changes; dayVolumeUnits remains 115; lastFillQuantityUnits repeats 15
  makeSnapshot({
    arrivalNumber: 3,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 14),
    lastPrice: 24100,
    dayVolumeUnits: 115,
    lastFillQuantityUnits: 15,
    depth: CHANGED_DEPTH
  })
];

/**
 * SP-07: Volume jump with missing fills (+300 day volume, last fill 75).
 */
export const VOLUME_JUMP_MISSING_FILLS_FIXTURE: readonly Snapshot[] = [
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 20),
    lastPrice: 24095,
    dayVolumeUnits: 1000,
    lastFillQuantityUnits: 50
  }),
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 22),
    lastPrice: 24100,
    dayVolumeUnits: 1300,
    lastFillQuantityUnits: 75
  })
];

/**
 * SP-18: Interval crossing a 1-minute bar boundary (09:15:59 -> 09:16:01 IST, +20 units).
 */
export const CROSS_BAR_EDGE_FIXTURE: readonly Snapshot[] = [
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 59),
    lastPrice: 24100,
    dayVolumeUnits: 100,
    lastFillQuantityUnits: 20
  }),
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 16, 1),
    lastPrice: 24105,
    dayVolumeUnits: 120,
    lastFillQuantityUnits: 20
  })
];

/**
 * SP-02: Expiry roll fixture (Expiry A -> Expiry B).
 */
export const EXPIRY_ROLL_FIXTURE: readonly Snapshot[] = [
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 0),
    lastPrice: 24100,
    dayVolumeUnits: 0,
    contract: NIFTY_NOV_CONTRACT,
    depth: BASE_DEPTH
  }),
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 2),
    lastPrice: 24105,
    dayVolumeUnits: 150,
    contract: NIFTY_NOV_CONTRACT,
    depth: BASE_DEPTH
  }),
  makeSnapshot({
    arrivalNumber: 3,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 4),
    lastPrice: 24250,
    dayVolumeUnits: 500,
    contract: NIFTY_DEC_CONTRACT,
    depth: CHANGED_DEPTH
  }),
  makeSnapshot({
    arrivalNumber: 4,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 6),
    lastPrice: 24255,
    dayVolumeUnits: 600,
    contract: NIFTY_DEC_CONTRACT,
    depth: CHANGED_DEPTH
  })
];

/**
 * SP-12, SP-13, SP-14, SP-15: One break of each of the 6 kinds in one deterministic stream.
 * 1. late_start      (starts at dayVolumeUnits = 40,000)
 * 2. gap             (8s silence: 09:15:02 -> 09:15:10 IST)
 * 3. reconnect       (comparable counters: 40,500 -> 41,000, break holds +500)
 * 4. volume_reset    (dayVolumeUnits drops 41,000 -> 200; fresh baseline, no negative delta)
 * 5. session_change  (sessionId changes 2026-11-22 -> 2026-11-23; fresh baseline)
 * 6. roll            (expiry changes 2026-11-26 -> 2026-12-31; fresh baseline)
 */
export const SIX_BREAK_KINDS_FIXTURE: readonly FeedEvent[] = [
  // 1. late_start (dayVolumeUnits = 40,000)
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 0),
    lastPrice: 24100,
    dayVolumeUnits: 40000
  }),
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 2),
    lastPrice: 24102,
    dayVolumeUnits: 40200
  }),
  // 2. gap (>5s: 09:15:02 -> 09:15:10)
  makeSnapshot({
    arrivalNumber: 3,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 10),
    lastPrice: 24106,
    dayVolumeUnits: 40500
  }),
  // 3. reconnect (comparable counter: 40,500 -> 41,000, +500 on break)
  {
    recordType: "ReconnectEvent",
    disconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 11),
    reconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 14),
    reason: "synthetic_socket_drop"
  },
  makeSnapshot({
    arrivalNumber: 4,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 15),
    lastPrice: 24110,
    dayVolumeUnits: 41000
  }),
  // 4. volume_reset (dayVolumeUnits drops 41,000 -> 200)
  makeSnapshot({
    arrivalNumber: 5,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 17),
    lastPrice: 24112,
    dayVolumeUnits: 200
  }),
  // 5. session_change (next trading day)
  makeSnapshot({
    arrivalNumber: 6,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 23, 9, 15, 0),
    lastPrice: 24200,
    dayVolumeUnits: 0,
    sessionId: "2026-11-23"
  }),
  // 6. roll (expiry changes to Dec)
  makeSnapshot({
    arrivalNumber: 7,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 23, 9, 15, 2),
    lastPrice: 24310,
    dayVolumeUnits: 0,
    sessionId: "2026-11-23",
    contract: NIFTY_DEC_CONTRACT
  })
];

/**
 * SP-13: Reconnect with comparable counters (10,000 -> 10,500 = +500 on break).
 */
export const RECONNECT_COMPARABLE_FIXTURE: readonly FeedEvent[] = [
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 0),
    lastPrice: 24100,
    dayVolumeUnits: 10000,
    counterId: "day_volume_v1"
  }),
  {
    recordType: "ReconnectEvent",
    disconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 1),
    reconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 4),
    reason: "synthetic_reconnect_comparable"
  },
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 5),
    lastPrice: 24110,
    dayVolumeUnits: 10500,
    counterId: "day_volume_v1"
  })
];

/**
 * SP-13: Reconnect with non-comparable counters -> fresh baseline + 'Volume during break: unavailable'.
 */
export const RECONNECT_NON_COMPARABLE_FIXTURE: readonly FeedEvent[] = [
  makeSnapshot({
    arrivalNumber: 1,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 0),
    lastPrice: 24100,
    dayVolumeUnits: 10000,
    counterId: "day_volume_v1"
  }),
  {
    recordType: "ReconnectEvent",
    disconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 1),
    reconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 4),
    reason: "synthetic_reconnect_counter_changed"
  },
  makeSnapshot({
    arrivalNumber: 2,
    exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 5),
    lastPrice: 24110,
    dayVolumeUnits: 10500,
    counterId: "day_volume_v2_restarted"
  })
];

/**
 * SP-04 & SP-20: 100 deterministic made-up snapshots (0 Execution records, live == replay).
 * Spans 09:15:00 to 09:18:18 IST (2-second spacing, +50 units per step, starting at 10,000).
 */
export const HUNDRED_SNAPSHOTS_FIXTURE: readonly Snapshot[] = Array.from(
  { length: 100 },
  (_, index) => {
    const totalSec = index * 2;
    const min = 15 + Math.floor(totalSec / 60);
    const sec = totalSec % 60;
    return makeSnapshot({
      arrivalNumber: index + 1,
      exchangeTimeUtcMs: istToUtcMs(2026, 11, 22, 9, min, sec),
      lastPrice: 24100 + ((index % 7) - 3) * 5,
      dayVolumeUnits: 10000 + index * 50,
      lastFillQuantityUnits: 50
    });
  }
);
