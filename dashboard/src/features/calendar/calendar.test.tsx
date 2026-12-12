import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { CalendarPage } from './CalendarPage';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const pad = (value: number) => String(value).padStart(2, '0');
const key = (date: Date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
const today = new Date();
const TODAY = key(today);
const TOMORROW = key(new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1));

const stub = (events: object[]) =>
  stubFetch((path) =>
    path.startsWith('/api/v1/calendar/events') ? { ok: true, state: 'local', events, id: 'local-1' } : undefined,
  );

const sent = (fetchMock: ReturnType<typeof stub>, method: string) =>
  JSON.parse(String(fetchMock.mock.calls.find(([, init]) => init?.method === method)?.[1]?.body));

describe('all-day events', () => {
  it('saves a one-day event as offered: the same Starts and Ends date', async () => {
    const fetchMock = stub([]);
    renderWithDashboard(<CalendarPage />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: /New event/ }));
    const dialog = screen.getByRole('dialog', { name: 'New event' });
    fireEvent.change(within(dialog).getByLabelText('Title'), { target: { value: 'Birthday' } });
    fireEvent.click(within(dialog).getByLabelText('All day'));
    fireEvent.change(within(dialog).getByLabelText('Starts'), { target: { value: TODAY } });
    fireEvent.change(within(dialog).getByLabelText('Ends'), { target: { value: TODAY } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add event' }));
    await waitFor(() => expect(sent(fetchMock, 'POST')).toMatchObject({ start: TODAY, end: TOMORROW, all_day: true }));
  });

  // The second is an event saved without an end, which reports its start as the end.
  it.each([TOMORROW, TODAY])('shows the last day, not the day after (saved end %s)', async (end) => {
    const fetchMock = stub([
      { id: 'e1', title: 'Birthday', start: TODAY, end, all_day: true, editable: true, revision: 'r' },
    ]);
    renderWithDashboard(<CalendarPage />, dashboardData([]));
    fireEvent.click((await screen.findAllByText('Birthday'))[0]);
    const dialog = screen.getByRole('dialog', { name: 'Edit event' });
    expect(within(dialog).getByLabelText('Starts')).toHaveValue(TODAY);
    expect(within(dialog).getByLabelText('Ends')).toHaveValue(TODAY);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sent(fetchMock, 'PUT')).toMatchObject({ start: TODAY, end: TOMORROW }));
  });
});

describe('keyboard', () => {
  it('moves between days with the arrows and adds an event on Enter', async () => {
    stub([]);
    renderWithDashboard(<CalendarPage />, dashboardData([]));
    await screen.findByRole('button', { name: /New event/ });
    const day = document.querySelector<HTMLElement>(`.fc-daygrid-day[data-date="${TODAY}"]`)!;
    expect(day.tabIndex).toBe(0);
    day.focus();
    // Left on the grid's last day, right on any other.
    fireEvent.keyDown(day, {
      key: day.matches(':last-child') && !day.closest('tr')?.nextElementSibling ? 'ArrowLeft' : 'ArrowRight',
    });
    const next = document.activeElement as HTMLElement;
    expect(next).not.toBe(day);
    expect(next.tabIndex).toBe(0);
    expect(day.tabIndex).toBe(-1);
    fireEvent.keyDown(next, { key: 'Enter' });
    const dialog = screen.getByRole('dialog', { name: 'New event' });
    expect(within(dialog).getByLabelText('Starts')).toHaveValue(`${next.dataset.date}T09:00`);
  });
});

describe('while Nextcloud is off', () => {
  it('shows its last copy, takes new events, and says they go to Nextcloud when it is back', async () => {
    const fetchMock = stubFetch((path) =>
      path.startsWith('/api/v1/calendar/events')
        ? {
            ok: true,
            state: 'offline',
            fetched_at: new Date().toISOString(),
            calendar: { id: 'cal', name: 'Personal' },
            events: [
              { id: 'n1', title: 'Dentist', start: `${TODAY}T10:00:00`, end: `${TODAY}T11:00:00`, editable: false },
            ],
          }
        : undefined,
    );
    renderWithDashboard(<CalendarPage />, dashboardData([]));
    expect(await screen.findByText(/Nextcloud is off, so this is your calendar as of/)).toBeInTheDocument();
    expect((await screen.findAllByText('Dentist')).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: /New event/ }));
    const dialog = screen.getByRole('dialog', { name: 'New event' });
    fireEvent.change(within(dialog).getByLabelText('Title'), { target: { value: 'Haircut' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add event' }));
    await waitFor(() => expect(sent(fetchMock, 'POST')).toMatchObject({ title: 'Haircut' }));
  });
});
