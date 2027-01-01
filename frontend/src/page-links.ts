/* ADR 0224: shared validation and company link-policy evaluation for clickable
 * links in interactive dashboard pages.
 *
 * These checks are client-side application guards, not an operating-system boundary.
 * The page frame keeps `sandbox="allow-scripts"` and never opens URLs directly. */

export const PAGE_LINK_LIMIT = 2048;

export type PageLinkPolicy = {
  mode: 'allow-all' | 'allowlist' | 'confirm' | 'blocked';
  allow: string[];
  deny: string[];
  copy_allowed: boolean;
  reason: string;
};

export type PageLinkDecision = {
  action: 'open' | 'confirm' | 'blocked';
  copyAllowed: boolean;
  href: string | null;
  hostname: string;
  reason: string;
};

export const DEFAULT_LINK_POLICY: PageLinkPolicy = {
  mode: 'blocked',
  allow: [],
  deny: [],
  copy_allowed: false,
  reason: 'External links are blocked by your company policy.',
};

const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
const IPV4_LIKE = /^(?:\d{1,3}|0x[0-9a-f]+)(?:\.(?:\d{1,3}|0x[0-9a-f]+)){0,3}$/i;
const MAX_DATA_DEPTH = 16;
const MAX_DATA_NODES = 50_000;
const MAX_DATA_URLS = 5_000;

export function normalizePageLinkPolicy(value: unknown): PageLinkPolicy {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return DEFAULT_LINK_POLICY;
  const raw = value as Record<string, unknown>;
  if (raw.mode !== 'allow-all' && raw.mode !== 'allowlist' && raw.mode !== 'confirm' && raw.mode !== 'blocked') {
    return DEFAULT_LINK_POLICY;
  }
  if (!Array.isArray(raw.allow) || !raw.allow.every((item): item is string => typeof item === 'string')) {
    return DEFAULT_LINK_POLICY;
  }
  if (!Array.isArray(raw.deny) || !raw.deny.every((item): item is string => typeof item === 'string')) {
    return DEFAULT_LINK_POLICY;
  }
  if (typeof raw.copy_allowed !== 'boolean' || typeof raw.reason !== 'string') {
    return DEFAULT_LINK_POLICY;
  }
  const cleanList = (items: string[]) => items
    .map(item => item.trim().toLowerCase().replace(/\.+$/, ''))
    .filter(item => item.length > 0);
  return {
    mode: raw.mode,
    allow: cleanList(raw.allow),
    deny: cleanList(raw.deny),
    copy_allowed: raw.mode === 'blocked' ? false : raw.copy_allowed,
    reason: raw.reason.slice(0, 300),
  };
}

export function isIpOrLocalHost(hostname: string): boolean {
  const clean = hostname.trim().toLowerCase().replace(/\.+$/, '');
  if (!clean) return true;
  if (clean === 'localhost' || clean.endsWith('.localhost')) return true;
  if (clean.startsWith('[') || clean.includes(':')) return true;
  if (IPV4_LIKE.test(clean)) return true;
  return false;
}

export function hostnameMatches(hostname: string, pattern: string): boolean {
  const host = hostname.trim().toLowerCase().replace(/\.+$/, '');
  const pat = pattern.trim().toLowerCase().replace(/\.+$/, '');
  if (!host || !pat) return false;
  if (pat.startsWith('*.')) {
    const suffix = pat.slice(1);
    const bare = pat.slice(2);
    return bare.length > 0 && host.endsWith(suffix) && host !== bare;
  }
  return host === pat;
}

