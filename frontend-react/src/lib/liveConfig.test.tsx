/**
 * Live-view HLS URLs follow the port the API reports, not a constant.
 *
 * Each test re-imports the modules fresh, because the port is module-level
 * state, the same way auth.test.tsx handles `kc`.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { mockApi, principal } from '@/test/api';

vi.mock('keycloak-js', () => ({
  default: class FakeKeycloak {
    token = 'fake-token';
    async init() { return true; }
    async updateToken() { return true; }
    login() {}
    logout() {}
  },
}));

async function fresh() {
  vi.resetModules();
  const live = await import('./liveConfig');
  const api = await import('./api');
  return { ...live, hlsSrc: api.hlsSrc };
}

describe('hlsSrc on plain HTTP', () => {
  it('defaults to the appliance port when nothing has been reported', async () => {
    const { hlsSrc } = await fresh();
    expect(hlsSrc('cam-a')).toBe(`http://${location.hostname}:8988/cam-a/index.m3u8`);
  });

  it('uses the reported port for main and sub tracks', async () => {
    const { hlsSrc, setHlsPort } = await fresh();
    setHlsPort(19988);
    expect(hlsSrc('cam-a')).toBe(`http://${location.hostname}:19988/cam-a/index.m3u8`);
    expect(hlsSrc('cam-a', 'sub')).toBe(`http://${location.hostname}:19988/cam-a_sub/index.m3u8`);
  });

  it.each([undefined, null, 0, 70000, 8988.5, 'abc', {}])(
    'keeps the default for an invalid reported port (%s)',
    async (bad) => {
      const { hlsSrc, setHlsPort } = await fresh();
      setHlsPort(19988);
      setHlsPort(bad);
      expect(hlsSrc('cam-a')).toBe(`http://${location.hostname}:8988/cam-a/index.m3u8`);
    },
  );
});

describe('the port reaches hlsSrc through /api/auth/config', () => {
  it.each(['dev', 'oidc'])('in %s mode', async (mode) => {
    mockApi({
      'GET /api/auth/config': mode === 'dev'
        ? { mode: 'dev', hls_port: 19988 }
        : { mode: 'oidc', url: 'http://kc.invalid', realm: 'vms', client_id: 'vms-web', hls_port: 19988 },
      'GET /api/me': principal(),
    });
    vi.resetModules();
    const { AuthProvider } = await import('./auth');
    const { hlsSrc } = await import('./api');
    render(<AuthProvider><span data-testid="app">app</span></AuthProvider>);
    await screen.findByTestId('app');
    expect(hlsSrc('cam-a')).toBe(`http://${location.hostname}:19988/cam-a/index.m3u8`);
  });
});
