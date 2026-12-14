import {useCallback, useEffect, useId, useRef, useState, type ReactNode, type SyntheticEvent} from 'react';
import {createPortal} from 'react-dom';
import {actionArgument, actionName, LIVE_NAMES, notesStep, type StepRecord} from './turn-steps';

export type ToolResultStatus = 'running' | 'success' | 'error' | 'cancelled';
export type ToolChipIcon = 'think' | 'write' | 'run' | 'read' | 'web';

export type ToolDiffLine = {text: string; tone: 'add' | 'del' | 'ctx'};
export type ToolDiff = {file: string; add: number; del: number; lines: ToolDiffLine[]};

function toolIconKind(name: string): ToolChipIcon {
  if (
    name === 'terminal' ||
    name === 'terminal.run' ||
    name === 'execute_code' ||
    name === 'bash' ||
    name === 'shell' ||
    name.startsWith('terminal.')
  ) {
    return 'run';
  }
  if (name === 'write_file' || name === 'patch' || name === 'edit_file') {
    return 'write';
  }
  if (
    name === 'read_file' ||
    name === 'search_files' ||
    name === 'file.show' ||
    name === 'skill_view' ||
    name.startsWith('documents.')
  ) {
    return 'read';
  }
  if (
    name.startsWith('browser.') ||
    name.startsWith('browser_') ||
    name.startsWith('web_') ||
    name.startsWith('http') ||
    name.startsWith('fetch')
  ) {
    return 'web';
  }
  return 'think';
}

function inferResultStatus(text: string): 'success' | 'error' {
  if (!text) return 'success';
  try {
    const parsed = JSON.parse(text);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      if (parsed.error || parsed.success === false || parsed.ok === false) return 'error';
    }
  } catch {
    // Plain text output.
  }
  return 'success';
}

function formatPayload(text: string, truncated?: boolean): string {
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

function originSuffix(step: StepRecord): string {
  if (step.origin === 'host-observed' && step.type === 'tool_call' && step.preload === true) {
    return ' (auto)';
  }
  return step.origin === 'host-observed' ? '' : ' (unconfirmed)';
}

function extractDiff(name: string, callText: string): ToolDiff | null {
  if (name !== 'write_file' && name !== 'patch' && name !== 'edit_file') return null;
  try {
    const parsed = JSON.parse(callText);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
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
  } catch {
    return null;
  }
}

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

    if (isResult) {
      consumed.add(i);
      paired.push({
        key: `${step.call_id || i}-${step.name}-result`,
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
      });
      continue;
    }

    consumed.add(i);
    let resultIndex = -1;
    if (step.call_id) {
      for (let j = i + 1; j < steps.length; j++) {
        if (consumed.has(j)) continue;
        const candidate = steps[j];
        if (candidate.type && candidate.type !== 'tool_call' && candidate.call_id === step.call_id) {
          resultIndex = j;
          break;
        }
      }
    } else if (i + 1 < steps.length && !consumed.has(i + 1)) {
      const next = steps[i + 1];
      if (next.type && next.type !== 'tool_call' && next.name === step.name && !next.call_id) {
        resultIndex = i + 1;
      }
    }

    const result = resultIndex >= 0 ? steps[resultIndex] : undefined;
    if (resultIndex >= 0) consumed.add(resultIndex);

    let status: ToolResultStatus;
    if (result) {
      status = inferResultStatus(result.text);
    } else if (active) {
      status = 'running';
    } else if (outcome === 'canceled') {
      status = 'cancelled';
    } else {
      status = 'success';
    }

    const notes = notesStep(steps, i);
    const label = notes || (status === 'running' ? LIVE_NAMES[step.name] || actionName(step.name) : actionName(step.name));
    const arg = notes ? '' : actionArgument(step.text);
    const suffix = originSuffix(step);
    const chip = arg ? `${arg}${suffix}` : `${step.name}${suffix}`;
    const icon = toolIconKind(step.name);
    const mono = icon === 'run' || icon === 'write' || icon === 'read' || icon === 'web' || !arg;

    paired.push({
      key: `${step.call_id || i}-${step.name}`,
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
    });
  }

  return paired;
}

function StepIcon({icon}: {icon: ToolChipIcon}) {
  if (icon === 'think') {
    return (
      <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <path d="M12 2l2.4 7.2L22 12l-7.6 2.8L12 22l-2.4-7.2L2 12l7.6-2.8z" />
      </svg>
    );
  }
  if (icon === 'write') {
    return (
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z" />
      </svg>
    );
  }
  if (icon === 'run') {
    return (
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M4 17l6-5-6-5M12 19h8" />
      </svg>
    );
  }
  if (icon === 'web') {
    return (
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M3 12h18M12 3a13.5 13.5 0 0 1 3.5 9A13.5 13.5 0 0 1 12 21a13.5 13.5 0 0 1-3.5-9A13.5 13.5 0 0 1 12 3z" />
      </svg>
    );
  }
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <path d="M14 2v6h6" />
    </svg>
  );
}

