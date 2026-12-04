/**
 * J12 — a stale analytics save is refused, not applied (docs/features/analytics-stale-save.md, AC12).
 *
 * WHY THIS EARNS A JOURNEY. The fix spans three places that only meet in a real browser: the Zones tab loads the
 * config and its revision from `GET /cameras/{id}`, the save sends that revision as `If-Match` through the SPA's
 * fetch wrapper, and camera-mgmt compares it under the camera row lock and answers 412 with a body the SPA renders.
 * The vitest suite pins the tab against a fake API and the pytest suites pin the endpoint; neither can show that a
 * real header crosses the real proxy and comes back as the reload prompt.
 *
 * THE SCENARIO is the incident the brief opens with: two people (here, two browser contexts with their own
 * sessions) open the same camera's Zones tab. The first renames a zone and saves. The second, still looking at the
 * old config, renames the same zone and saves: they must be told, nothing they drew may be stored, and Reload must
 * show the first person's change. Renaming rather than drawing keeps the journey about the save, not about canvas
 * clicks.
 *
 * ANALYTICS IS ABSENT FROM THIS STACK, by profile (see e2e.env), so no engine receives the config. That is fine:
 * the check compares stored state only, and the engine push after a save is best-effort either way.
 */
import { expect, test, type Browser, type Page } from '@playwright/test';
import { service } from '../support/api';
import { login } from '../support/auth';
import { registerCamera } from '../support/cameras';
import { resetAppliance } from '../support/reset';

test.describe.configure({ timeout: 180_000 });

const DOCK = { kind: 'zone', name: 'Dock', color: '#00ff00', points: [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]] };
const STALE = /changed by someone else after you opened them/;

async function openZones(browser: Browser, cameraId: string): Promise<Page> {
  const context = await browser.newContext();
  const page = await context.newPage();
  await login(page, 'admin');
  await page.goto(`/#/cameras/config?cam=${cameraId}&tab=analytics`);
  // The tab drafts from its own load: wait for the stored zone, not just for the page.
  await expect(page.getByLabel('Zone name')).toHaveValue('Dock', { timeout: 60_000 });
  return page;
}

test.describe('J12 · a stale analytics save is refused, not applied', () => {
  test.beforeEach(async () => { await resetAppliance(); });
  test.afterAll(async () => { await resetAppliance(); });

  test('the second editor is told, nothing of theirs is stored, and Reload shows the first editor\'s zone',
    async ({ browser }) => {
      const api = await service();
      let cameraId: string;
      try {
        const cam = await registerCamera(api, 'one', { name: 'E2E Stale Save' });
        cameraId = cam.id;
        // Seeded through the documented API with no If-Match — the path scripts and integrations use (brief, D3).
        const seed = await api.put(`/api/cameras/${cam.id}/analytics`, { data: { regions: { z1: DOCK }, activities: [] } });
        expect(seed.status(), await seed.text()).toBe(200);
      } finally {
        await api.dispose();
      }

      // Both open the same camera before either saves.
      const first = await openZones(browser, cameraId!);
      const second = await openZones(browser, cameraId!);

      await first.getByLabel('Zone name').fill('Dock A');
      await first.getByRole('button', { name: 'Save zones' }).click();
      await expect(first.getByText('Zones saved')).toBeVisible();

      await second.getByLabel('Zone name').fill('Dock B');
      await second.getByRole('button', { name: 'Save zones' }).click();
      await expect(second.getByRole('alert').filter({ hasText: STALE })).toBeVisible();
      await expect(second.getByLabel('Zone name'), 'the refused draft stays on screen').toHaveValue('Dock B');

      const check = await service();
      try {
        const row = await (await check.get(`/api/cameras/${cameraId!}`)).json();
        expect(row.analytics_config.regions.z1.name, 'the first editor\'s save must survive').toBe('Dock A');
      } finally {
        await check.dispose();
      }

      await second.getByRole('button', { name: 'Reload' }).click();
      await expect(second.getByLabel('Zone name')).toHaveValue('Dock A');
      await expect(second.getByRole('alert').filter({ hasText: STALE })).toHaveCount(0);

      // After reloading, the second editor saves normally.
      await second.getByLabel('Zone name').fill('Dock C');
      await second.getByRole('button', { name: 'Save zones' }).click();
      await expect(second.getByText('Zones saved')).toBeVisible();

      await first.context().close();
      await second.context().close();
    });
});
