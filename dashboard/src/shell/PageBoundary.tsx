import { RefreshCw, TriangleAlert } from 'lucide-react';
import { Component, type ErrorInfo, type ReactNode } from 'react';
import { postJsonApi } from '../api/client';
import { Button, LinkButton } from '../components/Button';
import { EmptyState } from '../components/Layout';

/** Send a failure to the server log once; a report that can't be sent changes nothing on screen. */
export function reportClientError(page: string, error: unknown, componentStack = '') {
  const message = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
  const stack = [error instanceof Error ? error.stack || '' : '', componentStack].filter(Boolean).join('\n');
  void postJsonApi('/api/v1/client-errors', {
    page: page.slice(0, 200),
    message: message.slice(0, 1000),
    stack: stack.slice(0, 8000),
  }).catch(() => undefined);
}

// After an update the old page code is gone from the server; reloading fetches the new one.
const OUTDATED = /dynamically imported module|Importing a module script failed|ChunkLoadError/i;

/**
 * One page failing (unexpected data, a bug) shows a problem screen in place of that page only:
 * the sidebar and search keep working, and moving to another page clears it.
 */
export class PageBoundary extends Component<{ path: string; children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidUpdate(previous: { path: string }) {
    // Moving to another page gives it a fresh try (the page's own state is kept otherwise).
    if (previous.path !== this.props.path && this.state.error) this.setState({ error: null });
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Page failed', error, info.componentStack);
    if (!OUTDATED.test(error.message)) reportClientError(this.props.path, error, info.componentStack || '');
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const outdated = OUTDATED.test(error.message);
    return (
      <EmptyState
        page
        icon={TriangleAlert}
        title={outdated ? 'Mu3Lab was updated' : 'This page hit a problem'}
        action={
          <div className="empty-actions">
            <Button variant="primary" icon={RefreshCw} onClick={() => window.location.reload()}>
              Reload
            </Button>
            <LinkButton to="/">Go home</LinkButton>
          </div>
        }
      >
        {outdated
          ? 'Reload to get the new version of this page.'
          : 'The rest of Mu3Lab still works. Reload to try again; the problem was saved in the server log.'}
      </EmptyState>
    );
  }
}
