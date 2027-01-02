/* Routine Inbox page: lists each scheduled routine once with latest run status, summary,
 * unread filtering, archive/restore (without deleting chat history), and inline earlier runs. */
import {useEffect, useMemo, useState} from 'react';
import {openSavedChat} from './library-store';
import {
  filterRoutinesForSection,
  isRunArchived,
  isRunRead,
  isRunUnread,
  loadRoutineInbox,
  ROUTINE_INBOX_SECTIONS,
  routinePrimaryRun,
  routineUnreadCount,
  updateRoutineRuns,
  useRoutineInbox,
  type RoutineInboxItem,
  type RoutineInboxRun,
  type RoutineInboxSection,
  type RoutineRunStatus,
} from './routine-inbox-store';

const STATUS_LABEL: Record<RoutineRunStatus, string> = {
  completed: 'Completed',
  running: 'Running',
  paused: 'Paused',
  canceled: 'Canceled',
  failed: 'Failed',
  nothing_to_report: 'Nothing to report',
};

function cadenceText(item: RoutineInboxItem): string {
  if (item.paused) return 'Paused';
  if (item.state !== 'pending') return 'Ended';
  const due = new Date(item.due);
  if (Number.isNaN(due.getTime())) return 'Scheduled';
  if (item.calendar && item.every_seconds) {
    const days = item.calendar.weekdays.join(',') === '0,1,2,3,4'
      ? 'Mon–Fri'
      : item.calendar.weekdays.map(day => ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][day]).join(', ');
    const [h, m] = item.calendar.start_local.split(':').map(Number);
    const clock = new Date(2020, 0, 1, h, m).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
    return `${days} at ${clock}`;
  }
  const time = due.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  if (item.every_seconds === 86400) return `Daily at ${time}`;
  if (item.every_seconds === 604800) return `Weekly on ${due.toLocaleDateString([], {weekday: 'short'})} at ${time}`;
  if (item.every_seconds) {
    return item.every_seconds % 3600 === 0
      ? `Every ${item.every_seconds / 3600} h`
      : `Every ${Math.round(item.every_seconds / 60)} min`;
  }
  return due.toLocaleDateString([], {month: 'short', day: 'numeric'});
}

function runTimeText(run: RoutineInboxRun): string {
  const raw = run.finished_at ?? run.started_at;
  if (raw === undefined || raw === null) return '';
  const date = typeof raw === 'number' ? new Date(raw * 1000) : new Date(raw);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
}

