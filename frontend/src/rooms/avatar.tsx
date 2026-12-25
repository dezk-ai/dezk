/* Composite room avatar built from the icons/initials of accepted agents and members inside the room. */
import {useListedBots} from '../app/shell';
import {ACCENTS, homeAccent, useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {initials, roomInitials, type Room, type Thread} from './types';

type Tile =
  | {key: string; kind: 'agent'; accent: string; icon?: string; name: string}
  | {key: string; kind: 'person'; accent: string; name: string};

const MAX_TILES = 4;

export function RoomAvatar({room, thread, size = 'small'}: {room: Room; thread?: Thread | null; size?: 'small' | 'large'}) {
  const accent = useAccents();
  const listed = useListedBots();
  const listedById = new Map(listed.bots.map(item => [item.id, item]));
  const liveById = new Map((thread?.room.id === room.id ? thread.room.bots : []).map(item => [item.id, item]));

  const agentTiles: Tile[] = room.bots
    .filter(bot => bot.state === 'accepted')
    .map(bot => {
      const live = liveById.get(bot.id);
      const own = listedById.get(bot.bot);
      return {
        key: `a:${bot.id}`,
        kind: 'agent' as const,
        accent: accent(bot.bot),
        icon: live?.icon ?? own?.icon ?? undefined,
        name: live?.name ?? own?.name ?? bot.owner_name,
      };
    });

  const personTiles: Tile[] = room.members.map(person => ({
    key: `p:${person.handle}`,
    kind: 'person' as const,
    accent: ACCENTS[homeAccent(person.handle)],
    name: person.name,
  }));

  // Guarantee both agents and people show when both are present, then fill up to 4 tiles.
  const pickedAgents = agentTiles.slice(0, 2);
  const pickedPeople = personTiles.slice(0, 2);
  const tiles: Tile[] = [...pickedAgents, ...pickedPeople];
  if (tiles.length < MAX_TILES) {
    for (const extra of [...agentTiles.slice(2), ...personTiles.slice(2)]) {
      if (tiles.length >= MAX_TILES) break;
      tiles.push(extra);
    }
  }

  if (!tiles.length) {
    return <span className={'avatar room-avatar' + (size === 'large' ? ' large' : ' small')} aria-hidden="true">{roomInitials(room.name)}</span>;
  }

  return <span className={'avatar room-avatar room-avatar-composite' + (size === 'large' ? ' large' : ' small')}
    data-count={tiles.length} aria-hidden="true">
    {tiles.map(tile => <span key={tile.key} className="room-avatar-tile" data-kind={tile.kind} data-accent={tile.accent}>
      {tile.kind === 'agent'
        ? <BotIcon icon={tile.icon} name={tile.name}/>
        : (tiles.length === 1 ? initials(tile.name) : [...initials(tile.name)][0] || '?')}
    </span>)}
  </span>;
}
