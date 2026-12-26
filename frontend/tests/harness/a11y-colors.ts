/* Shared color, luminance, WCAG contrast ratio, and CIE L*a*b* helpers for accessibility specs. */
import type {Locator} from '@playwright/test';

export const parseRgb = (css: string) => css.match(/\d+(\.\d+)?/g)!.slice(0, 3).map(Number);

export const linearChannel = (value: number) => {
  const srgb = value / 255;
  return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
};

export const luminance = ([r, g, b]: number[]) =>
  0.2126 * linearChannel(r) + 0.7152 * linearChannel(g) + 0.0722 * linearChannel(b);

export const contrastRatio = (a: number[], b: number[]) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (hi + 0.05) / (lo + 0.05);
};

export const colorContrastRatio = (a: string, b: string) => contrastRatio(parseRgb(a), parseRgb(b));

/** CIE 1976 L*a*b* under D65. */
export function cieLab([r, g, b]: number[]) {
  const [R, G, B] = [r, g, b].map(linearChannel);
  const f = (t: number) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116);
  const x = f((0.4124 * R + 0.3576 * G + 0.1805 * B) / 0.95047);
  const y = f((0.2126 * R + 0.7152 * G + 0.0722 * B));
  const z = f((0.0193 * R + 0.1192 * G + 0.9505 * B) / 1.08883);
  return [116 * y - 16, 500 * (x - y), 200 * (y - z)];
}

export const deltaE = (a: number[], b: number[]) =>
  Math.hypot(...cieLab(a).map((value, index) => value - cieLab(b)[index]));

/** Compute contrast ratio of an element's foreground color against its nearest opaque ancestor background. */
export async function elementContrast(element: Locator) {
  return element.evaluate(node => {
    const parse = (css: string) => css.match(/\d+(\.\d+)?/g)!.slice(0, 4).map(Number);
    const linear = (value: number) => {
      const srgb = value / 255;
      return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
    };
    const lum = ([r, g, b]: number[]) => 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
    let current: Element | null = node;
    let background = [255, 255, 255];
    while (current) {
      const value = parse(getComputedStyle(current).backgroundColor);
      if (value.length < 4 || value[3] > 0) { background = value; break; }
      current = current.parentElement;
    }
    const [hi, lo] = [lum(parse(getComputedStyle(node).color)), lum(background)].sort((a, b) => b - a);
    return (hi + 0.05) / (lo + 0.05);
  });
}

/** Browser-side WCAG contrast helper source string for injecting into `page.evaluate`. */
export const channelsOf = (css: string) =>
  css.startsWith('color(') ? parseRgb(css.replace(/^color\(srgb /, '')).map(value => value * 255) : parseRgb(css);
