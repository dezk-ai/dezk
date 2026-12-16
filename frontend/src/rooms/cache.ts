/* Bounded in-memory LRU cache for instant room switching (stale-while-revalidate).
 * Pruned on room snapshot updates and cleared on sign-out, unmount, and pagehide. */
import type {Thread} from './types';

const MAX_ROOMS = 16;

export const ROOM_PREFETCH_FRESH_MS = 15_000;

type CachedRoom = {
  thread: Thread;
  updatedAt: number;
};

const roomThreads = new Map<string, CachedRoom>();
const roomPrefetchInFlight = new Map<string, Promise<Thread | null>>();

export function getCachedRoomThread(roomId: string): Thread | null {
  const entry = roomThreads.get(roomId);
  if (!entry) return null;
  roomThreads.delete(roomId);
  roomThreads.set(roomId, entry);
  return entry.thread;
}

export function isRoomCacheFresh(roomId: string, now = Date.now()): boolean {
  const entry = roomThreads.get(roomId);
  return !!entry && now - entry.updatedAt < ROOM_PREFETCH_FRESH_MS;
}

export function setCachedRoomThread(roomId: string, thread: Thread): void {
  roomPrefetchInFlight.delete(roomId);
  if (roomThreads.has(roomId)) roomThreads.delete(roomId);
  roomThreads.set(roomId, {thread, updatedAt: Date.now()});
  while (roomThreads.size > MAX_ROOMS) {
    const oldest = roomThreads.keys().next().value;
    if (oldest === undefined) break;
    roomThreads.delete(oldest);
  }
}

export function deleteCachedRoomThread(roomId: string): void {
  roomThreads.delete(roomId);
  roomPrefetchInFlight.delete(roomId);
}

export function pruneRoomCache(joinedIds: ReadonlySet<string>): void {
  for (const id of [...roomThreads.keys()]) {
    if (!joinedIds.has(id)) roomThreads.delete(id);
  }
  for (const id of [...roomPrefetchInFlight.keys()]) {
    if (!joinedIds.has(id)) roomPrefetchInFlight.delete(id);
  }
}

export function getRoomPrefetch(roomId: string): Promise<Thread | null> | undefined {
  return roomPrefetchInFlight.get(roomId);
}

export function setRoomPrefetch(roomId: string, promise: Promise<Thread | null>): void {
  roomPrefetchInFlight.set(roomId, promise);
}

export function deleteRoomPrefetch(roomId: string): void {
  roomPrefetchInFlight.delete(roomId);
}

export function clearRoomCache(): void {
  roomThreads.clear();
  roomPrefetchInFlight.clear();
}
