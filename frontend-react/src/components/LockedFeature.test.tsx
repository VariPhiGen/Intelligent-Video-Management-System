/**
 * LockedFeature — the request it writes for the user, and the copy button's
 * three outcomes. The Shell tests cover when the page is shown; these cover
 * what it says and does once it is.
 *
 * The non-secure fallback is tested on purpose: an on-prem console is often
 * opened over plain http://<lan-address>, where navigator.clipboard does not
 * exist, so the fallback is the path many real users take.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BRAND } from './Logo';
import { LockedFeature, accessRequest } from './LockedFeature';

describe('accessRequest', () => {
  it('names the feature, the account, the role and what to change', () => {
    expect(accessRequest('Smart Search', ['Operator'], 'ana')).toBe(
      `Hi, could you give me access to Smart Search in ${BRAND.name}? I'm signed in as ana and my role is Operator. `
      + 'An administrator can grant it by adding the permission to my role.');
  });

  it('lists every role when there are several', () => {
    expect(accessRequest('Map', ['Operator', 'Viewer', 'Auditor'], 'ana'))
      .toContain('my roles are Operator, Viewer and Auditor.');
  });

  it('says so when there is no role, and reads without an account name', () => {
    expect(accessRequest('Map', [])).toContain(`${BRAND.name}? I don't have a VMS role yet.`);
  });
});

describe('LockedFeature copy button', () => {
  const page = () => render(<LockedFeature feature="Smart Search" icon="search" roles={['Operator']} subject="ana" />);
  const original = { secure: window.isSecureContext, clipboard: navigator.clipboard, exec: document.execCommand };

  afterEach(() => {
    Object.defineProperty(window, 'isSecureContext', { value: original.secure, configurable: true });
    Object.defineProperty(navigator, 'clipboard', { value: original.clipboard, configurable: true });
    document.execCommand = original.exec;
  });

  it('shows the request text it will copy', () => {
    page();
    expect(screen.getByText(/could you give me access to Smart Search/)).toBeInTheDocument();
  });

  it('copies with the Clipboard API in a secure context', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    page();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Copy request/ })); });
    expect(writeText).toHaveBeenCalledWith(accessRequest('Smart Search', ['Operator'], 'ana'));
    expect(screen.getByRole('button', { name: /Copied/ })).toBeInTheDocument();
  });

  it('falls back to a selection copy over plain HTTP', async () => {
    Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true });
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    const exec = vi.fn().mockReturnValue(true);
    document.execCommand = exec;
    page();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Copy request/ })); });
    expect(exec).toHaveBeenCalledWith('copy');
    expect(window.getSelection()?.toString()).toContain('could you give me access to Smart Search');
    expect(screen.getByRole('button', { name: /Copied/ })).toBeInTheDocument();
  });

  it('says how to finish by hand when copying is refused, instead of claiming success', async () => {
    Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true });
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn().mockReturnValue(false);
    page();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Copy request/ })); });
    expect(screen.queryByRole('button', { name: /Copied/ })).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(/press Ctrl\+C to copy it/);
  });
});
