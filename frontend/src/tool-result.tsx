import {memo, useMemo, useState, type ReactNode, type SyntheticEvent} from 'react';
import {type StepRecord} from './turn-steps';
import {
  computeDiffPreview,
  ToolDiffChips,
  ToolDiffPopover,
  type DiffPreviewState,
} from './tool-result/diff-preview';
import {
  pairToolSteps,
  type PairedToolStep,
  type ToolChipIcon,
  type ToolDiff,
  type ToolDiffLine,
  type ToolResultStatus,
} from './tool-result/formatters';
import {Chevron} from './tool-result/icons';
import {ToolChipRow} from './tool-result/row';

export type {
  PairedToolStep,
  ToolChipIcon,
  ToolDiff,
  ToolDiffLine,
  ToolResultStatus,
};

export {pairToolSteps};

export const ToolResultList = memo(function ToolResultList({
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
  const paired = useMemo(() => pairToolSteps(steps, active, outcome), [steps, active, outcome]);
  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(active);
  const bodyMounted = mounted || active;
  const [preview, setPreview] = useState<DiffPreviewState | null>(null);
  const diffs = useMemo(
    () => (bodyMounted
      ? paired
        .filter((item): item is PairedToolStep & {diff: ToolDiff} => item.diff !== null)
        .map(item => ({id: `${item.key}:${item.diff.file}`, diff: item.diff}))
      : []),
    [bodyMounted, paired],
  );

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

  const openPreview = (id: string, diff: ToolDiff) => (event: SyntheticEvent) => {
    const next = computeDiffPreview(id, diff, event);
    if (next) setPreview(next);
  };

  const closePreview = (id: string) => () =>
    setPreview(current => (current?.id === id ? null : current));

  return (
    <div className="toolchips">
      <button
        type="button"
        className="toolchips-header"
        aria-expanded={open}
        onClick={() => { setMounted(true); setOpen(v => !v); }}
      >
        <Chevron open={open} />
        <span className="toolchips-header-text num">{headerLabel}</span>
      </button>

      <div className={`toolchips-body-wrap${open ? ' is-open' : ''}`} aria-hidden={!open} inert={!open}>
        {bodyMounted && (
          <div className="toolchips-body-clip">
            <div className="toolchips-rows" role="list" aria-label="Tool calls">
              {paired.map(item => (
                <div key={item.key} role="listitem">
                  <ToolChipRow item={item} />
                </div>
              ))}
            </div>

            <ToolDiffChips
              diffs={diffs}
              activePreviewId={preview?.id ?? null}
              onOpenPreview={openPreview}
              onClosePreview={closePreview}
            />

            {foot ? <div className="toolchips-foot">{foot}</div> : null}
          </div>
        )}
      </div>

      {bodyMounted && <ToolDiffPopover preview={preview} />}
    </div>
  );
});
