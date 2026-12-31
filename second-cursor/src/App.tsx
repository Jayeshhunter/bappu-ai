import { useEffect, useRef, useState } from 'react';
import { SecondCursor } from './components/SecondCursor';
import { PRESET_ACTIONS, SAMPLE_IMAGE_SIZE } from './presets';
import type { ScreenAction, StageSize } from './types/action';
import './App.css';

interface LogEntry {
  id: number;
  time: string;
  action: ScreenAction;
}

export default function App() {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [stageSize, setStageSize] = useState<StageSize>(SAMPLE_IMAGE_SIZE);
  const [screenshotUrl, setScreenshotUrl] = useState<string | null>(null);
  const [screenshotNaturalSize, setScreenshotNaturalSize] = useState<StageSize | null>(null);

  const [currentAction, setCurrentAction] = useState<ScreenAction | null>(null);
  const [actionId, setActionId] = useState(0);
  const [jsonInput, setJsonInput] = useState(() => JSON.stringify(PRESET_ACTIONS[0].action, null, 2));
  const [error, setError] = useState<string | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [isRunningSequence, setIsRunningSequence] = useState(false);

  const sequenceRef = useRef<ScreenAction[]>([]);
  const logSeqRef = useRef(0);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;

    const updateSize = () => {
      const rect = el.getBoundingClientRect();
      setStageSize({ width: Math.round(rect.width), height: Math.round(rect.height) });
    };

    updateSize();
    const observer = new ResizeObserver(updateSize);
    observer.observe(el);
    return () => observer.disconnect();
  }, [screenshotUrl]);

  useEffect(() => {
    return () => {
      if (screenshotUrl) URL.revokeObjectURL(screenshotUrl);
    };
  }, [screenshotUrl]);

  const dispatchAction = (action: ScreenAction) => {
    const normalized: ScreenAction = {
      ...action,
      image_size:
        action.image_size ??
        (screenshotNaturalSize ? screenshotNaturalSize : SAMPLE_IMAGE_SIZE),
    };
    setCurrentAction(normalized);
    setActionId((id) => id + 1);
    setError(null);
    setLogs((prev) => [
      {
        id: ++logSeqRef.current,
        time: new Date().toLocaleTimeString(),
        action: normalized,
      },
      ...prev.slice(0, 14),
    ]);
  };

  const handleActionComplete = () => {
    if (sequenceRef.current.length === 0) {
      setIsRunningSequence(false);
      return;
    }
    const [next, ...rest] = sequenceRef.current;
    sequenceRef.current = rest;
    window.setTimeout(() => dispatchAction(next), 320);
  };

  const runSequence = (actions: ScreenAction[]) => {
    if (actions.length === 0) {
      setError('JSON array is empty.');
      return;
    }
    const [first, ...rest] = actions;
    sequenceRef.current = rest;
    setIsRunningSequence(rest.length > 0);
    dispatchAction(first);
  };

  const handleRunJson = () => {
    try {
      const parsed = JSON.parse(jsonInput);
      if (Array.isArray(parsed)) {
        runSequence(parsed as ScreenAction[]);
      } else if (
        parsed &&
        typeof parsed === 'object' &&
        Array.isArray(parsed.actions) &&
        parsed.actions.length > 0
      ) {
        runSequence(parsed.actions as ScreenAction[]);
      } else if (parsed && typeof parsed === 'object' && 'action' in parsed) {
        sequenceRef.current = [];
        setIsRunningSequence(false);
        dispatchAction(parsed as ScreenAction);
      } else {
        setError(
          'Expected a screen_agent.py JSON object (with an "actions" array) or an array of action objects.',
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Invalid JSON');
    }
  };

  const handleRunDemoSequence = () => {
    const demo = [
      PRESET_ACTIONS[0].action,
      PRESET_ACTIONS[1].action,
      PRESET_ACTIONS[2].action,
      PRESET_ACTIONS[3].action,
      PRESET_ACTIONS[6].action,
    ];
    setJsonInput(JSON.stringify(demo, null, 2));
    const [first, ...rest] = demo;
    sequenceRef.current = rest;
    setIsRunningSequence(true);
    dispatchAction(first);
  };

  const handleUploadScreenshot = (file: File | undefined) => {
    if (!file) return;
    if (screenshotUrl) URL.revokeObjectURL(screenshotUrl);
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      setScreenshotNaturalSize({ width: img.naturalWidth, height: img.naturalHeight });
    };
    img.src = url;
    setScreenshotUrl(url);
  };

  const activeSourceSize =
    currentAction?.image_size ?? screenshotNaturalSize ?? SAMPLE_IMAGE_SIZE;

  return (
    <div className="app">
      <header className="topbar">
        <div>
          <h1>Bappu AI — Second Cursor</h1>
          <p className="subtitle">
            Independent visual cursor driven by <code>screen_agent.py</code> JSON output.
          </p>
        </div>
        <div className="topbar-actions">
          <label className="btn btn-secondary file-btn">
            Upload Screenshot
            <input
              type="file"
              accept="image/*"
              hidden
              onChange={(e) => handleUploadScreenshot(e.target.files?.[0])}
            />
          </label>
          {screenshotUrl && (
            <button
              className="btn btn-secondary"
              onClick={() => {
                URL.revokeObjectURL(screenshotUrl);
                setScreenshotUrl(null);
                setScreenshotNaturalSize(null);
              }}
            >
              Reset Mock Stage
            </button>
          )}
          <button className="btn btn-primary" onClick={handleRunDemoSequence} disabled={isRunningSequence}>
            {isRunningSequence ? 'Running Sequence…' : 'Run Demo Sequence'}
          </button>
        </div>
      </header>

      <main className="layout">
        <section className="stage-panel">
          <div className="stage-meta">
            <span>
              Stage: <strong>{stageSize.width}×{stageSize.height}</strong> px
            </span>
            <span>
              Source coords: <strong>{activeSourceSize.width}×{activeSourceSize.height}</strong> px
            </span>
            <span>Your real mouse moves independently inside this stage.</span>
          </div>

          <div
            ref={stageRef}
            className="stage"
            style={{
              aspectRatio: `${(screenshotNaturalSize ?? SAMPLE_IMAGE_SIZE).width} / ${(screenshotNaturalSize ?? SAMPLE_IMAGE_SIZE).height}`,
            }}
          >
            {screenshotUrl ? (
              <img src={screenshotUrl} alt="Uploaded screenshot" className="stage-img" draggable={false} />
            ) : (
              <div className="mock-desktop">
                <div className="mock-browser-bar">
                  <div className="mock-dots">
                    <span />
                    <span />
                    <span />
                  </div>
                  <div className="mock-search">Search or enter address…</div>
                </div>

                <div className="mock-grid">
                  <div className="mock-icon mock-icon-file">
                    <div className="mock-glyph">PDF</div>
                    <span>report.pdf</span>
                  </div>

                  <div className="mock-icon mock-icon-folder">
                    <div className="mock-glyph">DIR</div>
                    <span>Archive</span>
                  </div>

                  <div className="mock-terminal">
                    <div className="mock-pane-title">PowerShell</div>
                    <code>PS bappu-ai&gt; python screen_agent.py "click start"</code>
                    <code className="mock-err">
                      ERROR: Connection refused at http://localhost:1234/api/v1/chat
                    </code>
                    <code className="mock-dim">Make sure LM Studio local server is running.</code>
                  </div>

                  <div className="mock-logs">
                    <div className="mock-pane-title">Logs</div>
                    <div>[21:32:01] Listening for wake phrase…</div>
                    <div>[21:32:05] Screenshot captured (1280×720)</div>
                    <div>[21:32:06] Sending image to qwen/qwen3-vl-4b</div>
                    <div>[21:32:08] Parsed action: click (640, 112)</div>
                    <div>[21:32:09] Awaiting next instruction…</div>
                  </div>
                </div>
              </div>
            )}

            <SecondCursor
              action={currentAction}
              actionId={actionId}
              stageSize={stageSize}
              label="AI Cursor"
              onActionComplete={handleActionComplete}
            />
          </div>

          <div className="preset-bar">
            {PRESET_ACTIONS.map((preset) => (
              <button
                key={preset.label}
                className="chip"
                onClick={() => {
                  sequenceRef.current = [];
                  setIsRunningSequence(false);
                  setJsonInput(JSON.stringify(preset.action, null, 2));
                  dispatchAction(preset.action);
                }}
              >
                {preset.label}
              </button>
            ))}
          </div>
        </section>

        <aside className="side-panel">
          <div className="card">
            <div className="card-header">
              <h2>Action JSON</h2>
              <button className="btn btn-primary btn-sm" onClick={handleRunJson}>
                Execute
              </button>
            </div>
            <p className="hint">
              Paste a single response or JSON array from <code>screen_agent.py</code>.
            </p>
            <textarea
              className="json-input"
              value={jsonInput}
              onChange={(e) => setJsonInput(e.target.value)}
              spellCheck={false}
            />
            {error && <div className="error-box">{error}</div>}
          </div>

          <div className="card log-card">
            <h2>Action Log</h2>
            {logs.length === 0 ? (
              <p className="hint">Trigger a preset or execute JSON to see cursor actions.</p>
            ) : (
              <ul className="log-list">
                {logs.map((entry) => (
                  <li key={entry.id} className="log-item">
                    <div className="log-top">
                      <span className={`log-badge log-badge--${entry.action.found ? entry.action.action : 'none'}`}>
                        {entry.action.action}
                      </span>
                      <span className="log-time">{entry.time}</span>
                    </div>
                    <div className="log-detail">
                      {entry.action.target ?? entry.action.reason ?? '—'}
                      {entry.action.coordinates
                        ? ` (${entry.action.coordinates.x}, ${entry.action.coordinates.y})`
                        : ''}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </aside>
      </main>
    </div>
  );
}
