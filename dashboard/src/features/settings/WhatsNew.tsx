import { ChevronRight } from 'lucide-react';
import type { Mu3LabChangelog, Mu3LabUpdate } from '../../api';
import { ExternalButton, LinkButton } from '../../components/Button';
import { Card, PageHeader } from '../../components/Layout';
import { useApi } from '../../lib/useApi';

export const RELEASES_URL = 'https://github.com/dcazes/Mu3Lab/releases';

/** Changes people never notice: tests, tidying, docs, build plumbing and dependency bumps. */
const BEHIND_THE_SCENES = /^((test|tests|chore|docs|ci|build|style|refactor)(\(.*?\))?!?:|bump\s)/i;

/** A commit subject in plain words: "fix(machines): turn off asks first" becomes "Turn off asks first". */
export function plainChange(subject: string): string {
  const text = subject.replace(/^[a-z]+(\(.*?\))?!?:\s*/i, '').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** What a release brings, in plain words: one line per development, or per change without them. */
export function highlights(lines: string[]): string[] {
  return lines.filter((line) => !BEHIND_THE_SCENES.test(line)).map(plainChange);
}

const SHOWN = 5;

/** A few lines, then the rest behind "N more". */
function ChangeList({ lines }: { lines: string[] }) {
  if (!lines.length) return <p className="muted">Nothing you would notice: fixes behind the scenes.</p>;
  const items = (part: string[]) => part.map((line, position) => <li key={`${position}-${line}`}>{line}</li>);
  return (
    <>
      <ul className="change-list">{items(lines.slice(0, SHOWN))}</ul>
      {lines.length > SHOWN && (
        <details className="collapsible">
          <summary>
            <ChevronRight />
            {lines.length - SHOWN} more
          </summary>
          <ul className="change-list collapsible-body">{items(lines.slice(SHOWN))}</ul>
        </details>
      )}
    </>
  );
}

/** "2026-10-20" as "20 Oct 2026", read as a local day. */
const day = (date: string) =>
  date ? new Date(`${date.slice(0, 10)}T12:00`).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '';

/** Release notes of the installed version and the few before it, plus what the next update brings. */
export function WhatsNew() {
  const changelog = useApi<Mu3LabChangelog>('/api/v1/system/changelog');
  const update = useApi<Mu3LabUpdate>('/api/v1/system/update').data;
  const releases = changelog.data?.releases ?? [];
  return (
    <>
      <PageHeader
        title="What’s new"
        description="What changed in this version of Mu3Lab and the ones before it."
        breadcrumb={{ label: 'Updates & power', to: '/settings/system' }}
        actions={<ExternalButton href={RELEASES_URL}>All releases on GitHub</ExternalButton>}
      />
      {update?.available && (
        <Card
          title="Coming in the next update"
          actions={
            <LinkButton size="sm" variant="primary" to="/settings/system">
              Update
            </LinkButton>
          }
        >
          <ChangeList lines={highlights(update.changes)} />
        </Card>
      )}
      {changelog.error && <p className="muted">{changelog.error}</p>}
      {!changelog.data && !changelog.error && <p className="muted">Loading release notes…</p>}
      {releases.map((release, index) => (
        <Card
          key={release.version || release.commit}
          title={
            release.version ? `Version ${release.version}${index === 0 ? ' (installed)' : ''}` : 'This development copy'
          }
          description={day(release.date)}
          // The installed version opens; older ones stay folded.
          collapsible
          defaultOpen={index === 0}
        >
          <ChangeList
            lines={
              release.developments?.length
                ? highlights(release.developments.map((development) => development.title))
                : highlights(release.changes)
            }
          />
        </Card>
      ))}
    </>
  );
}
