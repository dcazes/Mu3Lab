import type { SharingLink, SharingPerson } from '../../api';

export const DAY_TEXT: Record<number, string> = { 1: '1 day', 7: '7 days', 30: '30 days', 0: 'No end date' };

/** "Fri 5 Dec" for a date or time, in the viewer's own words. */
export function shortDate(value: string) {
  if (!value) return '';
  const date = new Date(value.length === 10 ? `${value}T00:00:00` : value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
}

/** When an outside person's access ends, as a short phrase. */
export function endsText(person: Pick<SharingPerson, 'expires_at'>) {
  return person.expires_at ? `until ${shortDate(person.expires_at)}` : 'no end date';
}

/** The last day a link opens: Nextcloud stops it at the start of its expiry date. */
export function lastDay(link: Pick<SharingLink, 'expires'>) {
  if (!link.expires) return '';
  const date = new Date(`${link.expires}T00:00:00`);
  date.setDate(date.getDate() - 1);
  return date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
}

/**
 * The message the sender pastes into a text or email: the Tailscale steps while the person has
 * not accepted their invite yet, then each link. Written for someone who has never heard of
 * Tailscale, and for someone who already uses it.
 */
export function shareMessage(
  person: SharingPerson,
  links: Pick<SharingLink, 'name' | 'kind' | 'mode' | 'url' | 'expires'>[],
) {
  const lines: string[] = [`Hi ${person.name},`, ''];
  const collecting = links.length > 0 && links.every((link) => link.mode === 'collect');
  if (links.length === 0) lines.push('I’d like to share files with you from my home server.');
  else if (collecting) lines.push('You can send me files through my home server.');
  else
    lines.push(`I’ve shared ${links.length === 1 ? 'a file' : `${links.length} files`} with you from my home server.`);
  lines.push('');
  if (person.state !== 'connected' && person.invite_url) {
    lines.push(
      'First time only (about 5 minutes):',
      `1. Open this invite and accept it: ${person.invite_url}`,
      '   - Already use Tailscale? Sign in with the account you use and accept.',
      '   - New to Tailscale? Sign in with Google, Apple, Microsoft or GitHub. It’s free.',
      '   - If it says you can’t accept (a work account), add a personal account in the Tailscale app and accept with that.',
      '2. Install the Tailscale app (https://tailscale.com/download) and sign in with that same account.',
      '',
    );
  }
  if (links.length) {
    lines.push(
      person.state === 'connected' ? 'With Tailscale switched on, open:' : 'Then, with Tailscale switched on, open:',
    );
    for (const link of links) {
      const what =
        link.mode === 'collect' ? `Add your files to “${link.name}” (you won’t see what’s already in it)` : link.name;
      lines.push(`- ${what}: ${link.url}`);
    }
    const ends = lastDay(links[0]);
    if (ends) lines.push('', `${links.length === 1 ? 'The link works' : 'The links work'} until ${ends}.`);
  } else {
    lines.push('Once you’ve accepted, I’ll send the files. Keep Tailscale switched on to open them.');
  }
  return lines.join('\n');
}
