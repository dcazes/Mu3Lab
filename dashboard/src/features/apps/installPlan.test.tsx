import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AppSizesResponse } from '../../api';
import { stubFetch } from '../../test/fixtures';
import { forgetApiAnswers } from '../../lib/useApi';
import { InstallPlanDialog, sizeLabel } from './InstallPlanDialog';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forgetApiAnswers();
  localStorage.clear();
});

const size = (needed: number, download = needed) => ({
  download_bytes: download,
  needed_bytes: needed,
  disk_bytes: download * 4,
  needed_disk_bytes: needed * 4,
});

const sizes: AppSizesResponse = {
  apps: {
    surfsense: { ...size(2 * 1024 ** 3), updated_at: '', complete: true },
    mealie: { ...size(400 * 1024 ** 2), updated_at: '', complete: true },
  },
  selection: size(2.4 * 1024 ** 3),
  measured: true,
  free_bytes: 200 * 1024 ** 3,
};

function renderDialog(onInstall = vi.fn(), ids = ['surfsense', 'mealie', 'immich']) {
  render(
    <InstallPlanDialog
      ids={ids}
      names={{ surfsense: 'SurfSense', mealie: 'Mealie', immich: 'Immich' }}
      sizes={sizes}
      pending={false}
      onClose={vi.fn()}
      onInstall={onInstall}
    />,
  );
  return onInstall;
}

describe('InstallPlanDialog', () => {
  it('lists the smallest download first and apps still being measured last', () => {
    renderDialog();
    expect(screen.getAllByRole('listitem').map((item) => item.querySelector('b')?.textContent)).toEqual([
      'Mealie',
      'SurfSense',
      'Immich',
    ]);
    expect(screen.getByText('Checking size…')).toBeInTheDocument();
    expect(screen.getByText('2.4 GB to download · about 9.6 GB of disk space · 200.0 GB free')).toBeInTheDocument();
  });

  it('installs in the order the owner chose, remembering downloads at once', () => {
    const onInstall = renderDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Move SurfSense up' }));
    pick('Downloads at once', '2');
    fireEvent.click(screen.getByRole('button', { name: 'Install 3 apps' }));
    expect(onInstall).toHaveBeenCalledWith(['surfsense', 'mealie', 'immich'], 2);
    expect(localStorage.getItem('mu3lab.parallelDownloads')).toBe('2');
  });

  it('never offers more downloads at once than apps chosen', () => {
    localStorage.setItem('mu3lab.parallelDownloads', '6');
    const onInstall = renderDialog(vi.fn(), ['surfsense', 'mealie']);
    const counts = within(screen.getByRole('radiogroup', { name: 'Downloads at once' })).getAllByRole('radio');
    expect(counts.map((option) => option.textContent)).toEqual(['1', '2']);
    fireEvent.click(screen.getByRole('button', { name: 'Install 2 apps' }));
    expect(onInstall).toHaveBeenCalledWith(['mealie', 'surfsense'], 2);
    // Untouched, the owner's saved preference is kept for bigger selections.
    expect(localStorage.getItem('mu3lab.parallelDownloads')).toBe('6');
  });

  it('asks nothing about order for a single app and names it on the button', () => {
    renderDialog(vi.fn(), ['mealie']);
    expect(screen.queryByRole('radiogroup', { name: 'Downloads at once' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Move Mealie up' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Install Mealie' })).toBeInTheDocument();
  });
});

/** Picks ``choice`` in the side-by-side choice named ``label``. */
const pick = (label: string, choice: string) =>
  fireEvent.click(within(screen.getByRole('radiogroup', { name: label })).getByRole('radio', { name: choice }));

const machine = (id: string, name: string, allowed = true, reason = '') => ({ id, name, allowed, reason });