function Chevron({open}: {open: boolean}) {
  return (
    <svg
      width="12"
      height="12"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={`toolchips-chev${open ? ' is-open' : ''}`}
    >
      <path d="M6 9l6 6 6-6" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect width="14" height="14" x="8" y="8" rx="2" ry="2" />
      <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 6 9 17l-5-5" />
    </svg>
  );
}

function DetailLines({text, mono}: {text: string; mono: boolean}) {
  const lines = text.split('\n');
  return (
    <div className={`toolchips-detail-lines${mono ? ' is-mono' : ''}`}>
      {lines.map((line, idx) => {
        const tone = line.startsWith('+') && !line.startsWith('+++')
          ? ' is-add'
          : line.startsWith('-') && !line.startsWith('---')
            ? ' is-del'
            : '';
        return (
          <span key={idx} className={`toolchips-detail-line${tone}`}>
            {line || ' '}
          </span>
        );
      })}
    </div>
  );
}

function ToolChipRow({item}: {item: PairedToolStep}) {
  const baseId = useId();
  const [rowOpen, setRowOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const copyTimer = useRef<number | null>(null);

  useEffect(() => () => {
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
  }, []);

  const formattedCall = formatPayload(item.callText, item.callTruncated);
  const formattedResult = formatPayload(item.resultText, item.resultTruncated);
  const copyText = formattedResult || formattedCall;

  const handleCopy = useCallback(() => {
    if (!copyText || !navigator.clipboard?.writeText) return;
    navigator.clipboard.writeText(copyText).then(() => {
      setCopied(true);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(false), 1600);
    }).catch(() => {});
  }, [copyText]);

  return (
    <div className="toolchips-item" data-state={item.status} aria-busy={item.status === 'running' || undefined}>
      <button
        type="button"
        className={`toolchips-row${rowOpen ? ' is-open' : ''}`}
        aria-expanded={rowOpen}
        aria-controls={`${baseId}-detail`}
        onClick={() => setRowOpen(v => !v)}
      >
        <span className={`toolchips-icon-slot is-${item.status}`}>
          <span className="toolchips-icon-glyph">
            {item.status === 'running' ? (
              <svg className="toolchips-spin" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M21 12a9 9 0 1 1-6.219-8.56" />
              </svg>
            ) : (
              <StepIcon icon={item.icon} />
            )}
          </span>
          <span className="toolchips-icon-chev">
            <Chevron open={rowOpen} />
          </span>
        </span>
        <span className="toolchips-label">{item.label}</span>
        <span className={`toolchips-chip${item.mono ? ' is-mono' : ''}${item.status === 'error' ? ' is-error' : ''}`}>
          {item.chip}
        </span>
      </button>

      <div
        id={`${baseId}-detail`}
        className={`toolchips-detail-wrap${rowOpen ? ' is-open' : ''}`}
        aria-hidden={!rowOpen}
        inert={!rowOpen}
      >
        <div className="toolchips-detail-clip">
          <div className="toolchips-detail-tree">
            {copyText ? (
              <button
                type="button"
                className="toolchips-copy-btn"
                aria-label={copied ? 'Copied' : 'Copy output'}
                title={copied ? 'Copied' : 'Copy output'}
                onClick={handleCopy}
              >
                {copied ? <CheckIcon /> : <CopyIcon />}
              </button>
            ) : null}
            {formattedCall && formattedCall !== '{}' ? (
              <div className="toolchips-detail-block">
                {formattedResult ? <span className="toolchips-detail-heading">Input · {item.name}</span> : null}
                <DetailLines text={formattedCall} mono />
              </div>
            ) : null}
            {formattedResult ? (
              <div className="toolchips-detail-block">
                {formattedCall && formattedCall !== '{}' ? <span className="toolchips-detail-heading">Output</span> : null}
                <DetailLines text={formattedResult} mono />
              </div>
            ) : item.status === 'running' ? (
              <span className="toolchips-detail-line">Running…</span>
            ) : !formattedCall || formattedCall === '{}' ? (
              <span className="toolchips-detail-line">No output recorded.</span>
            ) : null}
          </div>
        </div>
      </div>

      {item.omittedAfter > 0 ? (
        <p className="toolchips-omitted muted small">{item.omittedAfter} more steps not shown</p>
      ) : null}
    </div>
  );
}

