// The JSON files the dashboard reads (docs/design.md C7). All times are UTC ISO-8601 strings ending in Z.
// The processor writes live/*.json every LIVE_SNAPSHOT_SECONDS; Airflow writes stats/*.json nightly.

// ── live/trains.json ──
export interface Train {
  route: string;
  run: string;
  lat: number;
  lon: number;
  heading: number;
  next_station: string;
  next_station_name: string;
  destination: string;
  is_delayed: boolean;
  reading_at: string;
}
export interface TrainsFile {
  generated_at: string;
  as_of: string;
  trains: Train[];
}

// ── live/boards.json: one row per train visit (platform), soonest first ──
export interface BoardRow {
  route: string;
  run: string;
  stop_id: string;
  destination: string;
  cta_eta: string | null; // null = stale (CTA's > 3 min old)
  so_eta: string | null; // null = stale (ours > 1 min old) or no model for this train
  cta_is_scheduled: boolean; // CTA's clock icon: a timetable guess, not tracked; not scored head-to-head
  cta_is_delayed: boolean;
}
export interface BoardsFile {
  generated_at: string;
  as_of: string; // count down from this, not the viewer's clock (C7)
  stations: Record<string, BoardRow[]>;
}

// ── live/health.json ──
export interface RunStatus {
  state: "ok" | "failed";
  service_date: string;
  finished_at: string;
  model_version?: string;
}
export interface HealthFile {
  generated_at: string;
  ingest_last_poll: string | null;
  ingest_state: string | null;
  calls_today: number | null;
  budget: number | null;
  processor_lag_s: number | null;
  model_version: string | null; // the model the processor is predicting with right now
  model_built_at: string | null;
  last_nightly_build: RunStatus | null; // what Airflow last built (may differ from the live model)
  last_gtfs_refresh: RunStatus | null;
}

// ── stats/*.json: one scoreboard cell ("M" in C7) ──
export interface Cell {
  pairs: number;
  enough_pairs: boolean;
  bias_corrected_pairs: number;
  so_wins: number;
  cta_wins: number;
  ties: number;
  // Everything below is null unless enough_pairs (the honesty rule, C4).
  so_win_rate: number | null;
  cta_win_rate: number | null;
  so_mae_s: number | null;
  cta_mae_s: number | null;
  so_mae_raw_s: number | null;
  cta_mae_raw_s: number | null;
  so_p90_s: number | null;
  cta_p90_s: number | null;
  so_median_bias_s: number | null;
  cta_median_bias_s: number | null;
  so_within_1min_rate: number | null;
  cta_within_1min_rate: number | null;
}
export interface Provenance {
  format_version: number;
  generated_at: string;
  source: string;
  as_of: string; // last complete service day (Chicago)
  model_version: string;
  code_version: string;
  built_at: string;
}
export interface Thresholds {
  min_cell_pairs: number;
  tie_seconds: number;
  leader_tie_seconds: number;
  horizon_max_minutes: number;
  pairing_window_seconds: number;
  truth_wait_minutes: number;
  bias_days: number;
  min_bias_pairs: number;
}
export interface Period {
  window: { from: string | null; to: string };
  from: string | null; // first day that had pairs
  to: string | null;
  overall: Cell | null; // null when the period has no pairs at all (first night, or after a long outage)
  by_line: Record<string, Cell>;
  by_horizon: Record<string, Cell>;
  by_line_horizon: Record<string, Record<string, Cell>>;
  by_station: Record<string, Cell>;
  by_model_version: Record<string, Cell>;
  by_hour?: Record<string, Cell>; // Chicago hour "0".."23" (added in P6; files from before it have none)
}
export interface Coverage {
  cta_predictions: number;
  paired: number;
  scored: number;
  unpaired_in_horizon: number;
  beyond_horizon: number;
  schedule_only: number;
  ghosts: number;
  answered_share: number | null;
}
export interface ScoreboardFile extends Provenance {
  thresholds: Thresholds;
  periods: { last_7_days: Period; all_time: Period };
  daily: (Cell & { service_date: string; route: string })[];
  coverage: { all: Coverage; by_line: Record<string, Coverage> };
}

// ── stats/stations.json ──
export interface Line {
  route: string;
  name: string;
  color: string;
  text_color: string;
}
export type Leader = "so" | "cta" | "tie" | null;
export interface Station {
  station_id: string;
  name: string;
  lines: string[];
  lat: number;
  lon: number;
  accessible: boolean;
  platforms: { stop_id: string; label: string }[];
  last_7_days: {
    pairs: number;
    enough_pairs: boolean;
    so_win_rate: number | null;
    cta_win_rate: number | null;
    so_mae_s: number | null;
    cta_mae_s: number | null;
    leader: Leader;
  };
}
export interface StationsFile extends Provenance {
  lines: Line[];
  stations: Station[];
}
