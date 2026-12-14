import {type SyntheticEvent} from 'react';
import {createPortal} from 'react-dom';
import {type ToolDiff} from './formatters';

export type ToolDiffEntry = {
  id: string;
  diff: ToolDiff;
};

export type DiffPreviewState = {
  id: string;
  diff: ToolDiff;
  x: number;
  top?: number;
  bottom?: number;
};

export function computeDiffPreview(
  id: string,
  diff: ToolDiff,
  event: SyntheticEvent,
): DiffPreviewState | null {
  const host = (event.currentTarget as Element).closest('[data-diffchip]');
  if (!host) return null;
  const rect = host.getBoundingClientRect();
  const previewHeight = 38 + diff.lines.length * 20;
  const fitsBelow = rect.bottom + 6 + previewHeight <= window.innerHeight - 12;
  return {
    id,
    diff,
    x: Math.max(12, Math.min(rect.left, window.innerWidth - 300)),
    ...(fitsBelow
      ? {top: rect.bottom + 6}
      : {bottom: window.innerHeight - rect.top + 6}),
  };
}

export function ToolDiffChips({
  diffs,
  activePreviewId,
  onOpenPreview,
  onClosePreview,
}: {
  diffs: ToolDiffEntry[];
  activePreviewId: string | null;
  onOpenPreview: (id: string, diff: ToolDiff) => (event: SyntheticEvent) => void;
  onClosePreview: (id: string) => () => void;
}) {
  if (diffs.length === 0) return null;
  return (
    <div className="toolchips-diffs">
      {diffs.map(({id, diff: d}) => (
        <span
          key={id}
          data-diffchip=""
          className="toolchips-diff-holder"
          onMouseEnter={onOpenPreview(id, d)}
          onMouseLeave={onClosePreview(id)}
        >
          <button
            type="button"
            className="toolchips-diff-chip"
            aria-expanded={activePreviewId === id}
            aria-label={`Show diff for ${d.file}`}
            onFocus={onOpenPreview(id, d)}
            onBlur={onClosePreview(id)}
          >
            <span className="toolchips-diff-file">{d.file}</span>
            {d.add > 0 ? <span className="toolchips-diff-add num">+{d.add}</span> : null}
            {d.del > 0 ? <span className="toolchips-diff-del num">−{d.del}</span> : null}
          </button>
        </span>
      ))}
    </div>
  );
}

export function ToolDiffPopover({preview}: {preview: DiffPreviewState | null}) {
  if (!preview || typeof document === 'undefined') return null;
  return createPortal(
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
  );
}
