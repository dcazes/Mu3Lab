import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useApi } from './useApi';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('useApi (review R22)', () => {
  it("never shows one resource's data as another's, and aborts the request no longer needed", async () => {
    const answers: Record<string, (body: unknown) => void> = {};
    const aborted: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (path: string, init: RequestInit) =>
          new Promise<Response>((resolve, reject) => {
            answers[path] = (body) => resolve(new Response(JSON.stringify(body), { status: 200 }));
            init.signal?.addEventListener('abort', () => {
              aborted.push(path);
              reject(new DOMException('aborted', 'AbortError'));
            });
          }),
      ),
    );
    const { result, rerender } = renderHook(({ path }: { path: string | null }) => useApi<{ name: string }>(path), {
      initialProps: { path: '/api/v1/apps/a' as string | null },
    });
    await act(async () => answers['/api/v1/apps/a']({ name: 'A' }));
    expect(result.current.data).toEqual({ name: 'A' });

    rerender({ path: '/api/v1/apps/b' });
    expect(result.current).toMatchObject({ data: null, loading: true });
    rerender({ path: '/api/v1/apps/c' });
    expect(aborted).toContain('/api/v1/apps/b');
    await act(async () => answers['/api/v1/apps/c']({ name: 'C' }));
    await waitFor(() => expect(result.current.data).toEqual({ name: 'C' }));

    rerender({ path: null });
    expect(result.current).toMatchObject({ data: null, loading: false });
  });

  it('polls again only once the last request was answered, or is stuck', async () => {
    vi.useFakeTimers();
    try {
      const answers: (() => void)[] = [];
      const fetched = vi.fn(
        (_path: string, _init: RequestInit) =>
          new Promise<Response>((resolve) => answers.push(() => resolve(new Response('{}', { status: 200 })))),
      );
      vi.stubGlobal('fetch', fetched);
      renderHook(() => useApi('/api/v1/home/board/data?slow', { interval: 700 }));
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(fetched).toHaveBeenCalledTimes(1);

      await act(async () => answers[0]());
      await act(() => vi.advanceTimersByTimeAsync(700));
      expect(fetched).toHaveBeenCalledTimes(2);

      // No answer at all (the phone changed networks): given up on, and asked again.
      await act(() => vi.advanceTimersByTimeAsync(31_000));
      expect(fetched).toHaveBeenCalledTimes(3);
      expect(fetched.mock.calls[1][1].signal?.aborted).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('opens a page again from its last answer, then shows the fresh one', async () => {
    let count = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ count: ++count }), { status: 200 })),
    );
    const first = renderHook(() => useApi<{ count: number }>('/api/v1/home/board'));
    await waitFor(() => expect(first.result.current.data).toEqual({ count: 1 }));
    first.unmount();

    // Back on Home: the board draws at once from what it had, without a loading state.
    const again = renderHook(() => useApi<{ count: number }>('/api/v1/home/board'));
    expect(again.result.current).toMatchObject({ data: { count: 1 }, loading: false });
    await waitFor(() => expect(again.result.current.data).toEqual({ count: 2 }));
  });
});
