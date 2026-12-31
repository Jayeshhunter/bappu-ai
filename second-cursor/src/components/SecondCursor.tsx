import { useEffect, useRef, useState } from 'react';
import type { BBox, Point, ScreenAction, StageSize } from '../types/action';

export interface SecondCursorProps {
  /** Latest AI action matching screen_agent.py's ActionResponse schema. */
  action: ScreenAction | null;
  /** Increment or change this token to re-trigger the exact same action object. */
  actionId: number;
  /** Rendered width/height of the container the cursor overlays. */
  stageSize: StageSize;
  /** Optional display label on the cursor badge. */
  label?: string;
  /** Optional callback fired once the cursor finishes animating the action. */
  onActionComplete?: (action: ScreenAction) => void;
}

type CursorPhase =
  | 'idle'
  | 'moving'
  | 'pressing'
  | 'dragging'
  | 'typing'
  | 'reading'
  | 'scrolling'
  | 'hotkey'
  | 'waiting'
  | 'not_found';

interface Ripple {
  id: number;
  x: number;
  y: number;
  variant: 'left' | 'right' | 'middle' | 'double';
}

function scalePoint(point: Point | null | undefined, source: StageSize, target: StageSize): Point | null {
  if (!point || source.width <= 0 || source.height <= 0) return null;
  return {
    x: (point.x / source.width) * target.width,
    y: (point.y / source.height) * target.height,
  };
}

function scaleBBox(bbox: BBox | null | undefined, source: StageSize, target: StageSize): BBox | null {
  if (!bbox || source.width <= 0 || source.height <= 0) return null;
  return {
    x1: (bbox.x1 / source.width) * target.width,
    y1: (bbox.y1 / source.height) * target.height,
    x2: (bbox.x2 / source.width) * target.width,
    y2: (bbox.y2 / source.height) * target.height,
  };
}

function getSourceSize(action: ScreenAction | null, fallback: StageSize): StageSize {
  if (action?.image_size && action.image_size.width > 0 && action.image_size.height > 0) {
    return action.image_size;
  }
  return fallback;
}

const DIRECTION_ARROW: Record<string, string> = {
  up: '↑',
  down: '↓',
  left: '←',
  right: '→',
};

