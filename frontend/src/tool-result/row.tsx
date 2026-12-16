import {memo, useCallback, useEffect, useId, useMemo, useRef, useState} from 'react';
import {formatPayload, type PairedToolStep} from './formatters';
import {CheckIcon, Chevron, CopyIcon, SpinnerIcon, StepIcon} from './icons';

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

export const ToolChipRow = memo(function ToolChipRow({item}: {item: PairedToolStep}) {
  const baseId = useId();
  const [rowOpen, setRowOpen] = useState(false);
  const [hasOpened, setHasOpened] = useState(false);
  const [copied, setCopied] = useState(false);
  const copyTimer = useRef<number | null>(null);

  useEffect(() => () => {
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
  }, []);

  const showDetails = rowOpen || hasOpened;
  const {formattedCall, formattedResult, copyText} = useMemo(() => {
    if (!showDetails) return {formattedCall: '', formattedResult: '', copyText: ''};
    const call = formatPayload(item.callText, item.callTruncated);
    const result = formatPayload(item.resultText, item.resultTruncated);
    return {formattedCall: call, formattedResult: result, copyText: result || call};
  }, [showDetails, item.callText, item.callTruncated, item.resultText, item.resultTruncated]);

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
        onClick={() => setRowOpen(v => {
          const next = !v;
          if (next) setHasOpened(true);
          return next;
        })}
      >
        <span className={`toolchips-icon-slot is-${item.status}`}>
          <span className="toolchips-icon-glyph">
            {item.status === 'running' ? <SpinnerIcon /> : <StepIcon icon={item.icon} />}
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
        {showDetails ? (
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
        ) : null}
      </div>

      {item.omittedAfter > 0 ? (
        <p className="toolchips-omitted muted small">{item.omittedAfter} more steps not shown</p>
      ) : null}
    </div>
  );
});
