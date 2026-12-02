import {ICON_PATHS, ICONS} from './bot-presets';

/** An agent's mark: its chosen icon, or the first letter of its name. The rail and a room share it. */
export function BotIcon({icon, name = '?'}: {icon?: string | null; name?: string}) {
  return icon && ICONS.includes(icon)
    ? <svg aria-hidden="true" viewBox="0 0 24 24"><path d={ICON_PATHS[icon as keyof typeof ICON_PATHS]}/></svg>
    : <>{name.trim().charAt(0).toUpperCase()}</>;
}
