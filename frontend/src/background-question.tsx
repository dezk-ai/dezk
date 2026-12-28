/* ADR 0316 amendment of 2026-12-28: a question that background work asks its member, on the card of a question in the
 * chat. The work waits, and the answer goes to the same work. The content service checks who answers and keeps the first
 * answer; this page decides nothing. An answer is not an approval. */
import {useSyncExternalStore} from 'react';
import {ClarificationCard, type ClarificationQuestion} from './clarification-card';
import {answerWait} from './time';

/** One open question: its number in the turn that asks, and that turn. */
export type BackgroundQuestion = {number: number; turn: string; questions: ClarificationQuestion[]};
/** A question of a background job, for the chat of the conversation that started the job. */
export type JobQuestion = {question: BackgroundQuestion; until: number; task: string};
export type AnswerQuestion = (action: 'question_answer', values: Record<string, unknown>) => Promise<unknown>;

const NONE: JobQuestion[] = [];
let asked: {conversation: string; items: JobQuestion[]} = {conversation: '', items: NONE};
const listeners = new Set<() => void>();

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

export const questionKey = (question: BackgroundQuestion) => `${question.turn}-${question.number}`;

/** What the work does without an answer: it goes on only when each question states a default. */
function withoutAnswer(questions: ClarificationQuestion[]) {
  if (questions.some(item => !item.default)) return 'If you do not answer, this work ends.';
  return `If you do not answer: ${questions.length === 1 ? questions[0].default
    : questions.map((item, index) => `${index + 1}. ${item.default}`).join(' · ')}`;
}

export function BackgroundQuestionCard({conversation, question, disabled = false, answer}: {conversation: string;
    question: BackgroundQuestion; disabled?: boolean; answer: AnswerQuestion}) {
  return <div className="background-question">
    <ClarificationCard key={questionKey(question)} questions={question.questions} disabled={disabled} note={withoutAnswer(question.questions)}
      onSend={async text => {
        const result = await answer('question_answer', {conversation, turn: question.turn, question: question.number, text}) as {answered?: boolean};
        return result?.answered === true || 'This work no longer waits for your answer.';
      }}/>
  </div>;
}

/** The question of a job at the end of its conversation. */
export function JobQuestionRow({conversation, item, disabled, answer}: {conversation: string; item: JobQuestion;
    disabled: boolean; answer: AnswerQuestion}) {
  return <section className="job-question" aria-label="Question of a background job">
    <p className="muted job-question-head">Background job · {item.task} · {answerWait(item.until)}</p>
    <BackgroundQuestionCard conversation={conversation} question={item.question} disabled={disabled} answer={answer}/>
  </section>;
}