export function ToolResultList({
  steps,
  active = false,
  outcome,
  omitted = 0,
  foot,
}: {
  steps: StepRecord[];
  active?: boolean;
  outcome?: string;
  omitted?: number;
  foot?: ReactNode;
}) {
  const paired = pairToolSteps(steps, active, outcome);
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<{
    id: string;
    diff: ToolDiff;
    x: number;
    top?: number;
    bottom?: number;
  } | null>(null);

  if (!paired.length && !omitted) return null;

  const runningCount = paired.filter(item => item.status === 'running').length;
  const errorCount = paired.filter(item => item.status === 'error').length;
  const totalCount = paired.length + omitted;
  const countLabel = `${totalCount} ${totalCount === 1 ? 'tool call' : 'tool calls'}${omitted ? ` · ${omitted} not shown` : ''}`;
  const headerLabel = runningCount > 0
    ? `Working · ${countLabel}`
    : errorCount > 0
      ? `${countLabel} · ${errorCount} failed`
      : countLabel;

  const diffs = paired
    .filter((item): item is PairedToolStep & {diff: ToolDiff} => item.diff !== null)
    .map(item => ({id: `${item.key}:${item.diff.file}`, diff: item.diff}));

  const openPreview = (id: string, diff: ToolDiff) => (event: SyntheticEvent) => {
    const host = (event.currentTarget as Element).closest('[data-diffchip]');
    if (!host) return;
    const rect = host.getBoundingClientRect();
    const previewHeight = 38 + diff.lines.length * 20;
    const fitsBelow = rect.bottom + 6 + previewHeight <= window.innerHeight - 12;
    setPreview({
      id,
      diff,
      x: Math.max(12, Math.min(rect.left, window.innerWidth - 300)),
      ...(fitsBelow
        ? {top: rect.bottom + 6}
        : {bottom: window.innerHeight - rect.top + 6}),
    });
  };

  const closePreview = (id: string) => () =>
    setPreview(current => (current?.id === id ? null : current));

  return (
    <div className="toolchips">
      <button
        type="button"
        className="toolchips-header"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
      >
        <Chevron open={open} />
        <span className="toolchips-header-text num">{headerLabel}</span>
      </button>

      <div className={`toolchips-body-wrap${open ? ' is-open' : ''}`} aria-hidden={!open} inert={!open}>
        <div className="toolchips-body-clip">
          <div className="toolchips-rows" role="list" aria-label="Tool calls">
            {paired.map(item => (
              <div key={item.key} role="listitem">
                <ToolChipRow item={item} />
              </div>
            ))}
          </div>

          {diffs.length > 0 ? (
            <div className="toolchips-diffs">
              {diffs.map(({id, diff: d}) => (
                <span
                  key={id}
                  data-diffchip=""
                  className="toolchips-diff-holder"
                  onMouseEnter={openPreview(id, d)}
                  onMouseLeave={closePreview(id)}
                >
                  <button
                    type="button"
                    className="toolchips-diff-chip"
                    aria-expanded={preview?.id === id}
                    aria-label={`Show diff for ${d.file}`}
                    onFocus={openPreview(id, d)}
                    onBlur={closePreview(id)}
                  >
                    <span className="toolchips-diff-file">{d.file}</span>
                    {d.add > 0 ? <span className="toolchips-diff-add num">+{d.add}</span> : null}
                    {d.del > 0 ? <span className="toolchips-diff-del num">−{d.del}</span> : null}
                  </button>
                </span>
              ))}
            </div>
          ) : null}

          {foot ? <div className="toolchips-foot">{foot}</div> : null}
        </div>
      </div>

      {preview && typeof document !== 'undefined' && createPortal(
        <div
          className="toolchips-diff-popover"
          style={{
            left: preview.x,
            top: preview.top,
            bottom: preview.bottom,
            transformOrigin: preview.top === undefined ? 'bottom left' : 'top left',
          }}
        >
          <div className="toolchips-diff-popover-head">
            <span className="toolchips-diff-file">{preview.diff.file}</span>
            <span className="toolchips-diff-counts num">
              {preview.diff.add > 0 ? <span className="toolchips-diff-add">+{preview.diff.add}</span> : null}
              {preview.diff.del > 0 ? <span className="toolchips-diff-del"> −{preview.diff.del}</span> : null}
            </span>
          </div>
          <div className="toolchips-diff-popover-lines">
            {preview.diff.lines.map((line, index) => (
              <div key={index} className={`toolchips-diff-line is-${line.tone}`}>
                <span className="toolchips-diff-sign">{line.tone === 'add' ? '+' : line.tone === 'del' ? '−' : ' '}</span>
                <span className="toolchips-diff-text">{line.text}</span>
              </div>
            ))}
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}
