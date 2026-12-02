/**
 * The live view's quick presets offer only presets the camera still has. One the camera lost (a reset, a
 * replacement — `missing_on_camera`) can't be recalled: its button only ever produced a camera error.
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/auth', () => ({ useAuth: () => ({ me: { permissions: {} }, isAdmin: true }) }));
vi.mock('@/components/Toast', () => ({ useToast: () => () => {} }));
vi.mock('@/components/PtzPad', () => ({ PtzPad: () => null, PtzSpeed: () => null }));
vi.mock('@/lib/ptz', async (orig) => {
  const real: any = await orig();
  return {
    ...real,
    usePtzCapabilities: () => ({ caps: { supported: true, continuous: { pan_tilt: true } }, checking: false, failed: false }),
    refreshPtzState: async () => {},
    ptzApi: {
      ...real.ptzApi,
      presets: async () => ({ presets: [
        { token: '1', name: 'Gate', missing_on_camera: false },
        { token: '2', name: 'Lost yard', missing_on_camera: true },
        { token: '3', name: 'Dock', missing_on_camera: false },
      ] }),
    },
  };
});

import { PtzControl } from './PtzControl';

const cam = { id: 'c1', slug: 'pt1', metadata: {}, onvif_capable: true } as any;

describe('PtzControl quick presets', () => {
  it('leaves out a preset the camera no longer has', async () => {
    render(<MemoryRouter><PtzControl cam={cam} sectionStyle={{}} /></MemoryRouter>);
    expect(await screen.findByRole('button', { name: 'Gate' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Dock' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Lost yard' })).toBeNull();
  });
});
