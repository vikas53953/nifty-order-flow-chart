import type { EngineRunResult } from "../../contracts/engine.js";
import type { SyntheticScenario } from "../../core/scenarios.js";

interface ReplayScreenProps {
  readonly scenarios: readonly SyntheticScenario[];
  readonly selectedScenarioId: string;
  readonly onSelectScenario: (id: string) => void;
  readonly stepCount: number;
  readonly totalEvents: number;
  readonly isPlaying: boolean;
  readonly onTogglePlay: () => void;
  readonly onStepForward: () => void;
  readonly onStepBack: () => void;
  readonly onJumpToEnd: () => void;
  readonly onReset: () => void;
  readonly result: EngineRunResult;
  readonly liveMatchesReplay: boolean;
}

export function ReplayScreen({
  scenarios,
  selectedScenarioId,
  onSelectScenario,
  stepCount,
  totalEvents,
  isPlaying,
  onTogglePlay,
  onStepForward,
  onStepBack,
  onJumpToEnd,
  onReset,
  result,
  liveMatchesReplay
}: ReplayScreenProps) {
  const { ruleVersions } = result;
  const pct = totalEvents > 0 ? Math.round((stepCount / totalEvents) * 100) : 0;

  return (
    <div className="stack">
      <div className="notice-banner">
        <span>
          <strong>Screen 05 — Made-Up Data Replay (F24 / SP-04 / SP-20 / SP-21):</strong>{" "}
          Runs locally with zero broker connection, zero Execution records, and 0 bytes
          written to disk.
        </span>
        <span className={`pill ${liveMatchesReplay ? "pill-green" : "pill-red"}`}>
          Live == Replay: {liveMatchesReplay ? "CONFIRMED" : "MISMATCH"}
        </span>
      </div>

      <div className="grid-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Synthetic Scenario &amp; Playback</h2>
              <p className="card-subtitle">
                Step one snapshot at a time or play the full deterministic fixture.
              </p>
            </div>
            <span className="pill pill-amber mono">
              Event {stepCount} / {totalEvents} ({pct}%)
            </span>
          </div>

          <div className="stack" style={{ gap: 10 }}>
            {scenarios.map((sc) => {
              const active = sc.id === selectedScenarioId;
              return (
                <button
                  key={sc.id}
                  type="button"
                  onClick={() => onSelectScenario(sc.id)}
                  className="switch-row"
                  style={{
                    textAlign: "left",
                    cursor: "pointer",
                    borderColor: active ? "#38bdf8" : undefined,
                    background: active ? "rgba(56, 189, 248, 0.1)" : undefined
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 700, color: "#e6edf5" }}>{sc.title}</div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      {sc.summary}
                    </div>
                  </div>
                  <span className={`pill ${active ? "pill-accent" : ""}`}>
                    {sc.events.length} events
                  </span>
                </button>
              );
            })}
          </div>

          <div
            style={{
              display: "flex",
              gap: 8,
              flexWrap: "wrap",
              marginTop: 14
            }}
          >
            <button type="button" className="btn btn-primary" onClick={onTogglePlay}>
              {isPlaying ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              className="btn"
              onClick={onStepBack}
              disabled={stepCount <= 1}
            >
              Step Back
            </button>
            <button
              type="button"
              className="btn"
              onClick={onStepForward}
              disabled={stepCount >= totalEvents}
            >
              Step +1
            </button>
            <button
              type="button"
              className="btn"
              onClick={onJumpToEnd}
              disabled={stepCount >= totalEvents}
            >
              Jump to End
            </button>
            <button type="button" className="btn" onClick={onReset}>
              Reset
            </button>
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Calculation Rule Versions (SP-20 / SP-21)</h2>
              <p className="card-subtitle">
                Every result stores all 5 calculation rule names and versions immutably.
              </p>
            </div>
            <span className="pill pill-accent mono">
              Ruleset {ruleVersions.rulesetVersion}
            </span>
          </div>

          <table className="table" style={{ marginBottom: 14 }}>
            <thead>
              <tr>
                <th>Rule Slot</th>
                <th>Rule Name</th>
                <th>Version</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Bar edge</td>
                <td className="mono">{ruleVersions.barEdge.name}</td>
                <td className="mono">{ruleVersions.barEdge.version}</td>
              </tr>
              <tr>
                <td>Row size</td>
                <td className="mono">{ruleVersions.rowSize.name}</td>
                <td className="mono">{ruleVersions.rowSize.version}</td>
              </tr>
              <tr>
                <td>Imbalance compare</td>
                <td className="mono">{ruleVersions.imbalanceCompare.name}</td>
                <td className="mono">{ruleVersions.imbalanceCompare.version}</td>
              </tr>
              <tr>
                <td>Value area</td>
                <td className="mono">{ruleVersions.valueArea.name}</td>
                <td className="mono">{ruleVersions.valueArea.version}</td>
              </tr>
              <tr>
                <td>Estimate rule</td>
                <td className="mono">{ruleVersions.estimateRule.name}</td>
                <td className="mono">{ruleVersions.estimateRule.version}</td>
              </tr>
            </tbody>
          </table>

          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Snapshots Processed</div>
              <div className="kpi-value">{result.snapshots.length}</div>
              <div className="kpi-meta">SP-04</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Execution Records</div>
              <div className="kpi-value">{result.executions.length}</div>
              <div className="kpi-meta">Always 0 on snapshot-only</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Market Data On Disk</div>
              <div className="kpi-value">0 B</div>
              <div className="kpi-meta">Recording OFF</div>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
