import {type FormEvent, type ReactNode, useId, useRef, useState} from 'react';

export type ClarificationQuestion = {
  question: string;
  choices: string[];
  multi_select: boolean;
  placeholder?: string;
  /** Background work only: what it does when nobody answers in time. */
  default?: string;
};

type AnswerDraft = {
  selected: number[];
  otherSelected: boolean;
  otherText: string;
};

export type ClarificationDraft = AnswerDraft[];

const REPLY_ONE = 'Reply with one choice, or type another answer.';
const REPLY_MANY = 'Reply with one or more choices, or type another answer.';

function isClarificationQuestion(item: unknown): item is ClarificationQuestion {
  return !!item && typeof item === 'object'
    && typeof (item as ClarificationQuestion).question === 'string'
    && Array.isArray((item as ClarificationQuestion).choices);
}

export function hasClarificationCard(value: unknown): value is ClarificationQuestion[] {
  return Array.isArray(value) && value.length > 0 && value.every(isClarificationQuestion) && (
    value.length >= 2
    || value.some(item => item.choices.length > 0
      || (typeof item.placeholder === 'string' && item.placeholder.trim().length > 0))
  );
}

/* Matches workspaces/hermes_clarification.py so an identical trailing Markdown block
 * can be hidden when the interactive card takes its place, keeping any intro prose. */
function renderClarificationMarkdown(questions: ClarificationQuestion[]): string {
  return questions.map((item, index) => {
    const heading = questions.length === 1 ? item.question : `${index + 1}. ${item.question}`;
    const parts = [heading];
    if (item.choices.length > 0) {
      for (let offset = 0; offset < item.choices.length; offset++) {
        parts.push(`- ${item.choices[offset]}${offset === 0 && item.choices.length > 1 ? ' *(recommended)*' : ''}`);
      }
      parts.push(item.multi_select ? REPLY_MANY : REPLY_ONE);
    }
    return parts.join('\n\n');
  }).join('\n\n');
}

export function clarificationProse(rawAnswer: string, questions: ClarificationQuestion[]): string {
  const rendered = renderClarificationMarkdown(questions);
  const trimmed = rawAnswer.trimEnd();
  if (trimmed.endsWith(rendered)) {
    return trimmed.slice(0, trimmed.length - rendered.length).trimEnd();
  }
  return rawAnswer;
}

function questionAnswers(question: ClarificationQuestion, draft: AnswerDraft): string[] {
  if (question.choices.length === 0) {
    const text = draft.otherText.trim();
    return text ? [text] : [];
  }
  const chosen = [...draft.selected]
    .sort((a, b) => a - b)
    .map(index => question.choices[index])
    .filter((choice): choice is string => typeof choice === 'string' && choice.length > 0);
  if (draft.otherSelected && draft.otherText.trim()) {
    chosen.push(draft.otherText.trim());
  }
  return chosen;
}

