/* Appearance constants and DOM application helpers for the standalone shell. */
import type {FontStyle, TextSize, Theme} from '../app-types';
import {applyInterfaceMode, type InterfaceMode} from '../interface-mode';

// The closed text sizes (percent of the browser text size) and font styles the server accepts.
export const TEXT_SIZES = [90, 100, 110, 125, 140] as const satisfies readonly TextSize[];
export const FONT_STYLES = [['condensed', 'Condensed'], ['standard', 'Standard'], ['system', 'System']] as const satisfies readonly (readonly [FontStyle, string])[];
// ADR 0178: the closed colour schemes the server accepts, with the name a member sees and the scheme background.
export const THEMES = [['dark', 'Dark', '#000000'], ['light', 'Light', '#ffffff'], ['graphite', 'Graphite', '#0e1013'], ['daylight', 'Daylight', '#eceff2'],
  ['paper', 'Paper', '#ece6da'], ['sage', 'Sage', '#e6ebe6'], ['dusk', 'Dusk', '#1f2227'], ['contrast', 'High Contrast', '#000000']] as const satisfies readonly (readonly [Theme, string, string])[];
export const TEXT_DEFAULTS = {text_size: 100 as TextSize, font: 'system' as FontStyle};
// The row value names the text size in words (the owner's example: "Graphite · Medium").
export const TEXT_SIZE_WORDS: Record<TextSize, string> = {90: 'Small', 100: 'Medium', 110: 'Large', 125: 'Larger', 140: 'Largest'};

export const textSize = (value: unknown): TextSize => TEXT_SIZES.includes(value as TextSize) ? value as TextSize : TEXT_DEFAULTS.text_size;
export const fontStyle = (value: unknown): FontStyle => FONT_STYLES.some(([key]) => key === value) ? value as FontStyle : TEXT_DEFAULTS.font;

export function applyAppearance(theme: string, size: TextSize = TEXT_DEFAULTS.text_size, font: FontStyle = TEXT_DEFAULTS.font, mode: InterfaceMode = 'full') {
  applyInterfaceMode(mode);
  document.documentElement.dataset.theme = theme;
  document.documentElement.dataset.textSize = String(size);
  document.documentElement.dataset.font = font;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content',
    THEMES.find(([key]) => key === theme)?.[2] || '#000000');
}
