/* Room invitation, sourced-answer review, routine approval, and routine list cards. */
import {useEffect, useState, type ReactNode} from 'react';
import {post, type ClientError} from '../client';
import {BROKEN, CheckSelect, checkLines, checkSpec, runInterval} from '../routine-check';
import {Answer} from '../turn';
import {act, useOwnBots} from './api';
import {Pane} from './pane';
import {cadence, failed, REASONS, ROUTINES_PER_ROOM, routineState, type Done, type OnError, type Pending, type Room, type RoomBot, type RoomsSnapshot, type Routine, type Source} from './types';

export function InvitationCard({room, bot, data, csrf, token, onDone, onError}: {room: Room; bot: RoomBot; data: RoomsSnapshot; csrf: string; token: string | null;
    onDone: Done; onError: OnError}) {
  const own = useOwnBots(token), mine = own.list;
  const [chosen, setChosen] = useState('');
  useEffect(() => { if (mine?.length === 1) setChosen(mine[0].id); }, [mine]);
  async function decide(action: 'accept-bot' | 'decline-bot') {
    try {
      const result = await act(data.actions[action], csrf, {room: room.id, invitation: bot.id, ...(action === 'accept-bot' ? {bot: chosen} : {})});
      onDone(result.snapshot, result.notice);
    } catch (exc) { onError(failed(exc)); }
  }
  return <section className="room-invitation" aria-label="Agent invitation">
    <p>{bot.invited_by_me ? 'Which of your agents joins this room?' : <><strong>{bot.invited_by}</strong> asked for one of your agents in this room. Which one joins?</>}</p>
    <div className="desktop-actions">
      {own.failed ? <button type="button" className="quiet" onClick={own.retry}>Your agents could not be loaded. Try again</button>
        : mine === null ? <span className="muted small">Loading your agents…</span>
        : <select value={chosen} onChange={e => setChosen(e.target.value)} aria-label="Which agent"><option value="" disabled>Choose an agent</option>
          {mine.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select>}
      <button type="button" disabled={!chosen} onClick={() => void decide('accept-bot')}>Accept</button>
      <button type="button" className="secondary" onClick={() => void decide('decline-bot')}>Decline</button></div>
    <p className="muted small">Your agent answers only from the room until you give it sources in the panel; a sourced answer waits for your review.</p>
  </section>;
}

export function ReviewCard({room, item, token, onDone, sources}: {room: Room; item: Pending; token: string; onDone: (note: string) => void; sources: Source[]}) {
  const [busy, setBusy] = useState(false);
  const [audience, setAudience] = useState(item.audience || []);
  async function decide(decision: 'approve' | 'decline') {
    setBusy(true);
    try {
      const result = await post<{posted: boolean; audience_changed?: boolean; audience?: string[]}>('/chat/api/room_consent', token, {body: {room: room.id, turn: item.turn, decision}});
      if (result.audience_changed && result.audience) { setAudience(result.audience); onDone('The room\'s members changed. Review the answer for the new audience.'); }
      else onDone(result.posted ? 'Posted to the room.' : 'Declined; the room sees only that the agent did not answer.');
    } catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The decision was not accepted. Try again.'); }
    finally { setBusy(false); }
  }
  const read = (item.read || []).map(family => sources.find(source => source.value === family)?.label || family);
  return <article className="room-review" role="group" aria-label={`Review ${item.bot_name}'s answer`} data-review={item.turn}>
    <header className="room-review-head"><span className="room-review-badge">Needs your review</span>
      <span className="muted small">{read.length ? `${item.bot_name} read your ${read.join(', ')} for this answer.` : `${item.bot_name} may have used your sources for this answer.`} Only you see it until you post it.</span></header>
    <div className="room-review-body"><Answer text={item.answer || ''} unverified={false}/></div>
    {!!item.files?.length && <p className="muted small">Also saves to the room folder: {item.files.join(', ')}</p>}
    <p className="muted small">Posts to: {audience.join(', ')}</p>
    <div className="desktop-actions"><button type="button" disabled={busy} onClick={() => void decide('approve')}>Post to the room</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button></div>
  </article>;
}

export function RoutineApproval({room, item, token, sources, terms, onDone}: {room: Room; item: Routine; token: string; sources: Source[];
    terms: ReactNode; onDone: (note: string) => void}) {
  const [busy, setBusy] = useState(false);
  async function decide(decision: 'approve' | 'decline') {
    setBusy(true);
    try {
      const result = await post<{state: string; reason?: string}>('/chat/api/room_routine', token, {body: {room: room.id, routine: item.id, decision}});
      onDone(result.state === 'active' ? 'Routine approved; each run posts to the room.'
        : result.reason === 'declined' ? 'Routine declined.' : REASONS[result.reason || ''] || 'The routine changed.');
    } catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The decision was not accepted. Try again.'); }
    finally { setBusy(false); }
  }
  const read = (item.approve?.sources || []).map(family => sources.find(source => source.value === family)?.label || family);
  return <article className="room-review room-routine-approval" role="group" aria-label={`Approve the routine for ${item.bot_name}`}>
    <header className="room-review-head"><span className="room-review-badge">{item.state === 'paused' ? 'Approve again' : 'Approve a routine'}</span>
      <span className="muted small">{item.creator} set up a routine for your agent {item.bot_name}. Nothing runs until you approve it.</span></header>
    <dl className="room-routine-terms">
      <dt>Instructions</dt><dd className="room-routine-prompt">{item.prompt}</dd>
      <dt>When</dt><dd>{cadence(item)}</dd>
      {item.check && <><dt>Check</dt><dd>{checkLines(item.check, {room: true})[0]}</dd></>}
      <dt>Sources</dt><dd>{read.length ? `Your ${read.join(', ')}` : 'None: it answers from the room only'}</dd>
      <dt>Posts to</dt><dd>{(item.approve?.members || []).join(', ')}</dd>
      {terms}</dl>
    {item.state === 'paused' && <p className="small">{REASONS[item.reason || '']}</p>}
    {read.length > 0 && <p className="muted small">Each run posts without asking you again while these people are the members. If anyone joins or leaves, the routine pauses for your approval.</p>}
    <div className="desktop-actions"><button type="button" disabled={busy} onClick={() => void decide('approve')}>Approve</button>
      {item.state === 'approval' && <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button>}</div>
  </article>;
}

/** Room-Console: the room's routines, as a pane of the room panel. */
export function Routines({room, items, token, onDone}: {room: Room; items: Routine[]; token: string; onDone: (note: string) => void}) {
  const [confirm, setConfirm] = useState<string | null>(null), [saving, setSaving] = useState(false);
  async function setCheck(item: Routine, value: string) {
    setSaving(true);
    try {
      await post('/chat/api/room_routine', token, {body: {room: room.id, routine: item.id, decision: 'check', check: checkSpec(value)}});
      onDone(value ? 'Check saved. The next run still happens.' : 'Check removed. The routine runs each time.');
    } catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The check was not saved. Try again.'); }
    finally { setSaving(false); }
  }
  async function cancel(item: Routine) {
    try { await post('/chat/api/room_routine', token, {body: {room: room.id, routine: item.id, decision: 'cancel'}}); onDone('Routine canceled.'); }
    catch (exc) { onDone((exc as ClientError).signedOut ? (exc as Error).message : 'The routine was not canceled. Try again.'); }
    finally { setConfirm(null); }
  }
  const live = items.filter(item => item.state !== 'ended');
  return <Pane label="Room routines" title="Routines" icon="routines" meta={`${live.length} of ${ROUTINES_PER_ROOM}`} open={live.length > 0} className="room-routines">
    {items.length ? <ul aria-label="Room routines">{items.map(item => <li key={item.id} className={'room-routine ' + item.state}>
      <p className="room-routine-prompt" title={item.prompt}>{item.prompt}</p>
      <p className="muted small">{item.bot_name} · {cadence(item)} · set up by {item.creator}</p>
      <p className={'small' + (item.state === 'active' ? ' muted' : '')} role="status">{routineState(item)}</p>
      {item.state !== 'ended' && checkLines(item.check, {room: true}).map(line => <p key={line} className="muted small">{line}</p>)}
      {item.state !== 'ended' && item.mine && !!item.every_seconds && <label className="room-routine-check small">Run only when there is something new
        <CheckSelect room disabled={saving} value={item.check?.failing ? BROKEN : item.check ? String(item.check.max_seconds) : ''}
          interval={runInterval(item.every_seconds, item.calendar && item.calendar.start_local === item.calendar.end_local ? item.calendar.weekdays : null)}
          change={value => void setCheck(item, value)}/></label>}
      {item.state !== 'ended' && (item.mine || item.created_by_me) && (confirm === item.id
        ? <span className="room-confirm"><span className="small">Cancel this routine?</span>
          <button type="button" className="secondary small-button" onClick={() => void cancel(item)}>Cancel routine</button>
          <button type="button" className="quiet small-button" onClick={() => setConfirm(null)}>Keep</button></span>
        : <button type="button" className="quiet small-button" onClick={() => setConfirm(item.id)}>Cancel…</button>)}
    </li>)}</ul>
      : <p className="muted small">None. Ask an agent here to do something on a schedule, for example “every weekday at 9, post the new filings”.</p>}
  </Pane>;
}
