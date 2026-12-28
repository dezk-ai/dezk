// ADR 0042, amendment of 2026-12-28: the host looks for a new message before a run, with no model call.
export type RoutineCheck = {kind: string; max_seconds: number; checked?: string; skipped?: number; failing?: boolean};
// ADR 0133, 2026-10-11: the room a private routine posts each finished answer to.
export type RoutineRoom = {name: string; state: 'approval' | 'active' | 'paused' | 'ended'; reason?: string | null;
  members: string[]; digest?: string; posted_count: number};
export type RoomDecision = (id: string, digest: string) => Promise<{approved?: boolean}>;
export type Routine = {id: string; prompt: string; due: string; every_seconds?: number; timezone?: string;
  // The owner's or the proposal's short name; untrusted text, shown only as text.
  name?: string;
  room?: RoutineRoom;
  // Why the runs stopped: the computer did not start, or a reason of an extension.
  stopped?: {reason: string; at: string};
  // ADR 0313: closed problem categories reported by the routine's latest scheduled run.
  problem?: {count: number; categories: string[]; at: string};
  // ADR 0313 amendment: the latest run completed and had nothing to report.
  nothing_to_report?: boolean;
  check?: RoutineCheck;
  // ADR 0042, 2026-10-12: when the owner paused this repeating routine.
  paused?: string;
  // The owner's edit count, and when a repeating routine ends.
  revision?: number; until?: string | null;
  calendar?: {weekdays: number[]; start_local: string; end_local: string; timezone: string}};
