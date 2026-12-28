import {useEffect, useRef, useState} from 'react';
import {Answer} from './turn-answer';

/* ADR 0133, 2026-10-10: a member shares one of their bot's finished answers
 * into a room they are in. They see the exact text and the room's current
 * members first; the post is theirs, marked as shared from the bot, and it is
 * refused if the text or the members change before they confirm. */

export type RoomRequest = (action: 'rooms' | 'room_share_preview' | 'room_share' | 'schedules' | 'schedule_room' | 'goal' | 'goal_decide' | 'question_answer',
  values: Record<string, unknown>) => Promise<unknown>;
type Preview = {room: string; room_name: string; text: string; members: string[]; digest: string; bot_name?: string};

export function ShareToRoom({conversation, message, request, offline, onClose, onShared}: {
  conversation: string;
  message: string;
  request: RoomRequest;
  offline: boolean;
  onClose: () => void;
  onShared: (roomName: string) => void;
}) {
  const [rooms, setRooms] = useState<{id: string; name: string}[] | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [status, setStatus] = useState(''), [busy, setBusy] = useState(false);
  const requestRef = useRef(request);
  const panelRef = useRef<HTMLElement>(null);
  const selectRef = useRef<HTMLSelectElement>(null);
  requestRef.current = request;
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      (selectRef.current ?? panelRef.current)?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, []);
  useEffect(() => {
    if (rooms?.length && document.activeElement === panelRef.current) {
      selectRef.current?.focus();
    }
  }, [rooms]);
  useEffect(() => {
    let alive = true;
    requestRef.current('rooms', {})
      .then(listed => {
        if (!alive) return;
        setRooms((listed as {id: string; name: string}[]).map(room => ({id: room.id, name: room.name})));
      })
      .catch(() => { if (alive) setStatus('Your rooms could not be loaded.'); });
    return () => { alive = false; };
  }, []);
  async function choose(room: string) {
    if (!room) { setPreview(null); return; }
    setBusy(true); setStatus('');
    try { setPreview(await request('room_share_preview', {room, conversation, message}) as Preview); }
    catch { setStatus('This answer cannot be shared to that room.'); }
    finally { setBusy(false); }
  }
  async function share() {
    if (!preview) return;
    setBusy(true);
    try {
      const result = await request('room_share', {room: preview.room, conversation, message, request: crypto.randomUUID(),
                                                  digest: preview.digest}) as Preview & {posted?: boolean};
      if (result.posted) { onShared(preview.room_name); }
      // A refused share's fresh preview keeps the bot it is shared from.
      else { setPreview({...result, bot_name: result.bot_name || preview.bot_name}); setStatus('The room\'s members changed. Check who will see it, then share again.'); }
    } catch { setStatus('The answer was not shared. Try again.'); }
    finally { setBusy(false); }
  }
  return <section ref={panelRef} tabIndex={-1} className="room-share open" aria-label="Share this answer to a room">
    {rooms === null && !status && <p className="muted small" role="status">Loading your rooms…</p>}
    {rooms !== null && (rooms.length
      ? <select ref={selectRef} aria-label="Room to share to" defaultValue="" disabled={busy} onChange={e => void choose(e.target.value)}>
        <option value="">Choose a room…</option>{rooms.map(room => <option key={room.id} value={room.id}>{room.name}</option>)}</select>
      : <p className="muted small">You are not in any rooms yet.</p>)}
    {preview && <div className="room-share-preview">
      <p className="small">Posts to <strong>{preview.room_name}</strong> as your message, marked as shared from {preview.bot_name || 'your agent'}.
        Everyone in the room sees it: {preview.members.join(', ')}.</p>
      <div className="room-share-text"><Answer text={preview.text} unverified={false}/></div>
    </div>}
    <div className="desktop-actions">
      {preview && <button type="button" disabled={busy || offline} onClick={() => void share()}>Share to {preview.room_name}</button>}
      <button type="button" className="secondary" onClick={onClose}>Cancel</button></div>
    {status && <p className="muted small" role="status">{status}</p>}
  </section>;
}