export function RoutineInbox({
  open,
  section,
  onSectionChange,
  onClose,
}: {
  open: boolean;
  section: RoutineInboxSection;
  onSectionChange: (next: RoutineInboxSection) => void;
  onClose: () => void;
}) {
  const inbox = useRoutineInbox();
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [busyId, setBusyId] = useState('');
  const [message, setMessage] = useState<{text: string; error: boolean} | null>(null);

  useEffect(() => {
    if (open) void loadRoutineInbox(true);
  }, [open]);

  const visible = useMemo(
    () => filterRoutinesForSection(inbox.routines, inbox.states, section, query),
    [inbox.routines, inbox.states, section, query],
  );

  const unreadEntries = useMemo(() => {
    const entries: {schedule_id: string; message_id: string}[] = [];
    for (const routine of visible) {
      for (const run of routine.runs) {
        if (isRunUnread(run, inbox.states)) {
          entries.push({schedule_id: routine.id, message_id: run.message});
        }
      }
    }
    return entries;
  }, [visible, inbox.states]);

  async function mutate(
    busyKey: string,
    action: 'mark_read' | 'mark_unread' | 'archive' | 'unarchive',
    entries: {schedule_id: string; message_id: string}[],
  ) {
    if (!entries.length || busyId) return;
    setBusyId(busyKey);
    setMessage(null);
    try {
      await updateRoutineRuns(action, entries);
    } catch (error) {
      setMessage({text: (error as Error).message || 'The change could not be saved.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleOpenRun(routine: RoutineInboxItem, run: RoutineInboxRun) {
    setBusyId(run.message);
    setMessage(null);
    try {
      if (!isRunRead(run, inbox.states)) {
        void updateRoutineRuns('mark_read', [{schedule_id: routine.id, message_id: run.message}]).catch(() => {});
      }
      await openSavedChat({
        conversation: run.conversation,
        bot: routine.bot,
        message: run.message,
        turn: run.cursor,
      });
      onClose();
    } catch (error) {
      setMessage({text: (error as Error).message || 'This run could not be opened.', error: true});
    } finally {
      setBusyId('');
    }
  }

  return <div className="routine-inbox">
    <div className="routine-inbox-toolbar">
      <div className="tabs" role="tablist" aria-label="Filter routine runs">
        {ROUTINE_INBOX_SECTIONS.map(tab => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            className={'tab' + (section === tab.id ? ' active' : '')}
            aria-selected={section === tab.id}
            onClick={() => onSectionChange(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <input
        type="search"
        className="routine-inbox-search"
        placeholder="Filter routines"
        aria-label="Filter routines"
        value={query}
        onChange={event => setQuery(event.target.value)}
      />
      {unreadEntries.length > 0 && (
        <button
          type="button"
          className="secondary small-button"
          disabled={Boolean(busyId)}
          onClick={() => void mutate('mark-all', 'mark_read', unreadEntries)}
        >
          Mark all read
        </button>
      )}
    </div>

    {message && (
      <p className={'routine-inbox-message ' + (message.error ? 'error' : 'ok')} role={message.error ? 'alert' : 'status'}>
        {message.text}
      </p>
    )}

    {inbox.status === 'loading' && (
      <div className="skel-region">
        <span className="visually-hidden" role="status">Loading routine inbox…</span>
        {[0, 1, 2].map(i => (
          <div key={i} className="skel-row" aria-hidden="true">
            <span className="skel-bar" style={{width: `${58 - i * 8}%`}}/>
            <span className="skel-bar sm" style={{width: '36%'}}/>
          </div>
        ))}
      </div>
    )}

    {inbox.status === 'failed' && (
      <p className="error" role="alert">{inbox.error || 'Routine inbox could not be loaded.'}</p>
    )}

    {inbox.status !== 'loading' && inbox.status !== 'failed' && (
      visible.length > 0 ? (
        <ul className="routine-inbox-list" aria-label="Routines">
          {visible.map(routine => {
            const primary = routinePrimaryRun(routine, inbox.states, section);
            const unread = routineUnreadCount(routine, inbox.states);
            const isExpanded = Boolean(expanded[routine.id]);
            const activeRuns = routine.runs.filter(run => !isRunArchived(run, inbox.states) && run.status !== 'running');
            const archivedRuns = routine.runs.filter(run => isRunArchived(run, inbox.states));
            const statusText = primary ? STATUS_LABEL[primary.status] : 'Scheduled';
            const badgeKind = primary && (primary.status === 'failed' || primary.status === 'paused')
              ? 'warning'
              : unread > 0 && section !== 'archived'
                ? 'unread'
                : null;
            return (
              <li key={routine.id} className={'routine-inbox-item' + (unread > 0 && section !== 'archived' ? ' is-unread' : '')}>
                <div className="routine-inbox-row">
                  <button
                    type="button"
                    className="routine-inbox-main"
                    disabled={Boolean(primary && busyId === primary.message)}
                    onClick={() => {
                      if (primary) void handleOpenRun(routine, primary);
                      else void openSavedChat({conversation: routine.conversation, bot: routine.bot}).then(onClose).catch(error => {
                        setMessage({text: (error as Error).message || 'This conversation could not be opened.', error: true});
                      });
                    }}
                  >
                    <span className="routine-inbox-heading">
                      <span className="routine-inbox-title">{routine.label}</span>
                      {routine.bot_name && <span className="routine-inbox-meta">{routine.bot_name}</span>}
                      <span className="routine-inbox-meta">{cadenceText(routine)}</span>
                      <span className="routine-inbox-status">{statusText}</span>
                      {badgeKind === 'unread' && (
                        <span className="pill">{unread > 1 ? `${unread} unread` : 'Unread'}</span>
                      )}
                      {badgeKind === 'warning' && (
                        <span className="pill warning">{statusText}</span>
                      )}
                    </span>
                    <span className="routine-inbox-preview muted small">
                      {primary?.summary || routine.prompt}
                    </span>
                    <span className="routine-inbox-cue" aria-hidden="true">›</span>
                  </button>
                  <div className="routine-inbox-actions">
                    {primary && section !== 'archived' && (
                      <button
                        type="button"
                        className="quiet small-button"
                        disabled={Boolean(busyId)}
                        onClick={() => void mutate(
                          primary.message,
                          isRunRead(primary, inbox.states) ? 'mark_unread' : 'mark_read',
                          [{schedule_id: routine.id, message_id: primary.message}],
                        )}
                      >
                        {isRunRead(primary, inbox.states) ? 'Mark unread' : 'Mark read'}
                      </button>
                    )}
                    {section === 'archived' ? (
                      archivedRuns.length > 0 && (
                        <button
                          type="button"
                          className="quiet small-button"
                          aria-label={`Restore ${routine.label}`}
                          disabled={Boolean(busyId)}
                          onClick={() => void mutate(
                            routine.id,
                            'unarchive',
                            archivedRuns.map(run => ({schedule_id: routine.id, message_id: run.message})),
                          )}
                        >
                          Restore
                        </button>
                      )
                    ) : (
                      activeRuns.length > 0 && (
                        <button
                          type="button"
                          className="quiet small-button"
                          aria-label={`Archive ${routine.label}`}
                          disabled={Boolean(busyId)}
                          onClick={() => void mutate(
                            routine.id,
                            'archive',
                            activeRuns.map(run => ({schedule_id: routine.id, message_id: run.message})),
                          )}
                        >
                          Archive
                        </button>
                      )
                    )}
                    {routine.runs.length > 1 && (
                      <button
                        type="button"
                        className="quiet small-button"
                        aria-expanded={isExpanded}
                        aria-controls={`routine-runs-${routine.id}`}
                        onClick={() => setExpanded(prev => ({...prev, [routine.id]: !prev[routine.id]}))}
                      >
                        {isExpanded ? 'Hide runs' : `Earlier runs (${routine.runs.length})`}
                      </button>
                    )}
                  </div>
                </div>

                {isExpanded && routine.runs.length > 1 && (
                  <ul id={`routine-runs-${routine.id}`} className="routine-inbox-runs" aria-label={`Runs for ${routine.label}`}>
                    {routine.runs.map(run => {
                      const runRead = isRunRead(run, inbox.states);
                      const runArchived = isRunArchived(run, inbox.states);
                      return (
                        <li key={run.message} className={'routine-inbox-run' + (!runRead && !runArchived ? ' is-unread' : '')}>
                          <button
                            type="button"
                            className="routine-inbox-run-main"
                            disabled={busyId === run.message}
                            onClick={() => void handleOpenRun(routine, run)}
                          >
                            <span className="routine-inbox-run-head">
                              <span className="routine-inbox-run-time num">{runTimeText(run) || 'Run'}</span>
                              <span className="routine-inbox-status">{STATUS_LABEL[run.status]}</span>
                              {runArchived && <span className="routine-inbox-meta">Archived</span>}
                              {!runRead && !runArchived && <span className="pill">Unread</span>}
                            </span>
                            {run.summary && <span className="routine-inbox-preview muted small">{run.summary}</span>}
                          </button>
                          <div className="routine-inbox-actions">
                            <button
                              type="button"
                              className="quiet small-button"
                              disabled={Boolean(busyId)}
                              onClick={() => void mutate(
                                run.message,
                                runRead ? 'mark_unread' : 'mark_read',
                                [{schedule_id: routine.id, message_id: run.message}],
                              )}
                            >
                              {runRead ? 'Mark unread' : 'Mark read'}
                            </button>
                            {run.status !== 'running' && (
                              <button
                                type="button"
                                className="quiet small-button"
                                disabled={Boolean(busyId)}
                                onClick={() => void mutate(
                                  run.message,
                                  runArchived ? 'unarchive' : 'archive',
                                  [{schedule_id: routine.id, message_id: run.message}],
                                )}
                              >
                                {runArchived ? 'Restore' : 'Archive'}
                              </button>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="muted routine-inbox-empty">
          {query.trim()
            ? 'No routines match your filter.'
            : section === 'unread'
              ? 'No unread routine runs.'
              : section === 'archived'
                ? 'No archived routine runs. Archive completed runs from your inbox to keep them out of the way without deleting chat history.'
                : 'Scheduled routines appear here once they run. Archiving a run hides it from your inbox without deleting chat history.'}
        </p>
      )
    )}
  </div>;
}
