import { cleanup, fireEvent, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { FilePicker } from './FilePicker';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

it('offers Open Nextcloud and Try again when the files cannot be listed', async () => {
  let ready = false;
  stubFetch(() =>
    ready
      ? { ok: true, path: '', items: [] }
      : new Response(JSON.stringify({ ok: false, error: 'Open Nextcloud once first.' }), { status: 409 }),
  );
  renderWithDashboard(
    <FilePicker picked={[]} onChange={() => undefined} />,
    dashboardData([service('nextcloud', 'Nextcloud', 'optional')]),
  );
  expect(await screen.findByText('Open Nextcloud once first.')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /Open Nextcloud/ })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Upload' })).toBeNull();
  expect(screen.queryByRole('textbox', { name: 'Filter this folder' })).toBeNull();
  ready = true;
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByRole('button', { name: 'Upload' })).toBeInTheDocument();
});
