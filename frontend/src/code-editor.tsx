import {useMemo, useRef, useState, type KeyboardEvent, type ReactNode} from 'react';
import {CopyButton} from './copy-button';

export interface JsonCodeEditorProps {
  id: string;
  name: string;
  defaultValue?: string;
  placeholder?: string;
  rows?: number;
  maxLength?: number;
  filename?: string;
}

// JSON tokenizer: property keys (string followed by colon), string values, numbers, booleans/null, punctuation.
const JSON_TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[{}[\],:]/g;

function highlightJson(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let last = 0;
  let k = 0;
  for (const m of text.matchAll(JSON_TOKEN)) {
    const idx = m.index ?? 0;
    const full = m[0];
    if (idx > last) nodes.push(<span key={k++}>{text.slice(last, idx)}</span>);
    if (m[1] !== undefined) {
      if (m[2] !== undefined) {
        nodes.push(<span key={k++} className="cb-tok-key">{m[1]}</span>);
        nodes.push(<span key={k++} className="cb-tok-punc">{m[2]}</span>);
      } else {
        nodes.push(<span key={k++} className="cb-tok-str">{m[1]}</span>);
      }
    } else if (m[3] !== undefined) {
      nodes.push(<span key={k++} className="cb-tok-kw">{m[3]}</span>);
    } else if (/^-?\d/.test(full)) {
      nodes.push(<span key={k++} className="cb-tok-num">{full}</span>);
    } else {
      nodes.push(<span key={k++} className="cb-tok-punc">{full}</span>);
    }
    last = idx + full.length;
  }
  if (last < text.length) nodes.push(<span key={k++}>{text.slice(last)}</span>);
  // Trailing newline keeps the <pre> height in sync with a trailing blank line in <textarea>.
  if (text.endsWith('\n')) nodes.push(<span key={k++}>{'\n'}</span>);
  return nodes;
}

export function JsonCodeEditor({
  id,
  name,
  defaultValue = '',
  placeholder = '',
  rows = 8,
  maxLength = 65536,
  filename = 'tools.json',
}: JsonCodeEditorProps) {
  const [value, setValue] = useState(defaultValue);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const gutterRef = useRef<HTMLDivElement>(null);

  const validation = useMemo((): {state: 'empty' | 'valid' | 'invalid'; message?: string} => {
    if (!value.trim()) return {state: 'empty'};
    try {
      JSON.parse(value);
      return {state: 'valid'};
    } catch (err) {
      return {state: 'invalid', message: err instanceof Error ? err.message : 'Invalid JSON'};
    }
  }, [value]);

  const shownText = value || placeholder;
  const lineCount = Math.max(rows, shownText.split('\n').length);

  const syncScroll = () => {
    const ta = textareaRef.current;
    if (!ta) return;
    if (preRef.current) {
      preRef.current.scrollTop = ta.scrollTop;
      preRef.current.scrollLeft = ta.scrollLeft;
    }
    if (gutterRef.current) {
      gutterRef.current.scrollTop = ta.scrollTop;
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Tab' || event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) return;
    event.preventDefault();
    const ta = event.currentTarget;
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const next = value.slice(0, start) + '  ' + value.slice(end);
    setValue(next);
    requestAnimationFrame(() => {
      ta.selectionStart = ta.selectionEnd = start + 2;
    });
  };

  const formatJson = () => {
    if (!value.trim()) return;
    try {
      const formatted = JSON.stringify(JSON.parse(value), null, 2);
      setValue(formatted);
    } catch { /* ignore invalid json */ }
  };

  return (
    <div className={'cb-editor' + (validation.state === 'invalid' ? ' is-invalid' : '')}>
      <div className="cb-head">
        <span className="cb-file">
          <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M17.25 6.75 22.5 12l-5.25 5.25m-10.5 0L1.5 12l5.25-5.25m7.5-3-4.5 16.5"/>
          </svg>
          <span className="cb-filename">{filename}</span>
        </span>
        <div className="cb-actions">
          {validation.state === 'valid' && <span className="cb-badge is-valid">Valid JSON</span>}
          {validation.state === 'invalid' && <span className="cb-badge is-invalid" title={validation.message}>Invalid JSON</span>}
          {validation.state === 'valid' && (
            <button type="button" className="cb-action" onClick={formatJson} title="Pretty-print JSON">
              Format
            </button>
          )}
          <CopyButton text={value || placeholder} className="cb-action" icon ariaLabel="Copy code"/>
        </div>
      </div>

      <div className="cb-body">
        <div ref={gutterRef} className="cb-gutter" aria-hidden="true">
          {Array.from({length: lineCount}, (_, i) => (
            <span key={i} className="cb-ln">{i + 1}</span>
          ))}
        </div>
        <div className="cb-stage">
          <pre
            ref={preRef}
            className={'cb-highlight' + (!value ? ' is-placeholder' : '')}
            aria-hidden="true"
          ><code>{highlightJson(shownText)}</code></pre>
          <textarea
            ref={textareaRef}
            id={id}
            name={name}
            rows={rows}
            maxLength={maxLength}
            value={value}
            spellCheck={false}
            autoCapitalize="none"
            autoCorrect="off"
            className="cb-input"
            onChange={event => setValue(event.target.value)}
            onScroll={syncScroll}
            onKeyDown={handleKeyDown}
          />
        </div>
      </div>
    </div>
  );
}
