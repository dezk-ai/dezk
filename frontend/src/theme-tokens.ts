// The chat's colours for a framed page or app: each --pk-* token reads the chat's own token of the active scheme.
// Pages receive them in page-init; apps in the side pane receive them in a dezk-theme message.
// They are colours and a font name only, so the pane may post them to an opaque origin.
export const TOKENS: Record<string, string> = {
  '--pk-bg': '--bg', '--pk-panel': '--panel', '--pk-line': '--line', '--pk-text': '--text', '--pk-muted': '--muted',
  '--pk-accent': '--accent', '--pk-on-accent': '--on-accent', '--pk-good': '--success', '--pk-warning': '--stale',
  '--pk-bad': '--danger', '--pk-sans': '--sans', '--pk-s0': '--accent', '--pk-s1': '--stale', '--pk-s2': '--bot-violet-fg',
  '--pk-s3': '--bot-green-fg', '--pk-s4': '--bot-rose-fg', '--pk-s5': '--bot-olive-fg',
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
