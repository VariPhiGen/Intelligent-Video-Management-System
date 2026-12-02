/**
 * J11 — quality review: nothing leaves on a label until someone has looked at it.
 *
 * WHY THIS EARNS A JOURNEY. Four processes have to agree about one box. The
 * annotation route decides, inside its own transaction, to hold the label
 * instead of queueing it; the NVR holds the frame; the Quality page fetches
 * that frame through a capability gate and draws the box on it; a decision
 * goes back through a revision check. The Postgres suite
 * (test_quality_review_db.py) proves each rule against a real database, and
 * the contract suite proves every route is gated — but only here does a box
 * drawn on a REAL recorded frame turn up on the page, with the frame, and get
 * decided by a signed-in admin in a browser. Since slice 2 it also proves,
 * across ingest, database and page, that a second event of the same track is
 * folded and SAID to be folded, and that the frame is kept with the review.
 *
 * WHAT IT DELIBERATELY DOES NOT COVER. Delivery to the external QA application:
 * this stack has no QA sink, so an approved label is reported as "approved,
 * not published", which is the honest state and the one asserted. That a
 * configured sink receives the unchanged legacy payload is proven in the
 * Postgres suite, which stops at the outbox row by design. Nor the analytics
 * registry sync: this stack does not start analytics, so the AI event test
 * marks its one activity available itself (support/stack.ts,
 * seedAvailableActivity) and posts the event as analytics would.
 *
 * SETUP THROUGH THE SERVICE PRINCIPAL, DECISIONS THROUGH THE BROWSER. Creating a
 * camera and saving a box are arrangements this journey is not about, so they
 * go through the API (see support/api.ts on that choice). Reading the queue,
 * seeing the frame and deciding are the journey, so they happen on the page.
 */
import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import { service } from '../support/api';
import { login } from '../support/auth';
import {
  isoZ, nvrCameras, registerCamera, waitForHealth, waitForRecordedSpan, waitForRecording,
} from '../support/cameras';
import { resetAppliance } from '../support/reset';
import { clearWebhook, restoreCameras, seedAvailableActivity, webhookReceived } from '../support/stack';

test.describe.configure({ timeout: 300_000 });

const CLASS_KEY = 'e2e_hard_hat';
const CLASS_LABEL = 'E2e hard hat';          // the page's humanised class key
const OFF = { review_annotations: false, review_ai_events: false, ai_activities: [] as string[],
              review_window_minutes: 10080,
              // What a decision sends: nothing, unless a test says otherwise.
              on_approve: [] as { destination_id: string; format: string; kinds: string[] }[],
              on_reject: { enabled: false, destination_id: null, kinds: ['annotation', 'ai_event'] } };
const RECEIVER = 'E2E webhook receiver';

/** The receiver as an Event integrations destination, on. Reused across runs on one stack. */
async function receiverDestination(api: APIRequestContext): Promise<string> {
  const list = await (await api.get('/api/event-destinations')).json();
  let id: string | undefined = list.find((d: any) => d.name === RECEIVER)?.id;
  if (!id) {
    const created = await api.post('/api/event-destinations', { data: {
      name: RECEIVER, kind: 'webhook', allow_insecure: true,
      config: { url: 'http://webhook-sink:8080/quality', auth: 'none' } } });
    expect(created.status(), await created.text()).toBe(201);
    id = (await created.json()).id;
  }
  const on = await api.patch(`/api/event-destinations/${id}`, { data: { enabled: true } });
  expect(on.status(), await on.text()).toBe(200);
  return id!;
}

async function setQuality(api: APIRequestContext, over: Partial<typeof OFF>) {
  const resp = await api.put('/api/quality/config', { data: { ...OFF, ...over } });
  expect(resp.status(), await resp.text()).toBe(200);
}

async function ensureLabelClass(api: APIRequestContext) {
  const resp = await api.post('/api/label-classes', {
    data: { key: CLASS_KEY, label: 'E2E hard hat', color: '#ffcc00' },
  });
  // 409: an earlier journey run on this stack already made it.
  expect([201, 409], await resp.text()).toContain(resp.status());
}

/** A real frame from the camera, the thing an operator draws a box on. */
async function liveFrame(api: APIRequestContext, cameraId: string): Promise<Buffer> {
  let body: Buffer | null = null;
  await expect.poll(async () => {
    const resp = await api.get(`/api/cameras/${cameraId}/snapshot`);
    if (resp.status() !== 200) return resp.status();
    body = await resp.body();
    return 200;
  }, { timeout: 60_000, message: 'the camera never produced a frame to draw on' }).toBe(200);
  return body!;
}

