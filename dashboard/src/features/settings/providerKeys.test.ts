import { describe, expect, it } from 'vitest';
import type { ProviderCatalogItem, ProviderMetadata } from '../../api';
import { detectProvider, keyWarning, oneHint, providerError, providerSummary } from './providerKeys';

const item = (id: string, prefix: string | string[], key_pattern = ''): ProviderCatalogItem => ({
  id,
  name: id,
  key_hint: '',
  prefixes: Array.isArray(prefix) ? prefix : prefix ? [prefix] : [],
  key_pattern,
  instructions: '',
});

const catalog = [
  item('groq', 'gsk_'),
  item('google', ['AIza', 'AQ.']),
  item('openrouter', 'sk-or-v1-'),
  item('mistral', '', '^[A-Za-z0-9]{32}$'),
  item('zhipu', '', '^[0-9a-f]{32}\\.[A-Za-z0-9]{16}$'),
];

describe('detectProvider', () => {
  it('is certain about distinctive prefixes', () => {
    expect(detectProvider(' gsk_abc ', catalog)).toEqual({ provider: catalog[0], certain: true });
    expect(detectProvider('sk-or-v1-abc', catalog)?.provider.id).toBe('openrouter');
  });

  it('knows every key format a provider has used', () => {
    expect(detectProvider('AIzaSyExample', catalog)?.provider.id).toBe('google');
    expect(detectProvider('AQ.Ab8RN6Example', catalog)?.provider.id).toBe('google');
  });

  it('only guesses from a key shape', () => {
    expect(detectProvider('A1b2'.repeat(8), catalog)).toEqual({ provider: catalog[3], certain: false });
    expect(detectProvider(`${'0123456789abcdef'.repeat(2)}.ABCDEFGHijklmnop`, catalog)?.provider.id).toBe('zhipu');
  });

  it('warns about odd pastes without refusing them', () => {
    const sentence = 'compare these two products: https://example.com/item';
    expect(keyWarning(sentence)).toMatch(/spaces or line breaks/);
    expect(keyWarning('https://example.com')).toMatch(/web address/);
    expect(keyWarning(' gsk_abc ')).toBe('');
  });

  it('gives up on anything else', () => {
    expect(detectProvider('', catalog)).toBeNull();
    expect(detectProvider('mystery', catalog)).toBeNull();
  });
});

describe('providerError', () => {
  it('turns a failed check into one sentence and one action', () => {
    expect(providerError('Groq', 'litellm_route_failed')).toEqual({
      text: 'Couldn’t check this key: the AI router isn’t answering.',
      action: { label: 'Check again', kind: 'verify' },
    });
    expect(providerError('Groq', 'stream_slow')?.text).toBe('An outside model was slow during the check.');
    expect(providerError('Groq', 'credential_rejected')).toMatchObject({
      text: 'Groq rejected this key.',
      action: { label: 'Paste a new key', kind: 'replace' },
    });
    expect(providerError('Groq', 'rate_limited_or_quota')?.action?.label).toBe('Check again later');
    expect(providerError('Groq', 'something_else')).toBeNull();
  });
});

describe('providerSummary', () => {
  const row = (name: string, state: string, error = '', error_code = '') => ({
    name,
    state: state as ProviderMetadata['state'],
    error,
    error_code,
  });
  const base = [row('Google', 'verified'), row('NVIDIA', 'degraded', 'x', 'litellm_unavailable')];

  it('is amber and names the cause when keys only could not be checked', () => {
    expect(providerSummary(base, 'stopped')).toEqual({
      tone: 'amber',
      text: 'Chat works through Google. NVIDIA couldn’t be checked: the AI router is stopped.',
    });
  });

  it('does not blame a router that is back up for an old failed check', () => {
    expect(providerSummary(base, 'ok')?.text).toBe(
      'Chat works through Google. NVIDIA couldn’t be checked last time: check again.',
    );
    expect(providerError('NVIDIA', 'litellm_unavailable', 'ok')?.text).toBe('Couldn’t check this key last time.');
  });

  it('is red when a key has its own problem, and null when all is well', () => {
    expect(providerSummary([...base, row('Groq', 'degraded', 'x', 'credential_rejected')], 'down')?.tone).toBe('red');
    expect(providerSummary([row('Google', 'verified')], 'ok')).toBeNull();
  });

  it('shows one key format', () => {
    expect(oneHint('AIza•••• or AQ.••••')).toBe('AIza••••');
  });
});