export function ClarificationCard({
  questions,
  disabled = false,
  note = '',
  sentLabel = 'Sent',
  initialDraft,
  onDraftChange,
  externalError = '',
  extraActions,
  onSend,
}: {
  questions: ClarificationQuestion[];
  disabled?: boolean;
  note?: string;
  sentLabel?: string;
  initialDraft?: ClarificationDraft;
  onDraftChange?: (draft: ClarificationDraft) => void;
  externalError?: string;
  extraActions?: (state: {locked: boolean}) => ReactNode;
  /** A text is the reason why the answer was refused. */
  onSend: (text: string) => Promise<boolean | string> | boolean | string | void;
}) {
  const groupId = useId();
  const [drafts, setDrafts] = useState<ClarificationDraft>(() =>
    questions.map((_, i) => initialDraft?.[i] ?? {selected: [], otherSelected: false, otherText: ''}),
  );
  const draftsRef = useRef<ClarificationDraft>(drafts);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState('');
  const otherInputs = useRef<(HTMLInputElement | null)[]>([]);
  const locked = disabled || busy || sent;
  const shownError = error || externalError;

  const updateDraft = (index: number, updater: (current: AnswerDraft) => AnswerDraft) => {
    const next = draftsRef.current.map((draft, i) => (i === index ? updater(draft) : draft));
    draftsRef.current = next;
    setDrafts(next);
    onDraftChange?.(next);
    if (error) setError('');
  };

  const toggleChoice = (questionIndex: number, choiceIndex: number, multiSelect: boolean) => {
    updateDraft(questionIndex, draft => {
      if (!multiSelect) {
        return {...draft, selected: [choiceIndex], otherSelected: false};
      }
      const exists = draft.selected.includes(choiceIndex);
      return {
        ...draft,
        selected: exists ? draft.selected.filter(item => item !== choiceIndex) : [...draft.selected, choiceIndex],
      };
    });
  };

  const toggleOther = (questionIndex: number, multiSelect: boolean) => {
    const current = drafts[questionIndex] ?? {selected: [], otherSelected: false, otherText: ''};
    const turningOn = !current.otherSelected;
    updateDraft(questionIndex, draft => {
      if (!multiSelect) {
        return {...draft, selected: [], otherSelected: true};
      }
      return {...draft, otherSelected: !draft.otherSelected};
    });
    if (turningOn) {
      requestAnimationFrame(() => otherInputs.current[questionIndex]?.focus());
    }
  };

  const hasAnyAnswer = questions.some((question, index) => {
    const draft = drafts[index] ?? {selected: [], otherSelected: false, otherText: ''};
    return questionAnswers(question, draft).length > 0;
  });

  const formatReply = (): string => {
    if (questions.length === 1) {
      return questionAnswers(questions[0], drafts[0] ?? {selected: [], otherSelected: false, otherText: ''}).join(', ');
    }
    return questions
      .map((question, index) => {
        const answers = questionAnswers(question, drafts[index] ?? {selected: [], otherSelected: false, otherText: ''});
        return answers.length > 0 ? `${index + 1}. ${answers.join(', ')}` : '';
      })
      .filter(Boolean)
      .join('\n');
  };

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!hasAnyAnswer || locked) return;
    const reply = formatReply();
    if (!reply) return;
    setBusy(true);
    setError('');
    let refused: boolean | string = false;
    try {
      const result = await onSend(reply);
      refused = typeof result === 'string' ? result : result === false;
    } catch {
      refused = true;
    } finally {
      setBusy(false);
    }
    if (!refused) setSent(true);
    else setError(typeof refused === 'string' ? refused : 'Could not send your answer. Try again.');
  }

  return (
    <section className="clarify-card" aria-label="Clarification questions">
      <form className="clarify-form" onSubmit={submit}>
        {questions.map((item, qi) => {
          const draft = drafts[qi] ?? {selected: [], otherSelected: false, otherText: ''};
          const fieldName = `${groupId}-${qi}`;
          return (
            <fieldset key={qi} className="clarify-question">
              <legend className="clarify-legend">
                {questions.length > 1 ? `${qi + 1}. ${item.question}` : item.question}
              </legend>
              {item.choices.length > 0 ? (
                <>
                  {item.multi_select && <p className="muted small clarify-hint">Choose one or more</p>}
                  <div className="clarify-options">
                    {item.choices.map((choice, ci) => {
                      const checked = draft.selected.includes(ci);
                      return (
                        <label key={ci} className={'clarify-option' + (checked ? ' selected' : '')}>
                          <input
                            type={item.multi_select ? 'checkbox' : 'radio'}
                            name={fieldName}
                            checked={checked}
                            disabled={locked}
                            onChange={() => toggleChoice(qi, ci, item.multi_select)}
                          />
                          <span className="clarify-option-label">{choice}</span>
                          {ci === 0 && item.choices.length > 1 && (
                            <span className="clarify-recommended">Recommended</span>
                          )}
                        </label>
                      );
                    })}
                    <div className={'clarify-option-other' + (draft.otherSelected ? ' selected' : '')}>
                      <label className={'clarify-option clarify-other-toggle' + (draft.otherSelected ? ' selected' : '')}>
                        <input
                          type={item.multi_select ? 'checkbox' : 'radio'}
                          name={fieldName}
                          checked={draft.otherSelected}
                          disabled={locked}
                          onChange={() => toggleOther(qi, item.multi_select)}
                        />
                        <span className="clarify-option-label">Other</span>
                      </label>
                      {draft.otherSelected && (
                        <input
                          ref={element => { otherInputs.current[qi] = element; }}
                          type="text"
                          className="clarify-other-input"
                          placeholder="Type another answer…"
                          aria-label={`Other answer for ${item.question}`}
                          value={draft.otherText}
                          disabled={locked}
                          onChange={event => updateDraft(qi, current => ({...current, otherText: event.target.value}))}
                        />
                      )}
                    </div>
                  </div>
                </>
              ) : (
                <input
                  type="text"
                  className="clarify-text-input"
                  placeholder={item.placeholder || 'Type your answer…'}
                  aria-label={item.question}
                  value={draft.otherText}
                  disabled={locked}
                  onChange={event => updateDraft(qi, current => ({...current, otherText: event.target.value}))}
                />
              )}
            </fieldset>
          );
        })}
        {note && <p className="muted small clarify-note">{note}</p>}
        <div className="clarify-actions">
          <button type="submit" disabled={!hasAnyAnswer || locked}>
            {busy ? 'Sending…' : sent ? sentLabel : questions.length === 1 ? 'Send answer' : 'Send answers'}
          </button>
          {extraActions?.({locked})}
          {shownError && <span className="clarify-error" role="alert">{shownError}</span>}
        </div>
      </form>
    </section>
  );
}