/** Width and height from a JPEG's start-of-frame marker. */
function jpegSize(jpeg: Buffer): { width: number; height: number } {
  let i = 2;
  while (i + 9 < jpeg.length) {
    if (jpeg[i] !== 0xff) { i += 1; continue; }
    const marker = jpeg[i + 1];
    const length = jpeg.readUInt16BE(i + 2);
    if (marker >= 0xc0 && marker <= 0xc3) {
      return { height: jpeg.readUInt16BE(i + 5), width: jpeg.readUInt16BE(i + 7) };
    }
    i += 2 + length;
  }
  throw new Error('not a JPEG with a start-of-frame marker');
}

/**
 * Save a box the way the playback editor does: multipart, frame attached.
 *
 * A label belongs to recorded footage, so the NVR refuses one for a camera it
 * is not recording: 404 "Camera not found", which the api returns as 502. The
 * camera must be registered with recording on, and even then "connected" is
 * the relay's state; the NVR starts its recorder a little later. So this waits
 * for the NVR to know the camera. /api/nvr/cameras is the same set the NVR
 * checks (indexed cameras plus running recorders), so the poll waits on the
 * real condition rather than on a guessed delay. The first runs of J11 hit
 * both problems: cameras registered without recording, then the race.
 */
async function saveLabel(api: APIRequestContext, cam: { id: string; slug: string }) {
  await expect.poll(async () => (await nvrCameras(api)).some((r) => r.name === cam.slug),
    { timeout: 60_000, intervals: [1000], message: `the NVR never started recording ${cam.slug}` })
    .toBe(true);
  const frame = await liveFrame(api, cam.id);
  const { width, height } = jpegSize(frame);
  const resp = await api.post('/api/annotations', {
    multipart: {
      camera: cam.slug,
      timestamp: isoZ(new Date()),
      class_key: CLASS_KEY,
      bbox_x: String(Math.round(width * 0.25)),
      bbox_y: String(Math.round(height * 0.25)),
      bbox_w: String(Math.round(width * 0.2)),
      bbox_h: String(Math.round(height * 0.3)),
      frame_width: String(width),
      frame_height: String(height),
      image: { name: 'frame.jpg', mimeType: 'image/jpeg', buffer: frame },
    },
  });
  expect(resp.status(), await resp.text()).toBe(201);
  return resp.json();
}

async function reviews(api: APIRequestContext, query: string): Promise<any> {
  const resp = await api.get(`/api/quality/reviews?${query}`);
  expect(resp.status(), await resp.text()).toBe(200);
  return resp.json();
}

/** The frame on the page really decoded — not a placeholder box. */
async function expectFrameShown(page: Page) {
  const img = page.locator('.qr-frame img');
  await expect(img).toBeVisible();
  await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalWidth),
    { message: 'the review frame never decoded' }).toBeGreaterThan(0);
}

