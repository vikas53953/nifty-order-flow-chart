import type { GatedOutputKey } from "../../contracts/capabilities.js";
import type { EngineRunResult } from "../../contracts/engine.js";
import { convertUnitsToLots, formatIstTime, formatNumber } from "../../core/helpers.js";

const GATED_OUTPUT_LABELS: readonly { readonly key: GatedOutputKey; readonly label: string }[] = [
  { key: "footprint_cells", label: "Footprint cells" },
  { key: "delta", label: "Delta" },
  { key: "cvd", label: "Cumulative delta (CVD)" },
  { key: "imbalance", label: "Buy / sell imbalance" },
  { key: "price_profile", label: "Price volume profile" },
  { key: "poc", label: "Point of control (POC)" },
  { key: "tape", label: "Exact trade-by-trade list" }
];

interface WorkspaceScreenProps {
  readonly result: EngineRunResult;
  readonly unitMode: "lots" | "units";
  readonly onToggleUnitMode: (mode: "lots" | "units") => void;
  readonly onOpenQuality: () => void;
  readonly onOpenReplay: () => void;
}

export function WorkspaceScreen({
  result,
  unitMode,
  onToggleUnitMode,
  onOpenQuality,
  onOpenReplay
}: WorkspaceScreenProps) {
  const { chart, quality, dailyReconciliation, snapshots } = result;
  const lotSize = chart.lotSizeUnits;
  const activeContractSnapshots = snapshots.filter(
    (s) =>
      s.contract.symbol === chart.contractSymbol &&
      s.contract.expiry === chart.expiry
  );
  const latestSnapshot =
    activeContractSnapshots.length > 0
      ? activeContractSnapshots[activeContractSnapshots.length - 1]!
      : null;

  function fmtQty(units: number): string {
    if (unitMode === "lots") {
      const lots = convertUnitsToLots(units, lotSize);
      const formatted = Number.isInteger(lots) ? formatNumber(lots) : lots.toFixed(2);
      return `${formatted} L`;
    }
    return `${formatNumber(units)} u`;
  }

  // Compute SVG geometry for the sampled price chart
  const allPoints = chart.priceSegments.flatMap((s) => s.points);
  const svgW = 760;
  const svgH = 240;
  const padL = 62;
  const padR = 20;
  const padT = 20;
  const padB = 34;
  const plotW = svgW - padL - padR;
  const plotH = svgH - padT - padB;

  const minTime =
    allPoints.length > 0
      ? Math.min(...allPoints.map((p) => p.exchangeTimeUtcMs))
      : 0;
  const maxTime =
    allPoints.length > 0
      ? Math.max(...allPoints.map((p) => p.exchangeTimeUtcMs))
      : 1;
  const timeSpan = Math.max(1000, maxTime - minTime);

  const rawMinPrice =
    allPoints.length > 0 ? Math.min(...allPoints.map((p) => p.price)) : 24090;
  const rawMaxPrice =
    allPoints.length > 0 ? Math.max(...allPoints.map((p) => p.price)) : 24130;
  const minPrice = rawMinPrice - 5;
  const maxPrice = rawMaxPrice + 5;
  const priceSpan = Math.max(1, maxPrice - minPrice);

  function xForTime(t: number): number {
    return padL + ((t - minTime) / timeSpan) * plotW;
  }

  function yForPrice(p: number): number {
    return padT + ((maxPrice - p) / priceSpan) * plotH;
  }

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => minPrice + f * priceSpan);
  const maxBarVolume = Math.max(1, ...chart.bars.map((b) => b.volumeUnits));

  return (
    <div className="stack">
      <div className="notice-banner">
        <span>
          <strong>{chart.dataSourceLabel}</strong> · {chart.contractSymbol}{" "}
          <strong>{chart.expiry}</strong> · Lot size {lotSize} units · All times in{" "}
          <strong>IST (UTC+05:30)</strong> · {chart.irregularFeedNotice}
        </span>
        <div className="pill-row">
          <button
            type="button"
            className={`btn ${unitMode === "lots" ? "btn-primary" : ""}`}
            onClick={() => onToggleUnitMode("lots")}
          >
            Lots (L)
          </button>
          <button
            type="button"
            className={`btn ${unitMode === "units" ? "btn-primary" : ""}`}
            onClick={() => onToggleUnitMode("units")}
          >
            Units (u)
          </button>
          <button type="button" className="btn" onClick={onOpenQuality}>
            Data Quality ({quality.breakCount} breaks)
          </button>
          <button type="button" className="btn" onClick={onOpenReplay}>
            Replay Controls
          </button>
        </div>
      </div>

      <div className="workspace-grid">
        {/* Left: Sampled Price Chart + Sampled Volume Bars + Daily Reconciliation */}
        <div className="stack">
          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">
                  Screen 01 — Sampled Price Chart ({chart.contractSymbol} {chart.expiry})
                </h2>
                <p className="card-subtitle">
                  Observed snapshot prices only · line breaks across gaps &gt;5s · price: exact, side: unknown
                </p>
              </div>
              <div className="pill-row">
                <span className="pill pill-amber">{chart.dataSourceLabel}</span>
                {latestSnapshot && (
                  <span className="pill pill-accent mono">
                    Last: {latestSnapshot.lastPrice.toFixed(2)} ({formatIstTime(latestSnapshot.exchangeTimeUtcMs)} IST)
                  </span>
                )}
              </div>
            </div>

            <div className="chart-box">
              <svg
                viewBox={`0 0 ${svgW} ${svgH}`}
                width="100%"
                height={svgH}
                role="img"
                aria-label="Sampled price chart"
              >
                {/* Horizontal grid lines */}
                {yTicks.map((tick, idx) => {
                  const y = yForPrice(tick);
                  return (
                    <g key={idx}>
                      <line
                        x1={padL}
                        x2={svgW - padR}
                        y1={y}
                        y2={y}
                        stroke="#243244"
                        strokeDasharray="3 4"
                      />
                      <text
                        x={padL - 8}
                        y={y + 4}
                        fill="#8ea1b8"
                        fontSize="11"
                        fontFamily="monospace"
                        textAnchor="end"
                      >
                        {tick.toFixed(0)}
                      </text>
                    </g>
                  );
                })}

                {/* Gap bands ("No data") */}
                {chart.gapMarkers.map((gap, idx) => {
                  const x1 = xForTime(gap.startUtcMs);
                  const x2 = xForTime(gap.endUtcMs);
                  const w = Math.max(12, x2 - x1);
                  return (
                    <g key={idx}>
                      <rect
                        x={x1}
                        y={padT}
                        width={w}
                        height={plotH}
                        fill="rgba(248, 113, 113, 0.14)"
                        stroke="rgba(248, 113, 113, 0.55)"
                        strokeDasharray="4 4"
                      />
                      <text
                        x={x1 + w / 2}
                        y={padT + 18}
                        fill="#fca5a5"
                        fontSize="11"
                        fontWeight="700"
                        textAnchor="middle"
                      >
                        {gap.label}
                      </text>
                      <text
                        x={x1 + w / 2}
                        y={padT + 33}
                        fill="#fecaca"
                        fontSize="10"
                        fontFamily="monospace"
                        textAnchor="middle"
                      >
                        {gap.startIst}–{gap.endIst}
                      </text>
                    </g>
                  );
                })}

                {/* Continuous price segments (never drawn across gaps) */}
                {chart.priceSegments.map((seg, segIdx) => {
                  if (seg.points.length === 0) return null;
                  const pathD = seg.points
                    .map(
                      (pt, ptIdx) =>
                        `${ptIdx === 0 ? "M" : "L"} ${xForTime(pt.exchangeTimeUtcMs).toFixed(1)} ${yForPrice(pt.price).toFixed(1)}`
                    )
                    .join(" ");
                  return (
                    <g key={segIdx}>
                      {seg.points.length > 1 && (
                        <path
                          d={pathD}
                          fill="none"
                          stroke="#38bdf8"
                          strokeWidth="2.5"
                          strokeLinejoin="round"
                        />
                      )}
                      {seg.points.map((pt, ptIdx) => (
                        <circle
                          key={ptIdx}
                          cx={xForTime(pt.exchangeTimeUtcMs)}
                          cy={yForPrice(pt.price)}
                          r="4"
                          fill="#0ea5e9"
                          stroke="#e6edf5"
                          strokeWidth="1.2"
                        >
                          <title>
                            {pt.exchangeTimeIst} IST · {pt.price} (price: {pt.priceLabel}, side: {pt.sideLabel})
                          </title>
                        </circle>
                      ))}
                    </g>
                  );
                })}

                {/* X-axis IST labels (spaced cleanly without overlap) */}
                {allPoints
                  .filter((_, idx) => {
                    if (allPoints.length <= 6) return true;
                    const step = Math.ceil(allPoints.length / 6);
                    return (
                      idx === 0 ||
                      idx === allPoints.length - 1 ||
                      (idx % step === 0 && allPoints.length - 1 - idx >= step)
                    );
                  })
                  .map((pt, idx) => (
                    <text
                      key={idx}
                      x={xForTime(pt.exchangeTimeUtcMs)}
                      y={svgH - 10}
                      fill="#8ea1b8"
                      fontSize="10"
                      fontFamily="monospace"
                      textAnchor="middle"
                    >
                      {pt.exchangeTimeIst}
                    </text>
                  ))}
              </svg>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Sampled Bar Volume &amp; Daily Reconciliation</h2>
                <p className="card-subtitle">
                  All interval volume is labeled: <strong>not placed, no side</strong> · no price row allocation
                </p>
              </div>
              <span
                className={`pill ${
                  dailyReconciliation.differenceUnits === 0 ? "pill-green" : "pill-red"
                } mono`}
              >
                Reconciliation Diff: {dailyReconciliation.differenceUnits}
              </span>
            </div>

            <div className="stack" style={{ gap: 10, marginBottom: 14 }}>
              {chart.bars.map((bar) => {
                const pct = Math.max(4, Math.round((bar.volumeUnits / maxBarVolume) * 100));
                return (
                  <div key={bar.barStartUtcMs}>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        fontSize: 12,
                        marginBottom: 4
                      }}
                    >
                      <span className="mono">
                        {bar.barStartIst}–{bar.barEndIst} IST
                      </span>
                      <span className="mono">
                        <strong>{fmtQty(bar.volumeUnits)}</strong> · price: {bar.priceLabel} · side: {bar.sideLabel}
                      </span>
                    </div>
                    <div
                      style={{
                        height: 14,
                        background: "#0c1118",
                        borderRadius: 6,
                        border: "1px solid #263448",
                        overflow: "hidden"
                      }}
                    >
                      <div
                        style={{
                          width: `${bar.volumeUnits > 0 ? pct : 0}%`,
                          height: "100%",
                          background: "linear-gradient(90deg, #0284c7, #38bdf8)"
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="kpi-grid">
              <div className="kpi">
                <div className="kpi-label">Not Seen (Late Start)</div>
                <div className="kpi-value">{fmtQty(dailyReconciliation.notSeenUnits)}</div>
                <div className="kpi-meta">not_placed · unknown</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Bar Volume</div>
                <div className="kpi-value">{fmtQty(dailyReconciliation.barUnits)}</div>
                <div className="kpi-meta">not_placed · unknown</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Break Volume</div>
                <div className="kpi-value">{fmtQty(dailyReconciliation.breakUnits)}</div>
                <div className="kpi-meta">not_placed · unknown</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Edge Volume</div>
                <div className="kpi-value">{fmtQty(dailyReconciliation.edgeUnits)}</div>
                <div className="kpi-meta">SP-18 cross-bar</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Last Day Volume</div>
                <div className="kpi-value">
                  {fmtQty(dailyReconciliation.lastDayVolumeUnits)}
                </div>
                <div className="kpi-meta">Diff: {dailyReconciliation.differenceUnits}</div>
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">{chart.quoteHistoryTitle}</h2>
                <p className="card-subtitle">
                  Observed snapshots for {chart.contractSymbol} {chart.expiry} ({activeContractSnapshots.length} raw · {quality.repeatCount} duplicate)
                </p>
              </div>
            </div>
            <div style={{ maxHeight: 240, overflowY: "auto" }}>
              <table className="table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Exchange Time (IST)</th>
                    <th>Last Price</th>
                    <th>Day Volume</th>
                    <th>Last Fill</th>
                    <th>Labels</th>
                  </tr>
                </thead>
                <tbody>
                  {[...activeContractSnapshots].reverse().slice(0, 15).map((snap) => (
                    <tr key={snap.arrivalNumber}>
                      <td className="mono muted">{snap.arrivalNumber}</td>
                      <td className="mono">{formatIstTime(snap.exchangeTimeUtcMs)}</td>
                      <td className="mono">{snap.lastPrice.toFixed(2)}</td>
                      <td className="mono">{fmtQty(snap.dayVolumeUnits)}</td>
                      <td className="mono muted">{fmtQty(snap.lastFillQuantityUnits)}</td>
                      <td className="muted" style={{ fontSize: 11 }}>
                        price: exact · side: unknown
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        {/* Right: Gated Outputs ("Not available on this feed") + 5-Level Resting Depth */}
        <div className="stack">
          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Gated Order-Flow Outputs (SP-08)</h2>
                <p className="card-subtitle">
                  Snapshot-only feed · observed values only · never 0 or blank
                </p>
              </div>
            </div>
            <div className="stack" style={{ gap: 8 }}>
              {GATED_OUTPUT_LABELS.map((item) => (
                <div key={item.key} className="gated-row">
                  <span style={{ fontWeight: 500 }}>{item.label}</span>
                  <span className="gated-value">
                    {quality.unavailableOutputs[item.key]}
                  </span>
                </div>
              ))}
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">5-Level Resting Depth (C5)</h2>
                <p className="card-subtitle">
                  Observed resting bids &amp; asks from latest snapshot
                </p>
              </div>
            </div>
            {latestSnapshot ? (
              <div className="depth-grid">
                <div className="stack" style={{ gap: 4 }}>
                  <div className="kpi-label">Bids</div>
                  {latestSnapshot.depth.bids.map((lvl, idx) => (
                    <div key={idx} className="depth-row depth-bid">
                      <span>{lvl.price.toFixed(2)}</span>
                      <span>{fmtQty(lvl.quantityUnits)}</span>
                    </div>
                  ))}
                </div>
                <div className="stack" style={{ gap: 4 }}>
                  <div className="kpi-label">Asks</div>
                  {latestSnapshot.depth.asks.map((lvl, idx) => (
                    <div key={idx} className="depth-row depth-ask">
                      <span>{lvl.price.toFixed(2)}</span>
                      <span>{fmtQty(lvl.quantityUnits)}</span>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div className="muted">No snapshots loaded yet.</div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
