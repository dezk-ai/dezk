// The chat's colours for a framed page or app: each --pk-* token reads the chat's own token of the active scheme.
// Pages receive them in page-init; apps in the side pane receive them in a dezk-theme message.
// They are colours and a font name only, so the pane may post them to an opaque origin.
export const TOKENS: Record<string, string> = {
  '--pk-bg': '--bg', '--pk-panel': '--panel', '--pk-surface': '--surface',
  '--pk-surface-hover': '--surface-hover', '--pk-surface-active': '--surface-active',
  '--pk-line': '--line', '--pk-line-soft': '--line-soft', '--pk-text': '--text', '--pk-muted': '--muted',
  '--pk-accent': '--accent', '--pk-accent-bg': '--appearance-accent-tint', '--pk-on-accent': '--on-accent',
  '--pk-good': '--success', '--pk-good-bg': '--success-tint',
  '--pk-warning': '--stale', '--pk-warning-bg': '--appearance-warning-tint',
  '--pk-bad': '--danger', '--pk-bad-bg': '--appearance-danger-tint',
  '--pk-sans': '--sans', '--pk-mono': '--mono', '--pk-shadow': '--appearance-shadow',
  '--pk-s0': '--accent', '--pk-s0-bg': '--appearance-accent-tint',
  '--pk-s1': '--stale', '--pk-s1-bg': '--appearance-warning-tint',
  '--pk-s2': '--bot-violet-fg', '--pk-s2-bg': '--bot-violet-bg',
  '--pk-s3': '--bot-green-fg', '--pk-s3-bg': '--bot-green-bg',
  '--pk-s4': '--bot-rose-fg', '--pk-s4-bg': '--bot-rose-bg',
  '--pk-s5': '--bot-olive-fg', '--pk-s5-bg': '--bot-olive-bg',
  '--pk-s6': '--bot-indigo-fg', '--pk-s6-bg': '--bot-indigo-bg',
};

export function themeTokens(): {tokens: Record<string, string>; scheme: 'light' | 'dark'} {
  const style = getComputedStyle(document.documentElement);
  const values: Record<string, string> = {};
  for (const [token, source] of Object.entries(TOKENS)) {
    const value = style.getPropertyValue(source).trim();
    if (value) values[token] = value;
  }
  return {tokens: values, scheme: style.colorScheme.includes('light') ? 'light' : 'dark'};
}
