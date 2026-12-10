import type { ProviderCatalogItem } from '../../api';

export interface Detection {
  provider: ProviderCatalogItem;
  /** A distinctive prefix is certain; a shape match is a best guess the owner should confirm. */
  certain: boolean;
}

/**
 * A gentle heads-up for pastes that look unusual. It never blocks: the owner
 * decides, and the provider's live check has the final word.
 */
export function keyWarning(key: string): string {
  const value = key.trim();
  if (/\s/.test(value))
    return 'This contains spaces or line breaks, which API keys usually do not. Check it before connecting.';
  if (value.includes('://')) return 'This looks like a web address rather than a key. Check it before connecting.';
  return '';
}

/** Guess the provider from the key itself; mirrors ctl/ai/provider_catalog.py `detect`. */
export function detectProvider(key: string, catalog: ProviderCatalogItem[]): Detection | null {
  const value = key.trim();
  if (!value) return null;
  const byPrefix = catalog
    .flatMap((provider) => (provider.prefixes ?? []).map((prefix) => ({ provider, prefix })))
    .filter(({ prefix }) => value.startsWith(prefix))
    .sort((a, b) => b.prefix.length - a.prefix.length);
  if (byPrefix.length) return { provider: byPrefix[0].provider, certain: true };
  const byShape = catalog.filter((item) => item.key_pattern && new RegExp(item.key_pattern).test(value));
  return byShape.length === 1 ? { provider: byShape[0], certain: false } : null;
}

export interface ProviderErrorView {
  /** One plain sentence. */
  text: string;
  /** What the one button does: check again, or paste a new key. */
  action?: { label: string; kind: 'verify' | 'replace' };
}

/** A failed key check in one sentence and one action; unknown codes keep the server's own words. */
export function providerError(name: string, code?: string | null): ProviderErrorView | null {
  switch (code) {
    case 'gateway_unavailable':
    case 'litellm_unavailable':
    case 'litellm_route_failed':
      return {
        text: 'Couldn’t check this key: the AI router isn’t answering.',
        action: { label: 'Check again', kind: 'verify' },
      };
    case 'stream_slow':
      return {
        text: 'An outside model was slow during the check.',
        action: { label: 'Check again', kind: 'verify' },
      };
    case 'credential_rejected':
      return { text: `${name} rejected this key.`, action: { label: 'Paste a new key', kind: 'replace' } };
    case 'rate_limited_or_quota':
      return {
        text: `${name} is out of quota for now.`,
        action: { label: 'Check again later', kind: 'verify' },
      };
    default:
      return null;
  }
}
