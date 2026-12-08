import type { RuleVersionSet } from "../contracts/engine.js";
import type {
  ContractMetadata,
  DepthSnapshot,
  FeedEvent,
  Snapshot
} from "../contracts/records.js";

function istToUtcMs(
  year: number,
  month1Based: number,
  day: number,
  hourIst: number,
  minuteIst: number,
  secondIst: number
): number {
  const istOffsetMs = (5 * 60 + 30) * 60 * 1000;
  return (
    Date.UTC(year, month1Based - 1, day, hourIst, minuteIst, secondIst, 0) -
    istOffsetMs
  );
}

const NIFTY_NOV: ContractMetadata = {
  symbol: "NIFTY",
  expiry: "2026-11-26",
  lotSizeUnits: 50,
  priceStep: 0.05,
  sessionStartIst: "09:15:00",
  sessionEndIst: "15:30:00",
  contractListDate: "2026-11-22"
};

const NIFTY_DEC: ContractMetadata = {
  symbol: "NIFTY",
  expiry: "2026-12-31",
  lotSizeUnits: 50,
  priceStep: 0.05,
  sessionStartIst: "09:15:00",
  sessionEndIst: "15:30:00",
  contractListDate: "2026-11-22"
};

const BASE_DEPTH: DepthSnapshot = {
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

function makeSnap(
  arrivalNumber: number,
  exchangeTimeUtcMs: number,
  lastPrice: number,
  dayVolumeUnits: number,
  opts?: {
    lastFillQuantityUnits?: number;
    contract?: ContractMetadata;
    sessionId?: string;
    counterId?: string;
  }
): Snapshot {
  return {
    recordType: "Snapshot",
    receiveTimeUtcMs: exchangeTimeUtcMs + 120,
    arrivalNumber,
    exchangeTimeUtcMs,
    contract: opts?.contract ?? NIFTY_NOV,
    sessionId: opts?.sessionId ?? "2026-11-22",
    lastPrice,
    lastFillQuantityUnits: opts?.lastFillQuantityUnits ?? 75,
    lastFillTimeUtcMs: exchangeTimeUtcMs,
    dayVolumeUnits,
    openInterestUnits: 48250,
    depth: BASE_DEPTH,
    counterId: opts?.counterId ?? "day_volume_v1",
    sourceSequence: null
  };
}

export const SPRINT1_RULE_VERSIONS: RuleVersionSet = {
  rulesetVersion: "r0.2",
  barEdge: { name: "bar_edge_no_allocation", version: "1.0.0" },
  rowSize: { name: "row_size_contract_tick", version: "1.0.0" },
  imbalanceCompare: { name: "imbalance_disabled_observed_only", version: "0.0.0" },
  valueArea: { name: "value_area_disabled_observed_only", version: "0.0.0" },
  estimateRule: { name: "estimates_disabled_observed_only", version: "0.0.0" }
};

export interface SyntheticScenario {
  readonly id: string;
  readonly title: string;
  readonly summary: string;
  readonly events: readonly FeedEvent[];
}

const primaryRows = [
  { sec: 0, price: 24100, dayVol: 20000, fill: 75 },
  { sec: 2, price: 24105, dayVol: 20400, fill: 75 },
  { sec: 4, price: 24102, dayVol: 20700, fill: 50 },
  { sec: 4, price: 24102, dayVol: 20700, fill: 50 },
  { sec: 6, price: 24108, dayVol: 21200, fill: 75 },
  { sec: 14, price: 24111, dayVol: 21700, fill: 75 },
  { sec: 16, price: 24112, dayVol: 22300, fill: 75 },
  { sec: 18, price: 24110, dayVol: 22750, fill: 50 },
  { sec: 20, price: 24118, dayVol: 23450, fill: 75 },
  { sec: 22, price: 24115, dayVol: 23800, fill: 75 },
  { sec: 24, price: 24124, dayVol: 24600, fill: 50 },
  { sec: 26, price: 24120, dayVol: 25050, fill: 75 },
  { sec: 28, price: 24125, dayVol: 25450, fill: 75 }
];

export const SYNTHETIC_SCENARIOS: readonly SyntheticScenario[] = [
  {
    id: "primary",
    title: "Primary Sprint 1 Day (PC Test)",
    summary:
      "13 snapshots, 1 duplicate at 09:15:04 IST, 8s gap (09:15:06–09:15:14 IST). Reconciles to 25,450 units (diff 0).",
    events: primaryRows.map((row, i) =>
      makeSnap(
        i + 1,
        istToUtcMs(2026, 11, 22, 9, 15, row.sec),
        row.price,
        row.dayVol,
        { lastFillQuantityUnits: row.fill }
      )
    )
  },
  {
    id: "six_breaks",
    title: "All 6 Break Kinds",
    summary:
      "Late start (40,000), 8s gap, comparable reconnect (+500), volume reset (41,000 → 200), session change, and expiry roll.",
    events: [
      makeSnap(1, istToUtcMs(2026, 11, 22, 9, 15, 0), 24100, 40000),
      makeSnap(2, istToUtcMs(2026, 11, 22, 9, 15, 2), 24102, 40200),
      makeSnap(3, istToUtcMs(2026, 11, 22, 9, 15, 10), 24106, 40500),
      {
        recordType: "ReconnectEvent",
        disconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 11),
        reconnectedAtUtcMs: istToUtcMs(2026, 11, 22, 9, 15, 14),
        reason: "synthetic_socket_drop"
      },
      makeSnap(4, istToUtcMs(2026, 11, 22, 9, 15, 15), 24110, 41000),
      makeSnap(5, istToUtcMs(2026, 11, 22, 9, 15, 17), 24112, 200),
      makeSnap(6, istToUtcMs(2026, 11, 23, 9, 15, 0), 24200, 0, {
        sessionId: "2026-11-23"
      }),
      makeSnap(7, istToUtcMs(2026, 11, 23, 9, 15, 2), 24310, 0, {
        sessionId: "2026-11-23",
        contract: NIFTY_DEC
      })
    ]
  },
  {
    id: "cross_bar_edge",
    title: "Cross-Bar Edge Interval (SP-18)",
    summary:
      "09:15:59 → 09:16:01 IST (+20 units). Volume goes to Edge Volume (20), with 0 added to either bar.",
    events: [
      makeSnap(1, istToUtcMs(2026, 11, 22, 9, 15, 59), 24100, 100, {
        lastFillQuantityUnits: 20
      }),
      makeSnap(2, istToUtcMs(2026, 11, 22, 9, 16, 1), 24105, 120, {
        lastFillQuantityUnits: 20
      })
    ]
  },
  {
    id: "hundred",
    title: "100-Snapshot Replay (SP-04 / SP-20)",
    summary:
      "100 snapshots across 09:15:00–09:18:18 IST (+50 units/step). 0 Execution records; live and replay match strictly.",
    events: Array.from({ length: 100 }, (_, i) => {
      const totalSec = i * 2;
      const min = 15 + Math.floor(totalSec / 60);
      const sec = totalSec % 60;
      return makeSnap(
        i + 1,
        istToUtcMs(2026, 11, 22, 9, min, sec),
        24100 + ((i % 7) - 3) * 5,
        10000 + i * 50,
        { lastFillQuantityUnits: 50 }
      );
    })
  }
];