describe('InstallPlanDialog on several machines', () => {
  const power = machine('power-pc', 'Power PC');
  const home = machine('home', 'Home');
  const asleep = machine('small', 'Small PC', false, 'Small PC is asleep. Wake it first.');
  const plan = (apps: { id: string; machine: string }[]) =>
    stubFetch((path) =>
      path.startsWith('/api/v1/install-plan')
        ? { ok: true, apps: apps.map((app) => ({ ...app, machines: [home, power, asleep] })) }
        : {},
    );

  it('offers each app a machine, with the one that cannot take it disabled and explained', async () => {
    plan([
      { id: 'surfsense', machine: 'power-pc' },
      { id: 'mealie', machine: 'home' },
    ]);
    renderDialog(vi.fn(), ['surfsense', 'mealie']);
    const choice = within(await screen.findByRole('radiogroup', { name: 'Machine for SurfSense' }));
    expect(choice.getByRole('radio', { name: 'Power PC' })).toHaveAttribute('aria-checked', 'true');
    const sleeping = choice.getByRole('radio', { name: 'Small PC' });
    expect(sleeping).toBeDisabled();
    expect(sleeping).toHaveAttribute('title', 'Small PC is asleep. Wake it first.');
    expect(screen.queryByText(/^Installs on/)).not.toBeInTheDocument();
  });

  it('says where everything installs and sends the chosen machines', async () => {
    plan([
      { id: 'surfsense', machine: 'home' },
      { id: 'mealie', machine: 'home' },
    ]);
    const onInstall = renderDialog(vi.fn(), ['surfsense', 'mealie']);
    expect(await screen.findByText('Installs on Home')).toBeInTheDocument();
    pick('Machine for Mealie', 'Power PC');
    expect(screen.queryByText(/^Installs on/)).not.toBeInTheDocument();
    pick('Machine for SurfSense', 'Power PC');
    expect(screen.getByText('Installs on Power PC')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Install 2 apps' }));
    expect(onInstall).toHaveBeenCalledWith(['mealie', 'surfsense'], 2, { mealie: 'power-pc', surfsense: 'power-pc' });
  });

  it('holds the install while a suggested machine cannot take an app, and says why', async () => {
    plan([
      { id: 'surfsense', machine: 'small' },
      { id: 'mealie', machine: 'home' },
    ]);
    const onInstall = renderDialog(vi.fn(), ['surfsense', 'mealie']);
    expect(await screen.findByText('SurfSense: Small PC is asleep. Wake it first.')).toBeInTheDocument();
    const install = screen.getByRole('button', { name: 'Install 2 apps' });
    expect(install).toBeDisabled();
    pick('Machine for SurfSense', 'Power PC');
    expect(install).toBeEnabled();
    fireEvent.click(install);
    expect(onInstall).toHaveBeenCalledWith(['mealie', 'surfsense'], 2, { mealie: 'home', surfsense: 'power-pc' });
  });

  it('asks nothing and sends no machines when there is only one', async () => {
    stubFetch((path) =>
      path.startsWith('/api/v1/install-plan')
        ? { ok: true, apps: [{ id: 'mealie', machine: 'home', machines: [home] }] }
        : {},
    );
    const onInstall = renderDialog(vi.fn(), ['mealie']);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(screen.queryByRole('radiogroup', { name: 'Machine for Mealie' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Install Mealie' }));
    expect(onInstall).toHaveBeenCalledWith(['mealie'], 1);
  });
});

describe('sizeLabel', () => {
  it('says what is left to download when part of an app is already here', () => {
    expect(sizeLabel(size(0, 1024 ** 3))).toBe('Already downloaded · about 4.0 GB on disk');
    expect(sizeLabel(size(100 * 1024 ** 2, 1024 ** 3))).toBe('100.0 MB left to download · about 4.0 GB on disk');
    expect(sizeLabel(undefined)).toBe('Checking size…');
  });
});

describe('InstallPlanDialog for one app on several machines', () => {
  it('starts on the suggestion, holds the install while that machine cannot take it, and sends the choice', async () => {
    stubFetch((path) =>
      path.startsWith('/api/v1/install-plan')
        ? {
            ok: true,
            apps: [
              {
                id: 'speaches',
                machine: 'small',
                machines: [
                  machine('home', 'Home'),
                  machine('small', 'Small PC', false, 'Small PC is asleep. Wake it first.'),
                ],
              },
            ],
          }
        : {},
    );
    const onInstall = vi.fn();
    render(
      <InstallPlanDialog
        ids={['speaches']}
        names={{ speaches: 'Speaches' }}
        sizes={null}
        pending={false}
        onClose={vi.fn()}
        onInstall={onInstall}
      />,
    );
    expect(await screen.findByText('Speaches: Small PC is asleep. Wake it first.')).toBeInTheDocument();
    expect(screen.queryByText(/^Installs on/)).not.toBeInTheDocument();
    const install = screen.getByRole('button', { name: 'Install Speaches' });
    expect(install).toBeDisabled();
    pick('Machine for Speaches', 'Home');
    fireEvent.click(install);
    expect(onInstall).toHaveBeenCalledWith(['speaches'], 1, { speaches: 'home' });
  });
});
