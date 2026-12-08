import { useEffect, useMemo, useRef, useState } from "react";
import type { ActiveScreen, PermissionRecord, PermissionSwitchId } from "../contracts/permissions.js";
import { createSnapshotOnlyAdapter } from "../core/adapter.js";
import { runLiveStream, runSyntheticReplay } from "../core/engine.js";
import { createPermissionGate } from "../core/permissions.js";
import { SPRINT1_RULE_VERSIONS, SYNTHETIC_SCENARIOS } from "../core/scenarios.js";
import { BreaksQualityScreen } from "./components/BreaksQualityScreen.js";
import { PermissionsScreen } from "./components/PermissionsScreen.js";
import { ReplayScreen } from "./components/ReplayScreen.js";
import { WorkspaceScreen } from "./components/WorkspaceScreen.js";

export function App() {
  const gateRef = useRef(createPermissionGate());
  const [gateState, setGateState] = useState(() => gateRef.current.getState());
  // SP-24 / F07: App ALWAYS opens on the Permissions screen with no market data visible.
  const [activeScreen, setActiveScreen] = useState<ActiveScreen>("permissions");
  const [syntheticStarted, setSyntheticStarted] = useState(false);

  const [selectedScenarioId, setSelectedScenarioId] = useState<string>("primary");
  const scenario =
    SYNTHETIC_SCENARIOS.find((s) => s.id === selectedScenarioId) ??
    SYNTHETIC_SCENARIOS[0]!;

  const [stepCount, setStepCount] = useState<number>(scenario.events.length);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [unitMode, setUnitMode] = useState<"lots" | "units">("lots");

  useEffect(() => {
    if (!isPlaying) return;
    if (stepCount >= scenario.events.length) {
      setIsPlaying(false);
      return;
    }
    const timer = window.setInterval(() => {
      setStepCount((prev) => {
        if (prev >= scenario.events.length) {
          setIsPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, 450);
    return () => window.clearInterval(timer);
  }, [isPlaying, stepCount, scenario.events.length]);

  const activeEvents = useMemo(
    () => scenario.events.slice(0, Math.max(1, stepCount)),
    [scenario.events, stepCount]
  );

  const { replayResult, liveMatchesReplay } = useMemo(() => {
    const options = {
      adapter: createSnapshotOnlyAdapter(),
      barDurationSeconds: 60,
      gapThresholdSeconds: 5,
      ruleVersions: SPRINT1_RULE_VERSIONS,
      isSyntheticData: true
    } as const;
    const replay = runSyntheticReplay(activeEvents, options);
    const live = runLiveStream(activeEvents, options);
    const equal = JSON.stringify(replay) === JSON.stringify(live);
    return { replayResult: replay, liveMatchesReplay: equal };
  }, [activeEvents]);

  function handleTryEnableSwitch(
    switchId: PermissionSwitchId,
    record: PermissionRecord | null
  ) {
    const next = gateRef.current.tryEnableSwitch(switchId, record);
    setGateState(next);
  }

  function handleStartSyntheticReplay() {
    setSyntheticStarted(true);
    setStepCount(scenario.events.length);
    setIsPlaying(false);
    setActiveScreen("workspace");
  }

  function handleSelectScenario(id: string) {
    const next = SYNTHETIC_SCENARIOS.find((s) => s.id === id);
    if (!next) return;
    setSelectedScenarioId(id);
    setStepCount(next.events.length);
    setIsPlaying(false);
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-title">Nifty Futures Order-Flow Chart</span>
          <span className="pill pill-accent">Sprint 1 · Observed Values Only</span>
          {syntheticStarted && activeScreen !== "permissions" && (
            <span className="pill pill-amber">Made-up data</span>
          )}
          <span className="pill">Read-only · No broker · No orders</span>
        </div>

        <nav className="nav-tabs" aria-label="Screens">
          <button
            type="button"
            className={`nav-tab ${activeScreen === "permissions" ? "active" : ""}`}
            onClick={() => setActiveScreen("permissions")}
          >
            04 · Permissions
          </button>
          <button
            type="button"
            className={`nav-tab ${activeScreen === "workspace" ? "active" : ""}`}
            disabled={!syntheticStarted}
            onClick={() => setActiveScreen("workspace")}
          >
            01 · Chart Workspace
          </button>
          <button
            type="button"
            className={`nav-tab ${activeScreen === "breaks" ? "active" : ""}`}
            disabled={!syntheticStarted}
            onClick={() => setActiveScreen("breaks")}
          >
            03 · Breaks &amp; Quality
          </button>
          <button
            type="button"
            className={`nav-tab ${activeScreen === "replay" ? "active" : ""}`}
            disabled={!syntheticStarted}
            onClick={() => setActiveScreen("replay")}
          >
            05 · Made-up Replay
          </button>
        </nav>
      </header>

      <main className="main-content">
        {activeScreen === "permissions" && (
          <PermissionsScreen
            gateState={gateState}
            onTryEnableSwitch={handleTryEnableSwitch}
            onStartSyntheticReplay={handleStartSyntheticReplay}
          />
        )}

        {activeScreen === "workspace" && syntheticStarted && (
          <WorkspaceScreen
            result={replayResult}
            unitMode={unitMode}
            onToggleUnitMode={setUnitMode}
            onOpenQuality={() => setActiveScreen("breaks")}
            onOpenReplay={() => setActiveScreen("replay")}
          />
        )}

        {activeScreen === "breaks" && syntheticStarted && (
          <BreaksQualityScreen result={replayResult} />
        )}

        {activeScreen === "replay" && syntheticStarted && (
          <ReplayScreen
            scenarios={SYNTHETIC_SCENARIOS}
            selectedScenarioId={selectedScenarioId}
            onSelectScenario={handleSelectScenario}
            stepCount={stepCount}
            totalEvents={scenario.events.length}
            isPlaying={isPlaying}
            onTogglePlay={() => {
              if (!isPlaying && stepCount >= scenario.events.length) {
                setStepCount(1);
              }
              setIsPlaying((p) => !p);
            }}
            onStepForward={() =>
              setStepCount((prev) => Math.min(scenario.events.length, prev + 1))
            }
            onStepBack={() => setStepCount((prev) => Math.max(1, prev - 1))}
            onJumpToEnd={() => {
              setIsPlaying(false);
              setStepCount(scenario.events.length);
            }}
            onReset={() => {
              setIsPlaying(false);
              setStepCount(1);
            }}
            result={replayResult}
            liveMatchesReplay={liveMatchesReplay}
          />
        )}
      </main>

      <footer className="footer-bar">
        <span>
          Status: Proven on made-up data only · Not verified on a live broker feed
        </span>
        <span className="mono">
          Recording: OFF (0 bytes on disk) · Export: OFF (hidden) · Estimates: OFF
        </span>
      </footer>
    </div>
  );
}
