import type { ProviderCatalogItem, ProviderMetadata } from '../../api';
import type { Tone } from '../../lib/services';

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
export function providerError(
  name: string,
  code?: string | null,
  router: RouterState = 'down',
): ProviderErrorView | null {
  switch (code) {
    case 'gateway_unavailable':
    case 'litellm_unavailable':
    case 'litellm_route_failed':
      return {
        // The error is from the last check; only blame the router while it is actually down.
        text:
          router === 'ok'
            ? 'Couldn’t check this key last time.'
            : `Couldn’t check this key: the AI router ${router === 'stopped' ? 'is stopped' : 'isn’t answering'}.`,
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

const ROUTER_CODES = ['gateway_unavailable', 'litellm_unavailable', 'litellm_route_failed'];

/** The AI router (LiteLLM) as the Apps page sees it now: a stale failed check doesn't make it down. */
export type RouterState = 'ok' | 'stopped' | 'down';

/** True when a failed check is because the AI router (not the key) didn't answer: said once for the page, not per key. */
export const isRouterCause = (code?: string | null) => Boolean(code && ROUTER_CODES.includes(code));

/** One key format to show ("AIza••••"), where the catalog lists several joined by "or". */
export const oneHint = (hint: string) => hint.split(' or ')[0];

export const names = (list: string[]) =>
  list.length > 1 ? `${list.slice(0, -1).join(', ')} and ${list[list.length - 1]}` : list[0];

/**
 * What is wrong with the connected providers, in one sentence whose tone is the worst row: red when a key has
 * its own problem, amber when keys only couldn't be checked. Null when nothing is wrong.
 */
export function providerSummary(
  list: Pick<ProviderMetadata, 'name' | 'state' | 'error' | 'error_code'>[],
  router: RouterState,
): { tone: Tone; text: string } | null {
  const working = list.filter((item) => ['verified', 'live'].includes(item.state) && !item.error);
  const unchecked = list.filter((item) => item.error && isRouterCause(item.error_code));
  const broken = list.filter((item) => item.error && !isRouterCause(item.error_code));
  if (!unchecked.length && !broken.length) return null;
  const parts = [
    working.length ? `Chat works through ${names(working.map((item) => item.name))}.` : '',
    unchecked.length
      ? `${names(unchecked.map((item) => item.name))} couldn’t be checked${
          router === 'ok'
            ? ' last time: check again.'
            : `: the AI router ${router === 'stopped' ? 'is stopped' : 'isn’t answering'}.`
        }`
      : '',
    broken.length ? `${names(broken.map((item) => item.name))} ${broken.length > 1 ? 'need' : 'needs'} attention.` : '',
  ];
  return { tone: broken.length ? 'red' : 'amber', text: parts.filter(Boolean).join(' ') };
}
