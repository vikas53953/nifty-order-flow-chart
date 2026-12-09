import { useState } from "react";
import {
  ALL_PERMISSION_SWITCHES,
  type PermissionGateSnapshot,
  type PermissionRecord,
  type PermissionSwitchId
} from "../../contracts/permissions.js";

const SWITCH_DESCRIPTIONS: Record<
  PermissionSwitchId,
  { readonly label: string; readonly detail: string }
> = {
  display: {
    label: "Live Market Display",
    detail: "Show real broker quotes on your private screen (blocked until broker terms are recorded)."
  },
  recording: {
    label: "Disk Recording",
    detail: "Save raw market snapshots to local disk (OFF in Sprint 1 — 0 bytes written)."
  },
  replay_recorded: {
    label: "Replay Recorded Files",
    detail: "Replay previously recorded broker files (OFF until recording terms are verified)."
  },
  estimates: {
    label: "Estimated Footprint / Delta",
    detail: "OFF by design (Decision D1: observed values only, no guessed order-flow numbers)."
  },
  export: {
    label: "Data Export",
    detail: "Export market data to external files (controls hidden while OFF)."
  }
};

interface PermissionsScreenProps {
  readonly gateState: PermissionGateSnapshot;
  readonly onTryEnableSwitch: (
    switchId: PermissionSwitchId,
    record: PermissionRecord | null
  ) => void;
  readonly onStartSyntheticReplay: () => void;
}

export function PermissionsScreen({
  gateState,
  onTryEnableSwitch,
  onStartSyntheticReplay
}: PermissionsScreenProps) {
  const [selectedSwitch, setSelectedSwitch] = useState<PermissionSwitchId>("display");
  const [source, setSource] = useState("");
  const [recordedDateIso, setRecordedDateIso] = useState("2026-12-08");
  const [wording, setWording] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const record: PermissionRecord = {
      switchId: selectedSwitch,
      source,
      recordedDateIso,
      wording
    };
    onTryEnableSwitch(selectedSwitch, record);
    if (selectedSwitch === "estimates") {
      setFeedback(
        `Blocked: "Estimated Footprint / Delta" stays OFF in Sprint 1 (observed values only, Decision D1).`
      );
    } else if (!source.trim() || !recordedDateIso.trim() || !wording.trim()) {
      setFeedback(
        `Blocked: "${SWITCH_DESCRIPTIONS[selectedSwitch].label}" stayed OFF because source, date, and wording are all required.`
      );
    } else {
      setFeedback(
        `Recorded permission for "${SWITCH_DESCRIPTIONS[selectedSwitch].label}" locally for this session.`
      );
      setSource("");
      setWording("");
    }
  }

  return (
    <div className="stack">
      <div className="notice-banner info">
        <span>
          <strong>Screen 04 — Permissions First (SP-24 / F07):</strong> No live broker
          connection is active and no market prices are shown here. All five permission
          switches start OFF and UNVERIFIED.
        </span>
        <button
          type="button"
          className="btn btn-primary"
          onClick={onStartSyntheticReplay}
        >
          Start Made-Up Day Replay (No Broker Needed)
        </button>
      </div>

      <div className="grid-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Five Permission Switches</h2>
              <p className="card-subtitle">
                Every switch requires a written source, date, and terms wording before it can turn ON.
              </p>
            </div>
            <span className="pill">Disk: {gateState.diskMarketDataBytes} bytes</span>
          </div>

          <div className="stack" style={{ gap: 10 }}>
            {ALL_PERMISSION_SWITCHES.map((id) => {
              const sw = gateState.switches[id];
              const meta = SWITCH_DESCRIPTIONS[id];
              return (
                <div key={id} className="switch-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{meta.label}</div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      {meta.detail}
                    </div>
                    {sw.record && (
                      <div className="muted mono" style={{ fontSize: 11, marginTop: 4 }}>
                        Source: {sw.record.source} · {sw.record.recordedDateIso}
                      </div>
                    )}
                  </div>
                  <div className="switch-status">
                    <span className={`status-dot ${sw.enabled ? "on" : ""}`} />
                    <span className={`pill ${sw.enabled ? "pill-green" : ""}`}>
                      {sw.enabled ? "ON" : "OFF"} · {sw.statusLabel}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Sprint 1 Safety Check &amp; Permission Log</h2>
              <p className="card-subtitle">
                Read-only local app · zero outbound network hosts · export controls hidden while OFF.
              </p>
            </div>
          </div>

          <div className="kpi-grid" style={{ marginBottom: 16 }}>
            <div className="kpi">
              <div className="kpi-label">Market Data Visible</div>
              <div className="kpi-value">
                {gateState.marketDataVisible ? "YES" : "NO"}
              </div>
              <div className="kpi-meta">Hidden on permission screen</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Disk Written</div>
              <div className="kpi-value">{gateState.diskMarketDataBytes} B</div>
              <div className="kpi-meta">Recording is OFF</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Outbound Hosts</div>
              <div className="kpi-value">{gateState.outboundHosts.length}</div>
              <div className="kpi-meta">No broker connected</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Order Controls</div>
              <div className="kpi-value">NONE</div>
              <div className="kpi-meta">Strictly read-only (SP-01)</div>
            </div>
          </div>

          <form onSubmit={handleSubmit} className="stack" style={{ gap: 10 }}>
            <div style={{ fontWeight: 600, fontSize: 13 }}>
              Test Permission Gate (Optional)
            </div>
            <div className="form-grid">
              <select
                className="input"
                value={selectedSwitch}
                onChange={(e) =>
                  setSelectedSwitch(e.target.value as PermissionSwitchId)
                }
                aria-label="Permission switch"
              >
                {ALL_PERMISSION_SWITCHES.map((id) => (
                  <option key={id} value={id}>
                    {SWITCH_DESCRIPTIONS[id].label}
                  </option>
                ))}
              </select>
              <input
                className="input"
                type="text"
                placeholder="Terms source (e.g. Broker terms v1.0)"
                value={source}
                onChange={(e) => setSource(e.target.value)}
              />
              <input
                className="input"
                type="date"
                value={recordedDateIso}
                onChange={(e) => setRecordedDateIso(e.target.value)}
              />
            </div>
            <input
              className="input"
              type="text"
              placeholder="Exact permission wording from terms"
              value={wording}
              onChange={(e) => setWording(e.target.value)}
            />
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
              <button type="submit" className="btn">
                Record Permission Switch
              </button>
              <span className="muted" style={{ fontSize: 12 }}>
                Leave any field blank to verify the gate refuses incomplete records.
              </span>
            </div>
            {feedback && (
              <div className="notice-banner" style={{ padding: "8px 12px" }}>
                {feedback}
              </div>
            )}
          </form>
        </section>
      </div>
    </div>
  );
}
