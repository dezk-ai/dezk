import {actionArgument, actionName, LIVE_NAMES, notesStep, type StepRecord} from '../turn-steps';

export type ToolResultStatus = 'running' | 'success' | 'error' | 'cancelled';
export type ToolChipIcon = 'think' | 'write' | 'run' | 'read' | 'web';

export type ToolDiffLine = {text: string; tone: 'add' | 'del' | 'ctx'};
export type ToolDiff = {file: string; add: number; del: number; lines: ToolDiffLine[]};

export interface PairedToolStep {
  key: string;
  name: string;
  label: string;
  chip: string;
  mono: boolean;
  icon: ToolChipIcon;
  status: ToolResultStatus;
  callText: string;
  callTruncated?: boolean;
  resultText: string;
  resultTruncated?: boolean;
  omittedAfter: number;
  diff: ToolDiff | null;
}

const RUN_TOOL_NAMES = new Set(['terminal', 'terminal.run', 'execute_code', 'bash', 'shell']);
const WRITE_TOOL_NAMES = new Set(['write_file', 'patch', 'edit_file']);
const READ_TOOL_NAMES = new Set(['read_file', 'search_files', 'file.show', 'skill_view']);
const WEB_TOOL_PREFIXES = ['browser.', 'browser_', 'web_', 'http', 'fetch'];

function parseJsonRecord(text: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(text);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    // Plain text output.
  }
  return null;
}

export function toolIconKind(name: string): ToolChipIcon {
  if (RUN_TOOL_NAMES.has(name) || name.startsWith('terminal.')) return 'run';
  if (WRITE_TOOL_NAMES.has(name)) return 'write';
  if (READ_TOOL_NAMES.has(name) || name.startsWith('documents.')) return 'read';
  if (WEB_TOOL_PREFIXES.some(prefix => name.startsWith(prefix))) return 'web';
  return 'think';
}

export function inferResultStatus(text: string): 'success' | 'error' {
  if (!text) return 'success';
  const parsed = parseJsonRecord(text);
  if (parsed && (
    parsed.error
    || parsed.success === false
    || parsed.ok === false
    || parsed.outcome === 'refused'
    || parsed.outcome === 'failed'
    || parsed.outcome === 'denied'
  )) {
    return 'error';
  }
  return 'success';
}

export function formatPayload(text: string, truncated?: boolean): string {
  const trimmed = text.trim();
  if (!trimmed) return '';
  let formatted = trimmed;
  if (!truncated && (trimmed.startsWith('{') || trimmed.startsWith('['))) {
    try {
      formatted = JSON.stringify(JSON.parse(trimmed), null, 2);
    } catch {
      formatted = trimmed;
    }
  }
  return truncated ? `${formatted} \u2026` : formatted;
}

export function originSuffix(step: StepRecord): string {
  if (step.origin === 'host-observed' && step.type === 'tool_call' && step.preload === true) {
    return ' (auto)';
  }
  return step.origin === 'host-observed' ? '' : ' (unconfirmed)';
}

export function extractDiff(name: string, callText: string): ToolDiff | null {
  if (!WRITE_TOOL_NAMES.has(name)) return null;
  const parsed = parseJsonRecord(callText);
  if (!parsed) return null;
  const rawPath = parsed.path || parsed.file || parsed.filename;
  if (typeof rawPath !== 'string' || !rawPath.trim()) return null;
  const file = rawPath.split('/').pop() || rawPath;
  const lines: ToolDiffLine[] = [];
  let add = 0;
  let del = 0;
  if (typeof parsed.old_string === 'string' || typeof parsed.new_string === 'string') {
    const oldLines = typeof parsed.old_string === 'string' && parsed.old_string ? parsed.old_string.split('\n') : [];
    const newLines = typeof parsed.new_string === 'string' && parsed.new_string ? parsed.new_string.split('\n') : [];
    del = oldLines.length;
    add = newLines.length;
    for (const l of oldLines.slice(0, 4)) lines.push({text: l, tone: 'del'});
    for (const l of newLines.slice(0, 6)) lines.push({text: l, tone: 'add'});
  } else if (typeof parsed.content === 'string') {
    const contentLines = parsed.content.split('\n');
    add = contentLines.length;
    for (const l of contentLines.slice(0, 6)) lines.push({text: l, tone: 'add'});
  } else {
    return null;
  }
  return {file, add, del, lines};
}