export function SecondCursor({
  action,
  actionId,
  stageSize,
  label = 'AI Cursor',
  onActionComplete,
}: SecondCursorProps) {
  const [pos, setPos] = useState<Point>({ x: 120, y: 120 });
  const [phase, setPhase] = useState<CursorPhase>('idle');
  const [moveDurationMs, setMoveDurationMs] = useState(520);
  const [ripples, setRipples] = useState<Ripple[]>([]);
  const [typedText, setTypedText] = useState('');
  const [activeBBox, setActiveBBox] = useState<BBox | null>(null);
  const [dragLine, setDragLine] = useState<{ from: Point; to: Point } | null>(null);
  const [statusPill, setStatusPill] = useState<string>('');
  const [activeKeys, setActiveKeys] = useState<string[]>([]);
  const [scrollInfo, setScrollInfo] = useState<{ direction: string; amount: number } | null>(null);
  const [readText, setReadText] = useState<string | null>(null);

  const rippleSeq = useRef(0);
  const timersRef = useRef<number[]>([]);
  const completeCbRef = useRef(onActionComplete);
  completeCbRef.current = onActionComplete;

  const clearTimers = () => {
    timersRef.current.forEach((id) => window.clearTimeout(id));
    timersRef.current = [];
  };

  const schedule = (fn: () => void, ms: number) => {
    const id = window.setTimeout(fn, ms);
    timersRef.current.push(id);
  };

  const spawnRipple = (point: Point, variant: Ripple['variant']) => {
    const id = ++rippleSeq.current;
    setRipples((prev) => [...prev, { id, x: point.x, y: point.y, variant }]);
    schedule(() => {
      setRipples((prev) => prev.filter((r) => r.id !== id));
    }, 850);
  };

  useEffect(() => {
    return () => clearTimers();
  }, []);

  useEffect(() => {
    if (!action || actionId === 0 || stageSize.width === 0 || stageSize.height === 0) return;

    clearTimers();
    setTypedText('');
    setDragLine(null);
    setActiveKeys([]);
    setScrollInfo(null);
    setReadText(null);

    const source = getSourceSize(action, stageSize);
    const bboxScaled = scaleBBox(action.bbox, source, stageSize);
    const pointScaled =
      scalePoint(action.coordinates, source, stageSize) ??
      (bboxScaled
        ? { x: (bboxScaled.x1 + bboxScaled.x2) / 2, y: (bboxScaled.y1 + bboxScaled.y2) / 2 }
        : null);
    const endScaled = scalePoint(action.end_coordinates, source, stageSize);

    setActiveBBox(bboxScaled);

    const targetLabel = action.target ? ` · ${action.target}` : '';

    if (!action.found || action.action === 'none') {
      setPhase('not_found');
      setStatusPill(`Not found${action.reason ? `: ${action.reason}` : ''}`);
      schedule(() => {
        setPhase('idle');
        setStatusPill('');
        completeCbRef.current?.(action);
      }, 1800);
      return;
    }

    const moveMs = pointScaled ? 540 : 0;

    if (pointScaled) {
      setMoveDurationMs(moveMs);
      setPhase('moving');
      setStatusPill(`${action.action.replace('_', ' ')}${targetLabel}`);
      setPos(pointScaled);
    }

    const finish = (delayMs: number) => {
      schedule(() => {
        setPhase('idle');
        setStatusPill('');
        completeCbRef.current?.(action);
      }, delayMs);
    };

    schedule(() => {
      const currentPoint = pointScaled ?? pos;

      switch (action.action) {
        case 'move': {
          setStatusPill(`Moved${targetLabel}`);
          finish(700);
          break;
        }
        case 'click': {
          setPhase('pressing');
          spawnRipple(currentPoint, 'left');
          setStatusPill(`Click${targetLabel}`);
          finish(650);
          break;
        }
        case 'double_click': {
          setPhase('pressing');
          spawnRipple(currentPoint, 'double');
          schedule(() => spawnRipple(currentPoint, 'double'), 180);
          setStatusPill(`Double click${targetLabel}`);
          finish(850);
          break;
        }
        case 'right_click': {
          setPhase('pressing');
          spawnRipple(currentPoint, 'right');
          setStatusPill(`Right click${targetLabel}`);
          finish(750);
          break;
        }
        case 'middle_click': {
          setPhase('pressing');
          spawnRipple(currentPoint, 'middle');
          setStatusPill(`Middle click${targetLabel}`);
          finish(750);
          break;
        }
        case 'drag': {
          if (pointScaled && endScaled) {
            setDragLine({ from: pointScaled, to: endScaled });
            setPhase('dragging');
            setStatusPill(`Dragging${targetLabel}`);
            spawnRipple(pointScaled, 'left');
            schedule(() => {
              setMoveDurationMs(720);
              setPos(endScaled);
            }, 140);
            schedule(() => {
              spawnRipple(endScaled, 'left');
              setPhase('idle');
              setDragLine(null);
              setStatusPill('');
              completeCbRef.current?.(action);
            }, 1050);
          } else {
            finish(500);
          }
          break;
        }
        case 'type': {
          const textToType = action.text ?? '';
          setPhase('typing');
          setStatusPill(`Typing${targetLabel}`);
          if (!textToType) {
            finish(700);
            break;
          }
          const stepMs = Math.max(28, Math.min(70, Math.floor(900 / textToType.length)));
          for (let i = 1; i <= textToType.length; i++) {
            schedule(() => {
              setTypedText(textToType.slice(0, i));
            }, i * stepMs);
          }
          finish(textToType.length * stepMs + 1100);
          break;
        }
        case 'press':
        case 'hotkey': {
          const keys = action.keys && action.keys.length > 0 ? action.keys : ['Enter'];
          setActiveKeys(keys);
          setPhase('hotkey');
          setStatusPill(`${action.action === 'hotkey' ? 'Hotkey' : 'Key'}${targetLabel}`);
          schedule(() => {
            setActiveKeys([]);
            setPhase('idle');
            setStatusPill('');
            completeCbRef.current?.(action);
          }, 1400);
          break;
        }
        case 'scroll': {
          const direction = action.direction ?? 'down';
          const amount = action.amount ?? 3;
          setScrollInfo({ direction, amount });
          setPhase('scrolling');
          setStatusPill(`Scroll ${direction} (${amount})${targetLabel}`);
          schedule(() => {
            setScrollInfo(null);
            setPhase('idle');
            setStatusPill('');
            completeCbRef.current?.(action);
          }, 1200);
          break;
        }
        case 'read': {
          setPhase('reading');
          setReadText(action.text ?? '(no text provided)');
          setStatusPill(`Reading${targetLabel}`);
          schedule(() => {
            setPhase('idle');
            setStatusPill('');
            completeCbRef.current?.(action);
          }, 2200);
          break;
        }
        case 'wait': {
          const secs = action.wait_seconds ?? 1;
          setPhase('waiting');
          setStatusPill(`Waiting ${secs}s`);
          schedule(() => {
            setPhase('idle');
            setStatusPill('');
            completeCbRef.current?.(action);
          }, Math.min(Math.max(secs * 1000, 600), 3000));
          break;
        }
        default: {
          finish(500);
        }
      }
    }, moveMs);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actionId]);

  const badgeText = statusPill || label;
  const cursorColor =
    phase === 'not_found'
      ? '#ef4444'
      : phase === 'reading'
        ? '#10b981'
        : phase === 'dragging'
          ? '#f59e0b'
          : '#38bdf8';

  const flipLeft = pos.x > stageSize.width - 230;
  const flipUp = pos.y > stageSize.height - 120;

  return (
    <div className="sc-overlay" aria-hidden="true">
      {/* Target bounding box highlight */}
      {activeBBox && (
        <div
          className={`sc-bbox ${phase === 'reading' ? 'sc-bbox--reading' : ''}`}
          style={{
            left: activeBBox.x1,
            top: activeBBox.y1,
            width: Math.max(activeBBox.x2 - activeBBox.x1, 4),
            height: Math.max(activeBBox.y2 - activeBBox.y1, 4),
          }}
        >
          {phase === 'reading' && <div className="sc-scanline" />}
        </div>
      )}

      {/* Drag trajectory line */}
      {dragLine && (
        <svg className="sc-drag-svg" width={stageSize.width} height={stageSize.height}>
          <line
            x1={dragLine.from.x}
            y1={dragLine.from.y}
            x2={dragLine.to.x}
            y2={dragLine.to.y}
            stroke="#f59e0b"
            strokeWidth="2.5"
            strokeDasharray="6 5"
          />
          <circle cx={dragLine.from.x} cy={dragLine.from.y} r="5" fill="#f59e0b" opacity="0.85" />
          <circle cx={dragLine.to.x} cy={dragLine.to.y} r="6" fill="none" stroke="#f59e0b" strokeWidth="2.5" />
        </svg>
      )}

      {/* Click ripple rings */}
      {ripples.map((r) => (
        <span
          key={r.id}
          className={`sc-ripple sc-ripple--${r.variant}`}
          style={{ left: r.x, top: r.y }}
        />
      ))}

      {/* Independent visual AI cursor */}
      <div
        className={`sc-cursor ${phase === 'pressing' || phase === 'dragging' ? 'sc-cursor--down' : ''}`}
        style={{
          transform: `translate3d(${pos.x}px, ${pos.y}px, 0)`,
          transition: `transform ${moveDurationMs}ms cubic-bezier(0.22, 1, 0.36, 1)`,
        }}
      >
        {phase === 'waiting' && <span className="sc-wait-ring" />}

        <svg className="sc-pointer" width="26" height="26" viewBox="0 0 26 26" fill="none">
          <path
            d="M3.2 2.4L21.8 11.1L13.1 13.7L10.3 22.4L3.2 2.4Z"
            fill={cursorColor}
            stroke="#0f172a"
            strokeWidth="1.8"
            strokeLinejoin="round"
          />
        </svg>

        <div
          className={`sc-badge ${flipLeft ? 'sc-badge--left' : ''} ${flipUp ? 'sc-badge--up' : ''}`}
          style={{ borderColor: cursorColor }}
        >
          <span className="sc-dot" style={{ backgroundColor: cursorColor }} />
          <span>{badgeText}</span>
        </div>

        {/* Typing bubble */}
        {phase === 'typing' && typedText && (
          <div className={`sc-bubble ${flipLeft ? 'sc-bubble--left' : ''}`}>
            <span className="sc-bubble-label">Typing</span>
            <code>
              {typedText}
              <span className="sc-caret">|</span>
            </code>
          </div>
        )}

        {/* Keycap badges */}
        {phase === 'hotkey' && activeKeys.length > 0 && (
          <div className={`sc-keys ${flipLeft ? 'sc-bubble--left' : ''}`}>
            {activeKeys.map((k, idx) => (
              <kbd key={`${k}-${idx}`} className="sc-key">
                {k}
              </kbd>
            ))}
          </div>
        )}

        {/* Scroll indicator */}
        {phase === 'scrolling' && scrollInfo && (
          <div className={`sc-scroll ${flipLeft ? 'sc-bubble--left' : ''}`}>
            <span className="sc-scroll-arrow">{DIRECTION_ARROW[scrollInfo.direction] ?? '↕'}</span>
            <span>
              {scrollInfo.direction} × {scrollInfo.amount}
            </span>
          </div>
        )}

        {/* Readout card */}
        {phase === 'reading' && readText && (
          <div className={`sc-bubble sc-bubble--read ${flipLeft ? 'sc-bubble--left' : ''}`}>
            <span className="sc-bubble-label">Read</span>
            <p>{readText}</p>
          </div>
        )}
      </div>
    </div>
  );
}
