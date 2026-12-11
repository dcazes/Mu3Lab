import type { AlertSettingsResponse } from '../api';
import { postJsonApi } from '../api/client';

/** Why this browser can't take notifications, or '' when it can. */
export function pushBlocker(): string {
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
    return iosBrowser()
      ? 'On iPhone and iPad, notifications work once Mu3Lab is on your Home Screen: tap Share, then Add to Home Screen, and open Mu3Lab from there.'
      : 'This browser can’t show notifications from websites. Try Safari, Chrome, Edge or Firefox.';
  }
  if (Notification.permission === 'denied')
    return 'Notifications are blocked for Mu3Lab in this browser’s settings. Allow them there, then come back.';
  return '';
}

function iosBrowser() {
  return /iPhone|iPad|iPod/.test(navigator.userAgent) && !(navigator as { standalone?: boolean }).standalone;
}

/** A name the person will recognise in their device list ("iPhone, Safari"). */
export function deviceName(): string {
  const agent = navigator.userAgent;
  const device = /iPhone/.test(agent)
    ? 'iPhone'
    : /iPad/.test(agent)
      ? 'iPad'
      : /Android/.test(agent)
        ? 'Android'
        : /Mac OS X/.test(agent)
          ? 'Mac'
          : /Windows/.test(agent)
            ? 'Windows'
            : 'Linux';
  const browser = /Edg\//.test(agent)
    ? 'Edge'
    : /Firefox\//.test(agent)
      ? 'Firefox'
      : /Chrome\//.test(agent)
        ? 'Chrome'
        : /Safari\//.test(agent)
          ? 'Safari'
          : 'browser';
  return `${device}, ${browser}`;
}

function keyBytes(base64url: string): ArrayBuffer {
  const padded = `${base64url}${'='.repeat((4 - (base64url.length % 4)) % 4)}`.replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(padded), (char) => char.charCodeAt(0)).buffer;
}

/** This browser's current push address, if notifications are on here. */
export async function currentSubscription(): Promise<PushSubscription | null> {
  if (pushBlocker() || !navigator.serviceWorker.controller) return null;
  const registration = await navigator.serviceWorker.ready;
  return registration.pushManager.getSubscription();
}

/** The short id the server lists a push address under (see ctl/api/routes/alerts.py). */
export async function deviceId(endpoint: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
  return Array.from(new Uint8Array(digest).slice(0, 8), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

async function register(subscription: PushSubscription) {
  const { endpoint, keys } = subscription.toJSON();
  return postJsonApi<AlertSettingsResponse>('/api/v1/alerts/devices', {
    endpoint,
    keys: { p256dh: keys?.p256dh ?? '', auth: keys?.auth ?? '' },
    device: deviceName(),
  });
}

/** Ask the person, then send this device their alerts. Throws a plain message when it can't. */
export async function turnOnHere(publicKey: string): Promise<AlertSettingsResponse> {
  const blocker = pushBlocker();
  if (blocker) throw new Error(blocker);
  if ((await Notification.requestPermission()) !== 'granted')
    throw new Error('Notifications weren’t allowed. Choose Allow when the browser asks.');
  const registration = await navigator.serviceWorker.ready;
  const existing = await registration.pushManager.getSubscription();
  const subscription =
    existing ??
    (await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(publicKey) }));
  return register(subscription);
}

/** Stop alerts on this device: the browser forgets its address and so does Mu3Lab. */
export async function turnOffHere(): Promise<AlertSettingsResponse | null> {
  const subscription = await currentSubscription();
  if (!subscription) return null;
  const { endpoint } = subscription;
  await subscription.unsubscribe();
  return postJsonApi<AlertSettingsResponse>('/api/v1/alerts/devices/remove', { endpoint });
}

/** Browsers renew push addresses now and then; telling the server again on each visit keeps it current. */
export async function refreshSubscription() {
  try {
    if (pushBlocker() || Notification.permission !== 'granted') return;
    const subscription = await currentSubscription();
    if (subscription) await register(subscription);
  } catch {
    // The next visit tries again; alerts still show in the bell.
  }
}