function findMatchingResultIndex(
  steps: StepRecord[],
  index: number,
  step: StepRecord,
  consumed: Set<number>,
): number {
  if (step.call_id) {
    for (let j = index + 1; j < steps.length; j++) {
      if (consumed.has(j)) continue;
      const candidate = steps[j];
      if (candidate.type && candidate.type !== 'tool_call' && candidate.call_id === step.call_id) {
        return j;
      }
    }
    return -1;
  }
  if (index + 1 < steps.length && !consumed.has(index + 1)) {
    const next = steps[index + 1];
    if (next.type && next.type !== 'tool_call' && next.name === step.name && !next.call_id) {
      return index + 1;
    }
  }
  return -1;
}

function resolvePairedStatus(
  result: StepRecord | undefined,
  active: boolean,
  outcome?: string,
): ToolResultStatus {
  if (result) return inferResultStatus(result.text);
  if (active) return 'running';
  if (outcome === 'canceled') return 'cancelled';
  return 'success';
}

function buildStandaloneResultStep(step: StepRecord, index: number): PairedToolStep {
  return {
    key: `${step.call_id || index}-${step.name}-result`,
    name: step.name,
    label: actionName(step.name),
    chip: `${step.name}${originSuffix(step)}`,
    mono: true,
    icon: toolIconKind(step.name),
    status: inferResultStatus(step.text),
    callText: '',
    resultText: step.text || '',
    resultTruncated: step.truncated,
    omittedAfter: step.omitted_after || 0,
    diff: null,
  };
}

function buildPairedCallStep(
  steps: StepRecord[],
  index: number,
  step: StepRecord,
  result: StepRecord | undefined,
  active: boolean,
  outcome?: string,
): PairedToolStep {
  const status = resolvePairedStatus(result, active, outcome);
  const notes = notesStep(steps, index);
  const label = notes || (status === 'running' ? LIVE_NAMES[step.name] || actionName(step.name) : actionName(step.name));
  const arg = notes ? '' : actionArgument(step.text);
  const suffix = originSuffix(step);
  const chip = arg ? `${arg}${suffix}` : `${step.name}${suffix}`;
  const icon = toolIconKind(step.name);
  const mono = icon === 'run' || icon === 'write' || icon === 'read' || icon === 'web' || !arg;

  return {
    key: `${step.call_id || index}-${step.name}`,
    name: step.name,
    label,
    chip,
    mono,
    icon,
    status,
    callText: step.text || '',
    callTruncated: step.truncated,
    resultText: result?.text || '',
    resultTruncated: result?.truncated,
    omittedAfter: (result?.omitted_after || 0) + (step.omitted_after || 0),
    diff: extractDiff(step.name, step.text || ''),
  };
}

export function pairToolSteps(
  steps: StepRecord[],
  active: boolean,
  outcome?: string,
): PairedToolStep[] {
  const consumed = new Set<number>();
  const paired: PairedToolStep[] = [];

  for (let i = 0; i < steps.length; i++) {
    if (consumed.has(i)) continue;
    const step = steps[i];
    const isResult = !!step.type && step.type !== 'tool_call';
    consumed.add(i);

    if (isResult) {
      paired.push(buildStandaloneResultStep(step, i));
      continue;
    }

    const resultIndex = findMatchingResultIndex(steps, i, step, consumed);
    const result = resultIndex >= 0 ? steps[resultIndex] : undefined;
    if (resultIndex >= 0) consumed.add(resultIndex);
    paired.push(buildPairedCallStep(steps, i, step, result, active, outcome));
  }

  return paired;
}
