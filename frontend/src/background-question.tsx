/* ADR 0316 amendment of 2026-12-28: a question that background work asks its member, on the card of a question in the
 * chat. The work waits, and the answer goes to the same work. The content service checks who answers and keeps the first
 * answer; this page decides nothing. An answer is not an approval. */
import {useEffect, useState, useSyncExternalStore} from 'react';
import {ClarificationCard, type ClarificationDraft, type ClarificationQuestion} from './clarification-card';
import {ConfirmButton} from './confirm';
import {answerWait} from './time';

/** One open question: its number in the turn that asks, and that turn. */
export type BackgroundQuestion = {number: number; turn: string; questions: ClarificationQuestion[]};
/** A question of a background job, for the chat of the conversation that started the job. */
export type JobQuestion = {job: string; question: BackgroundQuestion; until: number; task: string};
export type AnswerQuestion = (values: {conversation: string; turn: string; question: number; text: string}) => Promise<unknown>;
export type StopJob = (conversation: string, job: string) => Promise<unknown>;
export type StopQuestionWork = {
  label: string;
  ariaLabel: string;
  groupLabel: string;
  question: string;
  confirm: string;
  cancel?: string;
  onStop: () => Promise<unknown>;
};

const NONE: JobQuestion[] = [];
const NO_KEYS: string[] = [];
let asked: {conversation: string; items: JobQuestion[]} = {conversation: '', items: NONE};
let chatKeys: {conversation: string; keys: string[]} = {conversation: '', keys: NO_KEYS};
const listeners = new Set<() => void>();
const chatListeners = new Set<() => void>();
const questionDrafts = new Map<string, ClarificationDraft>();

function clearQuestionDrafts() {
  questionDrafts.clear();
  asked = {conversation: '', items: NONE};
  chatKeys = {conversation: '', keys: NO_KEYS};
  for (const listener of listeners) listener();
  for (const listener of chatListeners) listener();
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearQuestionDrafts);
  window.addEventListener('pagehide', clearQuestionDrafts);
}

/** Show the open questions of the jobs of ``conversation``, after a read of its jobs. */
export function publishJobQuestions(conversation: string, items: JobQuestion[]) {
  if (asked.conversation === conversation && JSON.stringify(asked.items) === JSON.stringify(items)) return;
  asked = {conversation, items: items.length ? items : NONE};
  for (const listener of listeners) listener();
}

export function useJobQuestions(conversation: string): JobQuestion[] {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => listeners.delete(listener); },
    () => asked.conversation === conversation ? asked.items : NONE);
}

/** Track which job question keys are currently shown in the open conversation chat, so the jobs panel avoids a duplicate form. */
export function publishChatQuestions(conversation: string, keys: string[]) {
  if (chatKeys.conversation === conversation && JSON.stringify(chatKeys.keys) === JSON.stringify(keys)) return;
  chatKeys = {conversation, keys: keys.length ? keys : NO_KEYS};
  for (const listener of chatListeners) listener();
}

export function useQuestionInChat(conversation: string, question?: BackgroundQuestion | null): boolean {
  const key = question ? questionKey(question) : '';
  return useSyncExternalStore(listener => { chatListeners.add(listener); return () => chatListeners.delete(listener); },
    () => !!key && chatKeys.conversation === conversation && chatKeys.keys.includes(key));
}

export function focusChatQuestion(question: BackgroundQuestion) {
  window.dispatchEvent(new CustomEvent('platform:focus-question', {detail: questionKey(question)}));
}

export const questionKey = (question: BackgroundQuestion) => `${question.turn}-${question.number}`;

/** What the work does without an answer: it goes on only when each question states a default. */
function withoutAnswer(questions: ClarificationQuestion[]) {
  if (questions.some(item => !item.default)) return 'If you do not answer, this work ends.';
  return `If you do not answer: ${questions.length === 1 ? questions[0].default
    : questions.map((item, index) => `${index + 1}. ${item.default}`).join(' · ')}`;
}

export function BackgroundQuestionCard({conversation, question, disabled = false, answer, stop}: {conversation: string;
    question: BackgroundQuestion; disabled?: boolean; answer: AnswerQuestion; stop?: StopQuestionWork}) {
  const key = questionKey(question);
  const [resuming, setResuming] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState('');
  useEffect(() => { setResuming(false); setStopping(false); setStopError(''); }, [key]);
  return <div className="background-question">
    <ClarificationCard key={key} questions={question.questions} disabled={disabled || stopping}
      initialDraft={questionDrafts.get(key)}
      onDraftChange={next => { questionDrafts.set(key, next); }}
      note={stopping ? 'Stopping…' : resuming ? 'Answered — resuming…' : withoutAnswer(question.questions)}
      sentLabel="Answered — resuming…"
      externalError={stopError}
      extraActions={stop ? ({locked}) => (
        <ConfirmButton label={stop.label} className="secondary" danger wait disabled={locked}
          ariaLabel={stop.ariaLabel} groupLabel={stop.groupLabel} question={stop.question}
          confirm={stop.confirm} cancel={stop.cancel ?? 'Keep waiting'}
          onConfirm={async () => {
            setStopError('');
            setStopping(true);
            try {
              await stop.onStop();
              questionDrafts.delete(key);
            } catch (err) {
              setStopping(false);
              setStopError('Could not stop this work. Try again.');
              throw err;
            }
          }}/>
      ) : undefined}
      onSend={async text => {
        setStopError('');
        const result = await answer({conversation, turn: question.turn, question: question.number, text}) as {answered?: boolean};
        if (result?.answered === true) { questionDrafts.delete(key); setResuming(true); return true; }
        return 'This work no longer waits for your answer.';
      }}/>
  </div>;
}

/** The question of a job at the end of its conversation. */
export function JobQuestionRow({conversation, item, disabled, answer, stop}: {conversation: string; item: JobQuestion;
    disabled: boolean; answer: AnswerQuestion; stop?: StopJob}) {
  const wait = item.until * 1000 > Date.now() ? answerWait(item.until) : 'Waiting for your answer';
  return <section className="job-question" data-question={questionKey(item.question)} tabIndex={-1} aria-label="Question of a background job">
    <p className="muted job-question-head">Background job · {item.task} · {wait}</p>
    <BackgroundQuestionCard conversation={conversation} question={item.question} disabled={disabled} answer={answer}
      stop={stop ? {
        label: 'Stop job',
        ariaLabel: `Stop background job: ${item.task}`,
        groupLabel: 'Confirm job stop',
        question: `Stop “${item.task}”? Steps it already took are not undone.`,
        confirm: 'Stop job',
        cancel: 'Keep waiting',
        onStop: () => stop(conversation, item.job),
      } : undefined}/>
  </section>;
}
