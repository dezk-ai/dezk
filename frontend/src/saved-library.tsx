/* Saved Library page: member-scoped favorites, named collections, and saved searches.
 * Removing a favorite or deleting a collection never deletes underlying chats, files, or dashboards. */
import {useEffect, useMemo, useState, type FormEvent} from 'react';
import {
  createCollection,
  deleteCollection,
  deleteSavedSearch,
  LIBRARY_SECTIONS,
  loadLibrary,
  markItemUnavailable,
  moveItemToCollection,
  openSavedChat,
  removeSavedItem,
  renameCollection,
  renameSavedSearch,
  runSavedSearch,
  useLibrary,
  type LibrarySection,
  type SavedItem,
  type SavedKind,
  type SavedSearch,
} from './library-store';
import type {PaneSpec} from './pane-spec';

const PAGE_SIZE = 50;
const KIND_LABEL: Record<SavedKind, string> = {
  chat: 'Chat',
  message: 'Message',
  file: 'File',
  dashboard: 'Dashboard',
};
const SECTION_KIND: Partial<Record<LibrarySection, SavedKind>> = {
  chats: 'chat',
  messages: 'message',
  files: 'file',
  dashboards: 'dashboard',
};

export function SavedLibrary({
  open,
  section,
  onSectionChange,
  onClose,
  onOpenPane,
}: {
  open: boolean;
  section: LibrarySection;
  onSectionChange: (next: LibrarySection) => void;
  onClose: () => void;
  onOpenPane: (pane: PaneSpec) => void;
}) {
  const lib = useLibrary();
  const [query, setQuery] = useState('');
  const [collectionId, setCollectionId] = useState<string | null>(null);
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [message, setMessage] = useState<{text: string; error: boolean} | null>(null);
  const [busyId, setBusyId] = useState('');

  // Inline collection create / rename / delete confirmation (no nested modals).
  const [creatingCollection, setCreatingCollection] = useState(false);
  const [newCollectionName, setNewCollectionName] = useState('');
  const [renamingCollection, setRenamingCollection] = useState(false);
  const [collectionDraft, setCollectionDraft] = useState('');
  const [confirmDeleteCollection, setConfirmDeleteCollection] = useState(false);

  // Inline saved search rename.
  const [renamingSearchId, setRenamingSearchId] = useState<string | null>(null);
  const [searchDraft, setSearchDraft] = useState('');

  useEffect(() => {
    if (open) void loadLibrary(true);
  }, [open]);

  useEffect(() => {
    if (collectionId && !lib.collections.some(c => c.id === collectionId)) {
      setCollectionId(null);
      setRenamingCollection(false);
      setConfirmDeleteCollection(false);
    }
  }, [collectionId, lib.collections]);

  useEffect(() => {
    setLimit(PAGE_SIZE);
  }, [section, collectionId, query]);

  const activeCollection = useMemo(
    () => lib.collections.find(row => row.id === collectionId) ?? null,
    [lib.collections, collectionId],
  );

  const normalizedQuery = query.trim().toLowerCase();
  const kindFilter = SECTION_KIND[section];

  const filteredItems = useMemo(() => {
    if (section === 'searches') return [];
    return lib.items.filter(item => {
      if (kindFilter && item.kind !== kindFilter) return false;
      if (collectionId && item.collection_id !== collectionId) return false;
      if (!normalizedQuery) return true;
      return (
        item.title.toLowerCase().includes(normalizedQuery)
        || (item.metadata.path || '').toLowerCase().includes(normalizedQuery)
        || (item.metadata.snippet || '').toLowerCase().includes(normalizedQuery)
        || (item.metadata.bot_name || '').toLowerCase().includes(normalizedQuery)
      );
    });
  }, [lib.items, section, kindFilter, collectionId, normalizedQuery]);

  const filteredSearches = useMemo(() => {
    if (section !== 'searches' && section !== 'all') return [];
    if (collectionId) return [];
    return lib.searches.filter(row => {
      if (!normalizedQuery) return true;
      return row.name.toLowerCase().includes(normalizedQuery) || row.query.toLowerCase().includes(normalizedQuery);
    });
  }, [lib.searches, section, collectionId, normalizedQuery]);

  const shownItems = filteredItems.slice(0, limit);
  const hasMore = filteredItems.length > shownItems.length;

  async function handleCreateCollection(event: FormEvent) {
    event.preventDefault();
    const name = newCollectionName.trim();
    if (!name || busyId) return;
    setBusyId('create-collection');
    setMessage(null);
    try {
      const created = await createCollection(name);
      setNewCollectionName('');
      setCreatingCollection(false);
      setCollectionId(created.id);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not create collection.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleRenameCollection(event: FormEvent) {
    event.preventDefault();
    if (!activeCollection || busyId) return;
    const name = collectionDraft.trim();
    if (!name) return;
    setBusyId(activeCollection.id);
    setMessage(null);
    try {
      await renameCollection(activeCollection.id, name);
      setRenamingCollection(false);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not rename collection.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleDeleteCollection() {
    if (!activeCollection || busyId) return;
    setBusyId(activeCollection.id);
    setMessage(null);
    try {
      await deleteCollection(activeCollection.id);
      setCollectionId(null);
      setConfirmDeleteCollection(false);
      setRenamingCollection(false);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not delete collection.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleOpenItem(item: SavedItem) {
    const unavailableReason = !item.available
      ? item.unavailable_reason || 'This item is no longer available.'
      : lib.unavailable[item.id];
    if (unavailableReason) {
      setMessage({text: unavailableReason, error: true});
      return;
    }
    setMessage(null);
    if (item.kind === 'chat' || item.kind === 'message') {
      if (!item.metadata.conversation) {
        markItemUnavailable(item.id, 'This chat is no longer available.');
        return;
      }
      setBusyId(item.id);
      try {
        await openSavedChat({
          conversation: item.metadata.conversation,
          bot: item.metadata.bot,
          message: item.kind === 'message' ? item.metadata.message : undefined,
          turn: item.metadata.turn,
        });
        onClose();
      } catch (error) {
        markItemUnavailable(
          item.id,
          (error as Error).message || 'This item is no longer available.',
        );
      } finally {
        setBusyId('');
      }
      return;
    }
    if (item.kind === 'file') {
      if (!item.metadata.path) {
        markItemUnavailable(item.id, 'This file is no longer available.');
        return;
      }
      onOpenPane({kind: 'file', path: item.metadata.path});
      return;
    }
    if (item.metadata.page_id) {
      onOpenPane({kind: 'page', page: item.metadata.page_id});
      return;
    }
    if (item.metadata.app_id) {
      onOpenPane({kind: 'app', app: item.metadata.app_id});
      return;
    }
    if (item.metadata.path) {
      onOpenPane({kind: 'file', path: item.metadata.path});
      return;
    }
    markItemUnavailable(item.id, 'This dashboard is no longer available.');
  }

  async function handleRemoveItem(id: string) {
    if (busyId) return;
    setBusyId(id);
    setMessage(null);
    try {
      await removeSavedItem(id);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not remove item.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleMoveItem(id: string, nextCollection: string) {
    if (busyId) return;
    setBusyId(id);
    setMessage(null);
    try {
      await moveItemToCollection(id, nextCollection || null);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not update collection.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleRenameSearch(event: FormEvent, search: SavedSearch) {
    event.preventDefault();
    const name = searchDraft.trim();
    if (!name || busyId) return;
    setBusyId(search.id);
    setMessage(null);
    try {
      await renameSavedSearch(search.id, name);
      setRenamingSearchId(null);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not rename saved search.', error: true});
    } finally {
      setBusyId('');
    }
  }

  async function handleDeleteSearch(id: string) {
    if (busyId) return;
    setBusyId(id);
    setMessage(null);
    try {
      await deleteSavedSearch(id);
    } catch (error) {
      setMessage({text: (error as Error).message || 'Could not remove saved search.', error: true});
    } finally {
      setBusyId('');
    }
  }

  function handleRunSearch(search: SavedSearch) {
    onClose();
    runSavedSearch(search.query);
  }

  const showItemsSection = section !== 'searches';
  const showSearchesSection = section === 'searches' || (section === 'all' && !collectionId && filteredSearches.length > 0);
  const isEmpty = !showSearchesSection && filteredItems.length === 0;

  return <div className="saved-library">
    <div className="saved-toolbar">
      <div className="tabs" role="tablist" aria-label="Filter saved items">
        {LIBRARY_SECTIONS.map(tab => (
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
        className="saved-search"
        placeholder="Filter saved items"
        aria-label="Filter saved items"
        value={query}
        onChange={event => setQuery(event.target.value)}
      />
    </div>

    {section !== 'searches' && (
      <div className="saved-collections" role="region" aria-label="Collections">
        <div className="saved-collection-chips">
          <button
            type="button"
            className={'chip' + (collectionId === null ? ' active' : '')}
            aria-pressed={collectionId === null}
            onClick={() => { setCollectionId(null); setRenamingCollection(false); setConfirmDeleteCollection(false); }}
          >
            All collections
          </button>
          {lib.collections.map(col => (
            <button
              key={col.id}
              type="button"
              className={'chip' + (collectionId === col.id ? ' active' : '')}
              aria-pressed={collectionId === col.id}
              onClick={() => { setCollectionId(col.id); setRenamingCollection(false); setConfirmDeleteCollection(false); }}
            >
              {col.name}
            </button>
          ))}
          <button
            type="button"
            className="quiet small-button"
            aria-expanded={creatingCollection}
            onClick={() => { setCreatingCollection(v => !v); setNewCollectionName(''); }}
          >
            New collection
          </button>
        </div>

        {creatingCollection && (
          <form className="saved-inline-form" onSubmit={event => void handleCreateCollection(event)}>
            <label className="visually-hidden" htmlFor="saved-new-collection">Collection name</label>
            <input
              id="saved-new-collection"
              type="text"
              maxLength={64}
              placeholder="Collection name"
              value={newCollectionName}
              onChange={event => setNewCollectionName(event.target.value)}
              disabled={busyId === 'create-collection'}
            />
            <button type="submit" disabled={!newCollectionName.trim() || busyId === 'create-collection'}>
              Create collection
            </button>
            <button type="button" className="secondary" onClick={() => setCreatingCollection(false)}>
              Cancel
            </button>
          </form>
        )}

        {activeCollection && (
          <div className="saved-active-collection">
            {renamingCollection ? (
              <form className="saved-inline-form" onSubmit={event => void handleRenameCollection(event)}>
                <label className="visually-hidden" htmlFor="saved-rename-collection">Collection name</label>
                <input
                  id="saved-rename-collection"
                  type="text"
                  maxLength={64}
                  value={collectionDraft}
                  onChange={event => setCollectionDraft(event.target.value)}
                  disabled={busyId === activeCollection.id}
                />
                <button type="submit" disabled={!collectionDraft.trim() || busyId === activeCollection.id}>
                  Save name
                </button>
                <button type="button" className="secondary" onClick={() => setRenamingCollection(false)}>
                  Cancel
                </button>
              </form>
            ) : confirmDeleteCollection ? (
              <div className="saved-confirm-delete" role="alert">
                <span>Delete {activeCollection.name}? Saved items stay in Saved and original files or chats are not deleted.</span>
                <button type="button" className="secondary" disabled={busyId === activeCollection.id} onClick={() => void handleDeleteCollection()}>
                  Delete collection
                </button>
                <button type="button" className="quiet" onClick={() => setConfirmDeleteCollection(false)}>
                  Cancel
                </button>
              </div>
            ) : (
              <div className="saved-collection-actions">
                <span className="saved-collection-heading">{activeCollection.name}</span>
                <button
                  type="button"
                  className="quiet small-button"
                  onClick={() => { setCollectionDraft(activeCollection.name); setRenamingCollection(true); setConfirmDeleteCollection(false); }}
                >
                  Rename
                </button>
                <button
                  type="button"
                  className="quiet small-button"
                  onClick={() => { setConfirmDeleteCollection(true); setRenamingCollection(false); }}
                >
                  Delete collection
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    )}

    {message && (
      <p className={'saved-message ' + (message.error ? 'error' : 'ok')} role={message.error ? 'alert' : 'status'}>
        {message.text}
      </p>
    )}

    {lib.status === 'loading' && (
      <div className="skel-region">
        <span className="visually-hidden" role="status">Loading saved items…</span>
        {[0, 1, 2].map(i => (
          <div key={i} className="skel-row" aria-hidden="true">
            <span className="skel-bar" style={{width: `${60 - i * 10}%`}}/>
            <span className="skel-bar sm" style={{width: '32%'}}/>
          </div>
        ))}
      </div>
    )}

    {lib.status === 'failed' && (
      <p className="error" role="alert">{lib.error || 'Saved items could not be loaded.'}</p>
    )}

    {lib.status !== 'loading' && lib.status !== 'failed' && (
      <>
        {showItemsSection && shownItems.length > 0 && (
          <section className="saved-section" aria-label="Saved items">
            <ul className="saved-list">
              {shownItems.map(item => {
                const reason = !item.available
                  ? item.unavailable_reason || 'This item is no longer available.'
                  : lib.unavailable[item.id] || '';
                const isUnavailable = Boolean(reason);
                const subtext = item.kind === 'file' || (item.kind === 'dashboard' && item.metadata.path)
                  ? item.metadata.path
                  : item.kind === 'message'
                    ? item.metadata.snippet || ''
                    : item.metadata.bot_name || '';
                return (
                  <li key={item.id} className={'saved-row' + (isUnavailable ? ' is-unavailable' : '')}>
                    <button
                      type="button"
                      className="saved-row-main"
                      disabled={busyId === item.id}
                      onClick={() => void handleOpenItem(item)}
                    >
                      <span className="saved-row-heading">
                        <span className="saved-row-title">{item.title}</span>
                        <span className="saved-row-kind">{KIND_LABEL[item.kind]}</span>
                        {isUnavailable && <span className="pill warning">Unavailable</span>}
                      </span>
                      {subtext && (
                        <span className={'saved-row-sub muted small' + (item.metadata.path ? ' mono' : '')}>
                          {subtext}
                        </span>
                      )}
                      {reason && <span className="saved-unavailable small" role="note">{reason}</span>}
                      <span className="saved-row-cue" aria-hidden="true">›</span>
                    </button>
                    <div className="saved-row-actions">
                      {lib.collections.length > 0 && (
                        <select
                          aria-label={`Collection for ${item.title}`}
                          value={item.collection_id || ''}
                          disabled={busyId === item.id}
                          onChange={event => void handleMoveItem(item.id, event.target.value)}
                        >
                          <option value="">No collection</option>
                          {lib.collections.map(col => (
                            <option key={col.id} value={col.id}>{col.name}</option>
                          ))}
                        </select>
                      )}
                      <button
                        type="button"
                        className="quiet small-button"
                        aria-label={`Remove ${item.title} from Saved`}
                        disabled={busyId === item.id}
                        onClick={() => void handleRemoveItem(item.id)}
                      >
                        Remove
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
            {hasMore && (
              <button type="button" className="secondary" onClick={() => setLimit(current => current + PAGE_SIZE)}>
                Show more
              </button>
            )}
          </section>
        )}

        {showSearchesSection && (
          <section className="saved-section" aria-label="Saved searches">
            {section === 'all' && <h3 className="saved-section-title">Saved searches</h3>}
            {filteredSearches.length > 0 ? (
              <ul className="saved-list">
                {filteredSearches.map(search => (
                  <li key={search.id} className="saved-row">
                    {renamingSearchId === search.id ? (
                      <form className="saved-inline-form saved-search-rename" onSubmit={event => void handleRenameSearch(event, search)}>
                        <label className="visually-hidden" htmlFor={`saved-search-name-${search.id}`}>Saved search name</label>
                        <input
                          id={`saved-search-name-${search.id}`}
                          type="text"
                          maxLength={64}
                          value={searchDraft}
                          onChange={event => setSearchDraft(event.target.value)}
                          disabled={busyId === search.id}
                        />
                        <button type="submit" disabled={!searchDraft.trim() || busyId === search.id}>
                          Save name
                        </button>
                        <button type="button" className="secondary" onClick={() => setRenamingSearchId(null)}>
                          Cancel
                        </button>
                      </form>
                    ) : (
                      <>
                        <button type="button" className="saved-row-main" onClick={() => handleRunSearch(search)}>
                          <span className="saved-row-heading">
                            <span className="saved-row-title">{search.name}</span>
                            <span className="saved-row-kind">Search</span>
                          </span>
                          {search.name !== search.query && (
                            <span className="saved-row-sub muted small">{search.query}</span>
                          )}
                          <span className="saved-row-cue" aria-hidden="true">›</span>
                        </button>
                        <div className="saved-row-actions">
                          <button
                            type="button"
                            className="quiet small-button"
                            onClick={() => { setRenamingSearchId(search.id); setSearchDraft(search.name); }}
                          >
                            Rename
                          </button>
                          <button
                            type="button"
                            className="quiet small-button"
                            aria-label={`Remove saved search ${search.name}`}
                            disabled={busyId === search.id}
                            onClick={() => void handleDeleteSearch(search.id)}
                          >
                            Remove
                          </button>
                        </div>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              section === 'searches' && (
                <p className="muted saved-empty">
                  {normalizedQuery
                    ? 'No saved searches match your filter.'
                    : 'Save a conversation search from the search box to run it again here.'}
                </p>
              )
            )}
          </section>
        )}

        {isEmpty && (
          <p className="muted saved-empty">
            {normalizedQuery
              ? 'Nothing in Saved matches your filter.'
              : activeCollection
                ? 'This collection has no items yet.'
                : 'Star chats, messages, files, or dashboards to keep shortcuts here. Removing an item never deletes the original.'}
          </p>
        )}
      </>
    )}
  </div>;
}