export function validatePageLink(value: unknown): {href: string; hostname: string} | {error: string} {
  if (typeof value !== 'string' || !value.trim()) {
    return {error: 'This link is empty or invalid.'};
  }
  if (value.length > PAGE_LINK_LIMIT) {
    return {error: `This link exceeds the ${PAGE_LINK_LIMIT}-character limit.`};
  }
  if (CONTROL_CHARS.test(value)) {
    return {error: 'This link contains invalid control characters.'};
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return {error: 'This link is not a valid address.'};
  }
  if (url.protocol !== 'https:') {
    return {error: 'Only https:// links can be opened from dashboards.'};
  }
  if (url.username || url.password) {
    return {error: 'Links with embedded credentials are not allowed.'};
  }
  const hostname = url.hostname.trim().toLowerCase().replace(/\.+$/, '');
  if (isIpOrLocalHost(hostname)) {
    return {error: 'Links to local or IP-literal addresses are not allowed.'};
  }
  return {href: url.href, hostname};
}

/** Collect validated https URLs present verbatim in the static page data snapshot. */
export function extractDataUrls(data: unknown): Set<string> {
  const urls = new Set<string>();
  const stack: Array<{value: unknown; depth: number}> = [{value: data, depth: 0}];
  let visited = 0;
  while (stack.length > 0 && visited < MAX_DATA_NODES && urls.size < MAX_DATA_URLS) {
    const current = stack.pop()!;
    visited += 1;
    const {value, depth} = current;
    if (typeof value === 'string') {
      if (value.startsWith('https://')) {
        const checked = validatePageLink(value);
        if ('href' in checked) urls.add(checked.href);
      }
      continue;
    }
    if (depth >= MAX_DATA_DEPTH || !value || typeof value !== 'object') continue;
    if (Array.isArray(value)) {
      for (let i = 0; i < value.length; i += 1) {
        stack.push({value: value[i], depth: depth + 1});
      }
    } else {
      for (const child of Object.values(value as Record<string, unknown>)) {
        stack.push({value: child, depth: depth + 1});
      }
    }
  }
  return urls;
}

export function evaluatePageLink(
  value: unknown,
  policy: PageLinkPolicy,
  dataUrls?: ReadonlySet<string>,
): PageLinkDecision {
  const validated = validatePageLink(value);
  if ('error' in validated) {
    return {action: 'blocked', copyAllowed: false, href: null, hostname: '', reason: validated.error};
  }
  const {href, hostname} = validated;
  if (policy.mode === 'blocked') {
    return {
      action: 'blocked',
      copyAllowed: false,
      href,
      hostname,
      reason: policy.reason || 'Your company policy blocks external links from dashboards.',
    };
  }
  if (policy.deny.some(pattern => hostnameMatches(hostname, pattern))) {
    return {
      action: 'blocked',
      copyAllowed: false,
      href,
      hostname,
      reason: `Your company security policy blocks ${hostname}.`,
    };
  }
  if (policy.mode === 'confirm') {
    return {
      action: 'confirm',
      copyAllowed: Boolean(policy.copy_allowed),
      href,
      hostname,
      reason: 'This page asks to open this address in a new tab:',
    };
  }
  if (policy.mode === 'allowlist' && !policy.allow.some(pattern => hostnameMatches(hostname, pattern))) {
    return {
      action: 'blocked',
      copyAllowed: Boolean(policy.copy_allowed),
      href,
      hostname,
      reason: `${hostname} is not on your company's allowed network list.`,
    };
  }
  const hostTrusted = policy.allow.some(pattern => hostnameMatches(hostname, pattern));
  const inData = Boolean(dataUrls && dataUrls.has(href));
  if (hostTrusted && inData) {
    return {action: 'open', copyAllowed: Boolean(policy.copy_allowed), href, hostname, reason: ''};
  }
  return {
    action: 'confirm',
    copyAllowed: Boolean(policy.copy_allowed),
    href,
    hostname,
    reason: 'This page asks to open this address in a new tab:',
  };
}

/** Whether the browser reports active user activation, or null when unsupported. */
export function hasUserActivation(): boolean | null {
  if (typeof navigator === 'undefined') return null;
  const ua = (navigator as Navigator & {userActivation?: {isActive?: boolean}}).userActivation;
  if (!ua || typeof ua.isActive !== 'boolean') return null;
  return ua.isActive;
}
