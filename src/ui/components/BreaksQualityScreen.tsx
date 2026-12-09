import type { EngineRunResult } from "../../contracts/engine.js";
import { formatIstTime, formatNumber } from "../../core/helpers.js";

interface BreaksQualityScreenProps {
  readonly result: EngineRunResult;
}

const CAPABILITY_ROWS = [
  { key: "c1ContractIdentity", label: "C1 · Contract identity & expiry" },
  { key: "c2LastPrice", label: "C2 · Sampled last price" },
  { key: "c3DayVolume", label: "C3 · Cumulative day volume" },
  { key: "c4OpenInterest", label: "C4 · Open interest" },
  { key: "c5RestingDepth5Levels", label: "C5 · 5-level resting depth" },
  { key: "c6ExchangeTime", label: "C6 · Exchange timestamp (IST)" },
  { key: "c7EachTradeExact", label: "C7 · Every trade exact" },
  { key: "c8VenueTradeSide", label: "C8 · Venue trade side" },
  { key: "c9SourceSequence", label: "C9 · Source sequence number" },
  { key: "c10TickHistory", label: "C10 · Historical tick replay" }
] as const;

export function BreaksQualityScreen({ result }: BreaksQualityScreenProps) {
  const { quality } = result;

  return (
    <div className="stack">
      {quality.sequenceWarning && (
        <div className="notice-banner danger">
          <span>
            <strong>Sequence Warning (SP-17):</strong> {quality.sequenceWarning}
          </span>
          <span className="pill pill-red">C9 Source Sequence: OFF</span>
        </div>
      )}

      <div className="kpi-grid">
        <div className="kpi">
          <div className="kpi-label">Feed Type</div>
          <div className="kpi-value">{quality.feedType}</div>
          <div className="kpi-meta">Read-only adapter</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Time Coverage</div>
          <div className="kpi-value">{quality.coveragePercent.toFixed(1)}%</div>
          <div className="kpi-meta">
            <strong>{quality.accuracyNotice}</strong>
          </div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Detected Breaks</div>
          <div className="kpi-value">{quality.breakCount}</div>
          <div className="kpi-meta">All 6 break kinds tracked</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Duplicate Ticks</div>
          <div className="kpi-value">{quality.repeatCount}</div>
          <div className="kpi-meta">SP-16 · +0 volume added</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Not Seen Baseline</div>
          <div className="kpi-value">{formatNumber(quality.notSeenUnits)}</div>
          <div className="kpi-meta">{quality.notSeenLabel}</div>
        </div>
      </div>

      <div className="grid-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Screen 03 — Breaks Log (SP-12 to SP-15)</h2>
              <p className="card-subtitle">
                Every break keeps volume separate as not placed, no side — never invented into bars.
              </p>
            </div>
            <span className="pill pill-amber">{quality.accuracyNotice}</span>
          </div>

          {quality.breaks.length === 0 ? (
            <div className="muted">No breaks detected in this stream.</div>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Kind</th>
                  <th>Window (IST)</th>
                  <th>Volume During Break</th>
                  <th>Labels</th>
                </tr>
              </thead>
              <tbody>
                {quality.breaks.map((brk, idx) => (
                  <tr key={idx}>
                    <td>
                      <span className="pill pill-amber mono">{brk.kind}</span>
                    </td>
                    <td className="mono">
                      {formatIstTime(brk.startUtcMs)} → {formatIstTime(brk.endUtcMs)}
                    </td>
                    <td style={{ fontSize: 12 }}>{brk.volumeDuringBreakText}</td>
                    <td className="muted mono" style={{ fontSize: 11 }}>
                      {brk.priceLabel} · {brk.sideLabel}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Feed Capabilities Matrix (C1–C10)</h2>
              <p className="card-subtitle">
                Capabilities strictly gate what is shown vs marked &ldquo;Not available on this feed&rdquo;.
              </p>
            </div>
          </div>

          <table className="table">
            <thead>
              <tr>
                <th>Capability</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {CAPABILITY_ROWS.map((row) => {
                const enabled = quality.capabilities[row.key];
                return (
                  <tr key={row.key}>
                    <td>{row.label}</td>
                    <td>
                      <span className={`pill ${enabled ? "pill-green" : "pill-red"}`}>
                        {enabled ? "AVAILABLE" : "NOT AVAILABLE"}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
}