test.describe('J11 · quality review', () => {
  test.beforeEach(async () => {
    await restoreCameras();
    await resetAppliance();
    const api = await service();
    try {
      await setQuality(api, {});
      await ensureLabelClass(api);
    } finally {
      await api.dispose();
    }
  });

  test.afterAll(async () => {
    const api = await service();
    try {
      await setQuality(api, {});
    } finally {
      await api.dispose();
    }
    await restoreCameras();
    await resetAppliance();
  });

  test('with review off, a saved label never enters the queue', async () => {
    // The switch defaults off; drawing a box must behave exactly as before
    // the feature existed.
    const api = await service();
    try {
      const cam = await registerCamera(api, 'one', { name: 'E2E Quality Off', recording: true });
      await waitForHealth(api, cam.id, 'connected');
      await saveLabel(api, cam);
      expect((await reviews(api, 'state=pending')).total).toBe(0);
    } finally {
      await api.dispose();
    }
  });

  test('a manual label waits on the Quality page and an admin approves it there', async ({ page }) => {
    const api = await service();
    try {
      await setQuality(api, { review_annotations: true });
      const cam = await registerCamera(api, 'one', { name: 'E2E Quality Label', recording: true });
      await waitForHealth(api, cam.id, 'connected');
      const saved = await saveLabel(api, cam);

      const pending = await reviews(api, 'state=pending&kind=annotation');
      expect(pending.total).toBe(1);
      expect(pending.items[0].camera_slug).toBe(cam.slug);
      // Held, not sent: with no QA destination the page must say so up front.
      expect(pending.items[0].publish.state).toBe('no_destination');

      await login(page, 'admin');
      await page.goto('/#/quality');
      await page.getByRole('button', { name: new RegExp(CLASS_LABEL) }).click();
      await expectFrameShown(page);
      await expect(page.getByTestId('qr-box')).toBeVisible();

      await page.getByLabel('Reason (optional)').fill('hard hat clearly missing');
      await page.getByRole('button', { name: 'Approve', exact: true }).click();
      await expect(page.getByText('Approved · not published, no QA destination configured'))
        .toBeVisible();
      await expect(page.locator('.qr-state-approved')).toBeVisible();

      // The decision reached the table with the reviewer's identity, and the
      // frame stopped claiming it is still waiting.
      const approved = await reviews(api, 'state=approved&kind=annotation');
      expect(approved.total).toBe(1);
      expect(approved.items[0].decided_by).toBeTruthy();
      expect(approved.items[0].reason).toBe('hard hat clearly missing');
      const listing = await api.get(`/api/annotations?camera=${cam.slug}`);
      const mine = (await listing.json()).annotations.find((a: any) => a.id === saved.id);
      expect(mine.kept_reason).toBe('Approved in quality review, not published');
    } finally {
      await api.dispose();
    }
  });

  test('an approval is sent to a webhook with the frame the label was drawn on', async ({ page }) => {
    // Decision outputs (qa-event-review-decision-outputs.md, criterion 9): the
    // page decides, the api writes the message in the decision's transaction,
    // the event sender delivers it across the bridge, and the item then says
    // so. The receiver is a separate host because the product refuses
    // loopback targets.
    const api = await service();
    try {
      await clearWebhook();
      const dest = await receiverDestination(api);
      await setQuality(api, { review_annotations: true,
        on_approve: [{ destination_id: dest, format: 'vms', kinds: ['annotation'] }] });
      const cam = await registerCamera(api, 'one', { name: 'E2E Quality Output', recording: true });
      await waitForHealth(api, cam.id, 'connected');
      const saved = await saveLabel(api, cam);

      await login(page, 'admin');
      await page.goto('/#/quality');
      await page.getByRole('button', { name: new RegExp(CLASS_LABEL) }).click();
      await expectFrameShown(page);
      await page.getByRole('button', { name: 'Approve', exact: true }).click();
      await expect(page.locator('.qr-state-approved')).toBeVisible();
      // Queued, then sent by the event sender: "sent" only once the receiver took it.
      await expect.poll(async () => {
        const item = (await reviews(api, 'state=approved&kind=annotation')).items[0];
        return (item?.outputs || []).map((o: any) => `${o.destination}:${o.state}`).join(',');
      }, { timeout: 60_000, intervals: [1000], message: 'the approval never reached the receiver' })
        .toBe(`${RECEIVER}:sent`);
      // And the page says so on the item.
      await page.reload();
      await page.getByRole('button', { name: /^Approved/ }).click();
      await page.getByRole('button', { name: new RegExp(CLASS_LABEL) }).first().click();
      await expect(page.getByRole('list', { name: 'Where this decision was sent' }))
        .toContainText(`Sent to ${RECEIVER}`);

      const got = (await webhookReceived()).filter((r) => r.body?.type === 'quality.approved');
      expect(got).toHaveLength(1);                           // once, not per reload
      const [{ headers, body }] = got;
      expect(headers['idempotency-key']).toBe(body.message_id);
      expect(body.data.decision).toBe('approved');
      expect(body.data.decided_by).toBeTruthy();
      expect(body.data.item.annotation_id).toBe(saved.id);
      expect(body.data.item.label).toBe(CLASS_KEY);
      expect(body.camera.slug).toBe(cam.slug);
      // The label's own still, never a live frame: a real JPEG.
      expect(body.data.frame.state).toBe('attached');
      const jpeg = Buffer.from(body.data.frame.base64, 'base64');
      expect(jpeg.subarray(0, 2).toString('hex')).toBe('ffd8');
      expect(jpeg.length).toBe(body.data.frame.size);
    } finally {
      await setQuality(api, {});
      await api.dispose();
    }
  });

  test('an AI event arrives with the recorded frame of its moment, once, and can be rejected', async ({ page }) => {
    // This stack runs no analytics service, so nothing marks the activity
    // available and AI Config would refuse it with 422. See
    // seedAvailableActivity for what that does and does not prove.
    const restoreCatalog = await seedAvailableActivity({
      key: 'restricted_zone_entry', label: 'Restricted zone entry', color: '#4fd1c5',
      zoneRule: 'optional',
    });
    const api = await service();
    try {
      const cam = await registerCamera(api, 'one', { name: 'E2E Quality AI', recording: true });
      await waitForHealth(api, cam.id, 'connected');
      await waitForRecording(api, cam.slug);

      // The activity has to be configured on the camera, or ingest refuses it.
      const config = await api.put(`/api/cameras/${cam.id}/analytics`, {
        data: {
          regions: { region_1: { kind: 'zone', name: 'Gate zone', color: '#4fd1c5',
                                 points: [[0.1, 0.1], [0.9, 0.1], [0.5, 0.9]], direction: null } },
          activities: [{ type: 'restricted_zone_entry', regions: ['region_1'], params: {} }],
        },
      });
      expect(config.status(), await config.text()).toBe(200);
      await setQuality(api, { review_ai_events: true, ai_activities: ['restricted_zone_entry'] });

      // A moment that is inside the recording, so the evidence frame exists.
      const range = await waitForRecordedSpan(api, cam.slug, 20);
      const at = new Date(Date.parse(range.earliest) + 8_000);
      const event = {
        id: crypto.randomUUID(), sensor_id: cam.slug, activity: 'restricted_zone_entry',
        zone: 'region_1', started_at: isoZ(at), confidence: 0.91, object_class: 'person',
        track_id: 'e2e-track-7', attributes: { bbox: [0.2, 0.3, 0.45, 0.8] }, source: 'cpu',
      };
      // The same person a second later: a NEW event (its own id), same track.
      const again = { ...event, id: crypto.randomUUID(), started_at: isoZ(new Date(at.getTime() + 1_000)) };
      // Skip counts are kept per hour and outlive resetAppliance, so a rerun on
      // the same stack starts above zero: compare against the count before.
      const repeatsBefore = (await reviews(api, 'state=pending')).skipped.repeat;
      for (const batch of [[event], [event], [again]]) {
        // The replay must not create review work, and the volume guard folds
        // the second event of one track into the review already queued.
        const resp = await api.post('/api/analytics/events', { data: { events: batch } });
        expect(resp.status(), await resp.text()).toBe(200);
        expect((await resp.json()).rejected).toEqual([]);
      }
      const queued = await reviews(api, 'state=pending&kind=ai_event');
      expect(queued.total).toBe(1);
      expect(queued.items[0].box).not.toBeNull();
      // Folded, not lost: the page is told.
      expect(queued.skipped.repeat).toBe(repeatsBefore + 1);

      // The frame is the recording at the event's start, served as a JPEG,
      // and from then on kept with the review rather than read again.
      const frame = await api.get(`/api/quality/reviews/${queued.items[0].id}/image`);
      expect(frame.status(), await frame.text()).toBe(200);
      expect(frame.headers()['content-type']).toContain('image/jpeg');
      const kept = await api.get(`/api/quality/reviews/${queued.items[0].id}`);
      expect((await kept.json()).frame_stored).toBe(true);

      await login(page, 'admin');
      await page.goto('/#/quality');
      await page.getByRole('button', { name: /Restricted zone entry/ }).click();
      await expectFrameShown(page);
      await expect(page.getByText('Recorded frame at the moment the event started.')).toBeVisible();
      await expect(page.getByText('Kept with this review.')).toBeVisible();
      await expect(page.getByTestId('qr-skipped')).toContainText(/repeats? of an object already queued/);
      await page.getByRole('button', { name: 'Reject', exact: true }).click();
      await expect(page.locator('.qr-state-rejected')).toBeVisible();
      // No destination takes rejected AI events here (setQuality starts from
      // OFF), so the item says the decision went nowhere, not that it was sent.
      await expect(page.getByText(/^Recorded\. This decision was not sent anywhere/)).toBeVisible();
      expect((await reviews(api, 'state=rejected&kind=ai_event')).total).toBe(1);
    } finally {
      await api.dispose();
      await restoreCatalog();
    }
  });

  test('the queue and its frames are refused without a session', async ({ request }) => {
    for (const path of ['/api/quality/reviews', '/api/quality/config']) {
      const resp = await request.get(path);
      expect([401, 403], `${path} answered ${resp.status()}`).toContain(resp.status());
    }
  });
});
