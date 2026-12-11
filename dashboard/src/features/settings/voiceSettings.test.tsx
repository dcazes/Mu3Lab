import { cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import type { SpeechModelOption, VoiceApps, VoicePage } from '../../api';
import { aiModels, dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { voiceStatus, VoiceSettings } from './VoiceSettings';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function speechModel(id: string, name: string, inUse: boolean, downloaded = inUse): SpeechModelOption {
  return { id, name, note: '', precision: '16-bit', download_gb: 0.5, memory_gb: 1, downloaded, in_use: inUse };
}

function voicePage(overrides: Partial<VoicePage['settings']> = {}, searchInstalled = true): VoicePage {
  return {
    ok: true,
    installed: true,
    settings: {
      responsiveness: 'balanced',
      interruptions: true,
      voice: '',
      search: true,
      changed_at: '',
      changed_by: '',
      ...overrides,
    },
    speech: {
      app_id: 'speaches',
      installed: true,
      stt: {
        value: 'deepdml/faster-whisper-large-v3-turbo-ct2',
        options: [
          speechModel('deepdml/faster-whisper-large-v3-turbo-ct2', 'Whisper large v3 turbo', true),
          speechModel('Systran/faster-whisper-small', 'Whisper small', false),
        ],
      },
      tts: {
        value: 'speaches-ai/Kokoro-82M-v1.0-ONNX',
        options: [
          speechModel('speaches-ai/Kokoro-82M-v1.0-ONNX-int8', 'Kokoro small', false, true),
          speechModel('speaches-ai/Kokoro-82M-v1.0-ONNX', 'Kokoro full', true),
        ],
      },
      default_voice: 'af_heart',
    },
    voices: [
      { id: 'af_heart', name: 'Heart', accent: 'American', gender: 'female' },
      { id: 'bm_george', name: 'George', accent: 'British', gender: 'male' },
    ],
    search_installed: searchInstalled,
    search_app_id: 'searxng',
    active_job_id: '',
  };
}

function apps(on: boolean): VoiceApps {
  return {
    ok: true,
    installed: true,
    apps: [
      { id: 'beaver-habits', title: 'Beaver Habits', description: 'Habits.', operators_only: false, on },
      { id: 'kopia-ui', title: 'Backups', description: 'Backups.', operators_only: true, on: true },
    ],
  };
}

/** The whole page, answering every request it makes; ``puts`` collects what it saves. */
function renderPage({ page = voicePage(), appsOn = true } = {}) {
  const puts: { path: string; body: unknown }[] = [];
  let current = page;
  let currentApps = apps(appsOn);
  stubFetch((path, init) => {
    if (init?.method === 'PUT' || init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      puts.push({ path, body });
      if (path === '/api/v1/ai/voice/settings') {
        current = { ...current, settings: { ...current.settings, ...body } };
        return current;
      }
      if (path === '/api/v1/ai/voice/apps/beaver-habits') {
        currentApps = apps(body.on);
        return currentApps;
      }
      return { ok: true, job: { id: 'job-1', state: 'queued' } };
    }
    if (path === '/api/v1/ai/models') return aiModels();
    if (path === '/api/v1/ai/voice/settings') return current;
    if (path === '/api/v1/ai/voice/apps') return currentApps;
    if (path === '/api/v1/ai/voice/apps/check')
      return {
        ok: true,
        apps: [
          { id: 'beaver-habits', ok: true, tools: 12, detail: '' },
          { id: 'kopia-ui', ok: false, tools: 0, detail: 'ContextForge is not answering.' },
        ],
      };
    if (path === '/api/v1/ai/voice/reports')
      return {
        ok: true,
        reports: [{ id: '20261124-100000Z_room-a', who: 'Sam', started_at: 1795600000, seconds: 95, audio: true }],
      };
    if (path === '/api/v1/ai/voice/reports/20261124-100000Z_room-a')
      return {
        ok: true,
        id: '20261124-100000Z_room-a',
        who: 'Sam',
        started_at: 1795600000,
        seconds: 95,
        audio: true,
        lines: [
          { kind: 'said', who: 'person', text: 'Add dinner at seven', interrupted: false, at: 0 },
          { kind: 'tool', who: 'assistant', text: 'calendar-create_event({})', interrupted: false, at: 0 },
          { kind: 'said', who: 'assistant', text: 'Shall I add it?', interrupted: true, at: 0, reply_after: 1.25 },
        ],
      };
    if (path === '/api/v1/voice-key')
      return { ok: true, available: true, exists: false, base_url: '', models: [], created_at: '' };
    return undefined;
  });
  renderWithDashboard(<VoiceSettings />, dashboardData([]));
  return puts;
}

describe('Voice assistant settings', () => {
  it('switches one app off for voice and shows whether each app answers', async () => {
    const puts = renderPage();
    const habits = await screen.findByRole('switch', { name: 'Voice can use Beaver Habits' });
    expect(habits).toBeChecked();
    expect(await screen.findByText('12 tools')).toBeInTheDocument();
    expect(screen.getByText('Not answering')).toBeInTheDocument();
    expect(screen.getByText('Backups: ContextForge is not answering.')).toBeInTheDocument();
    fireEvent.click(habits);
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/apps/beaver-habits', body: { on: false } }),
    );
    await vi.waitFor(() =>
      expect(screen.getByRole('switch', { name: 'Voice can use Beaver Habits' })).not.toBeChecked(),
    );
  });

  it('turns web search off, and says when SearXNG is missing', async () => {
    const puts = renderPage({ page: voicePage({}, false) });
    expect(await screen.findByText('Needs SearXNG')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: 'Voice can search the web' }));
    await vi.waitFor(() => expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { search: false } }));
  });

  it('saves responsiveness and interruptions at once, with Undo', async () => {
    const success = vi.spyOn(toast, 'success');
    const puts = renderPage();
    const group = await screen.findByRole('radiogroup', { name: 'Responsiveness' });
    expect(within(group).getByRole('radio', { name: 'Balanced' })).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(within(group).getByRole('radio', { name: 'Fast' }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { responsiveness: 'fast' } }),
    );
    // The toast's Undo puts the earlier choice back.
    await vi.waitFor(() => expect(success).toHaveBeenCalled());
    (success.mock.lastCall?.[1]?.action as unknown as { onClick: () => void }).onClick();
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { responsiveness: 'balanced' } }),
    );
    fireEvent.click(screen.getByRole('switch', { name: 'Let people interrupt' }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { interruptions: false } }),
    );
  });

  it('lists call reports for administrators, opens one, and turns their audio off', async () => {
    const puts = renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Sam/ }));
    expect(await screen.findByText('Add dinner at seven')).toBeInTheDocument();
    expect(screen.getByText(/cut off · answered after 1.3 s/)).toBeInTheDocument();
    expect(screen.getByText('Asked an app')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Play the audio' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: 'Keep the audio too' }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { reports_audio: false } }),
    );
  });

  it('chooses a streaming speech model', async () => {
    const puts = renderPage();
    const group = await screen.findByRole('radiogroup', { name: 'How it hears you' });
    expect(screen.getByText(/Writes down each phrase once you stop talking/)).toBeInTheDocument();
    fireEvent.click(within(group).getByRole('radio', { name: 'Kroko' }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { stt_engine: 'kroko' } }),
    );
    expect(await screen.findByText(/Kroko ASR by Banafo/)).toBeInTheDocument();
  });

  it('chooses the assistant’s voice without a restart', async () => {
    const puts = renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /The assistant’s voice/ }));
    expect(screen.getByRole('option', { name: /Default voice\s*Heart, American/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('option', { name: /George/ }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({ path: '/api/v1/ai/voice/settings', body: { voice: 'bm_george' } }),
    );
  });

  it('changes the speech models only after confirming Speaches is set up again', async () => {
    const puts = renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Hearing model/ }));
    fireEvent.click(screen.getByRole('option', { name: /Whisper small/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Save speech models' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Change models' }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({
        path: '/api/v1/ai/voice/speech',
        body: { stt_model: 'Systran/faster-whisper-small', tts_model: 'speaches-ai/Kokoro-82M-v1.0-ONNX' },
      }),
    );
  });

  it('shows which speech models are downloaded and removes an unused one', async () => {
    const puts = renderPage();
    // The hearing model in use shows as the chosen one, and its picker lists its size when opened.
    fireEvent.click(await screen.findByRole('button', { name: /Speaking model/ }));
    expect(screen.getByRole('option', { name: /Kokoro small/ })).toHaveTextContent('Downloaded');
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'ArrowUp' });
    expect(screen.getByRole('listbox').parentElement).toHaveTextContent('16-bit: 0.5 GB download, about 1 GB memory.');
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Escape' });
    // The model the speech app uses now cannot be removed.
    expect(screen.queryByRole('button', { name: 'Remove Kokoro full' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Remove Whisper small' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove Kokoro small' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));
    await vi.waitFor(() =>
      expect(puts).toContainEqual({
        path: '/api/v1/ai/voice/speech/remove',
        body: { model: 'speaches-ai/Kokoro-82M-v1.0-ONNX-int8' },
      }),
    );
  });

  it("answers with chat's setting, with no model choice of its own", async () => {
    renderPage();
    expect(await screen.findByText('Same as chat: Outside providers')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Change in AI →' })).toHaveAttribute('href', '/settings/ai');
    expect(screen.queryByRole('radio', { name: /Same as chat/ })).not.toBeInTheDocument();
  });
});

describe('Voice page sentence', () => {
  it('says in one sentence how the assistant answers, and greys a stopped one with Start it', () => {
    const running = voiceStatus(service('livekit', 'LiveKit', 'optional'), aiModels(), voicePage());
    expect(running?.text).toMatch(/^The voice assistant answers through your outside providers, in the \w+ voice/);
    expect(running?.tone).toBe('green');
    const stopped = voiceStatus(
      service('livekit', 'LiveKit', 'optional', { display_state: 'stopped' }),
      aiModels(),
      voicePage(),
    );
    expect(stopped?.tone).toBe('gray');
    expect(stopped?.action).toBeTruthy();
  });
});
