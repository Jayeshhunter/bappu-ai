export type ActionType =
  | 'click'
  | 'double_click'
  | 'right_click'
  | 'middle_click'
  | 'move'
  | 'drag'
  | 'type'
  | 'press'
  | 'hotkey'
  | 'scroll'
  | 'read'
  | 'wait'
  | 'none';

export interface Point {
  x: number;
  y: number;
}

export interface BBox {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface ImageSize {
  width: number;
  height: number;
}

/**
 * Matches the JSON output schema produced by screen_agent.py.
 */
export interface ScreenAction {
  found: boolean;
  action: ActionType;
  target: string | null;
  coordinates: Point | null;
  screen_coordinates?: Point | null;
  bbox?: BBox | null;
  screen_bbox?: BBox | null;
  end_coordinates?: Point | null;
  screen_end_coordinates?: Point | null;
  text?: string | null;
  keys?: string[];
  direction?: 'up' | 'down' | 'left' | 'right' | null;
  amount?: number | null;
  wait_seconds?: number | null;
  confidence?: number | null;
  reason?: string;
  coord_space?: string;
  image_size?: ImageSize;
  monitor_offset?: Point;
  model?: string;
}

export interface StageSize {
  width: number;
  height: number;
}
