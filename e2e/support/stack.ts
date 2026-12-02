/**
 * stack.ts — the few things a journey needs that are below the product's API.
 *
 * EVERYTHING HERE GOES THROUGH `docker exec`, and that is a deliberate limit
 * rather than a convenience. MediaMTX's control port is unpublished on purpose,
 * so reading the relay's path table means asking from inside the network. Doing
 * it this way keeps the host free of stack ports, which is what lets an E2E run
 * sit beside a developer's own stack.
 *
 * TWO KINDS OF THING LIVE HERE AND THEY ARE NOT THE SAME.
 *
 *   Observations   the relay path table, and what the frame broker and the
 *                  search index each believe they are working on. Used for
 *                  assertions the UI genuinely cannot make — "deleting a camera
 *                  took its sub track away too", or "switching indexing on
 *                  reached the service that does the decoding" — both invisible
 *                  on screen, and both exactly the drift these invariants exist
 *                  to prevent.
 *
 *   Interventions  stopping a camera container. This is not test scaffolding
 *                  reaching into the product; it is the physical event the
 *                  product is supposed to notice. A camera losing power has to
 *                  be simulated from outside the VMS, because from inside there
 *                  is nothing to call.
 */
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { CAMERAS, ONVIF, container } from './env';

const run = promisify(execFile);

async function docker(args: string[], timeoutMs = 20_000): Promise<string> {
  const { stdout } = await run('docker', args, { timeout: timeoutMs });
  return stdout;
}

/** Run a snippet of Python inside a container that sits on the compose bridge. */
async function insideNetwork(python: string): Promise<string> {
  return docker(['exec', ONVIF.container, 'python3', '-c', python]);
}

/**
 * Every path the relay currently holds, and whether it is ready.
 *
 * `ready` is the difference between "the api asked for this path" and "the
 * camera is actually feeding it", which is precisely the distinction a camera
 * status journey is about.
 */
export async function relayPaths(): Promise<{ name: string; ready: boolean }[]> {
  const out = await insideNetwork(
    'import json,urllib.request;' +
    "d=json.load(urllib.request.urlopen('http://mediamtx:9987/v3/paths/list'));" +
    "print(json.dumps([{'name':i['name'],'ready':bool(i.get('ready'))} for i in d.get('items',[])]))",
  );
  return JSON.parse(out.trim());
}

export async function relayPathNames(): Promise<string[]> {
  return (await relayPaths()).map((p) => p.name);
}

/** Is this exact relay path present? Used for both halves of J9. */
export async function relayHasPath(name: string): Promise<boolean> {
  return (await relayPathNames()).includes(name);
}

/**
 * The cameras the FRAME BROKER is decoding, and the ones the SEARCH INDEX is
 * ingesting.
 *
 * WHY THESE ARE OBSERVATIONS AND NOT SOMETHING THE API COULD ANSWER.
 * `GET /api/search/cameras` lists the REGISTRY's cameras — what the operator
 * could search — and says nothing about what the two services downstream of it
 * actually hold. The gap between those two is precisely where the 2026-09-18
 * defects lived: a camera the registry had opted into indexing that the broker
 * was not decoding, and a camera deleted from the registry that both services
 * kept working on for ever. Neither is visible from above, and neither has any
 * pixels.
 *
 * Both ports are unpublished on the bridge, so this asks from inside the
 * network, like `relayPaths` does.
 */
async function serviceCameras(url: string, key: string): Promise<string[]> {
  const out = await insideNetwork(
    'import json,urllib.request;' +
    `d=json.load(urllib.request.urlopen('${url}'));` +
    `print(json.dumps([i['${key}'] for i in d.get('cameras',[])]))`,
  );
  return JSON.parse(out.trim());
}

/** Slugs the frame broker is decoding. Keyed on `camera`, not `name` — the
 *  broker spells it differently from every other service here, which is a trap
 *  `frames_client.list_cameras` documents having fallen into. */
export async function brokerCameras(): Promise<string[]> {
  return serviceCameras('http://frames:8014/cameras', 'camera');
}

/** Slugs the search index is ingesting. */
export async function indexCameras(): Promise<string[]> {
  return serviceCameras('http://smartsearch:8013/cameras', 'name');
}

/** What the index believes one camera contributes, or null if it holds none. */
export async function indexDomains(slug: string): Promise<string[] | null> {
  const out = await insideNetwork(
    'import json,urllib.request;' +
    "d=json.load(urllib.request.urlopen('http://smartsearch:8013/cameras'));" +
    `print(json.dumps(next((sorted(i.get('domains') or []) for i in d.get('cameras',[]) ` +
    `if i['name']=='${slug}'), None)))`,
  );
  return JSON.parse(out.trim());
}

/**
 * Take a camera off the network, as a power cut or a pulled cable would.
 *
 * `stop`, not `pause`: a paused container still holds its TCP connections open,
 * so the relay would not see a disconnect and the product would have nothing to
 * notice. Stopping closes the socket, which is what a real camera does.
 */
export async function stopCamera(container: string): Promise<void> {
  await docker(['stop', '-t', '2', container], 40_000);
}

export async function startCamera(container: string): Promise<void> {
  await docker(['start', container], 40_000);
}

/** Both synthetic cameras running, whatever a previous test did to them. */
export async function restoreCameras(): Promise<void> {
  for (const cam of [CAMERAS.one.container, CAMERAS.two.container]) {
    const state = await docker(['inspect', '-f', '{{.State.Running}}', cam]).catch(() => 'true\n');
    if (state.trim() !== 'true') await startCamera(cam);
  }
}

/**
 * Give a camera the sub track a probe WOULD have stored, by writing the row the
 * product's own resolver writes.
 *
 * WHY THIS CANNOT GO THROUGH `POST /cameras/{id}/sub-track/resolve`, and why
 * that is the product behaving correctly rather than a gap. `substream.judge`
 * refuses a sub whenever the MAIN stream is already browser-safe: there is no
 * transcode for a sub to remove, so a second copy of every frame on disk buys
 * nothing. The synthetic cameras are H.264 — deliberately, because the live-view
 * journeys need a stream a browser can actually decode — so the resolver will
 * always, correctly, decline to give them a sub.
 *
 * A sub track is therefore a PRECONDITION this suite has to seed, exactly as J8
 * seeds a foreign index row: below the boundary under test, so that everything
 * above it stays real. Once the row exists, the relay's own reconcile loop
 * creates the `<slug>_sub` path (`relay_tracks_for` carries a resolved sub
 * on-demand for the HEVC live-view fallback), an operator can switch its
 * recording on through `PUT /cameras/{id}/sub-track`, and deletion tears both
 * tracks down — all product code, none of it stubbed.
 *
 * The dict mirrors what `substream.resolve_detailed` returns, field for field.
 * `recording_enabled` is false here for the same reason it is false there:
 * resolution records what a camera offers, switching it on is a separate act.
 */
export async function seedResolvedSubTrack(
  slug: string,
  which: keyof typeof CAMERAS,
): Promise<string> {
  const cam = CAMERAS[which];
  const urlRaw = `rtsp://${cam.host}:8554/${cam.path}-sub`;
  const subTrack = {
    url_raw: urlRaw,
    codec: 'h264',
    width: 640,
    height: 360,
    fps: 15,
    bitrate_mbps: 0.4,
    main_bitrate_mbps: 2.0,
    source: 'onvif',
    verified: true,
    recording_enabled: false,
    probed_at: new Date().toISOString(),
  };
  await docker([
    'exec', container('postgres'),
    'psql', '-U', 'rtsp', '-d', 'rtsp_relay', '-v', 'ON_ERROR_STOP=1', '-c',
    `UPDATE cameras SET sub_track = '${JSON.stringify(subTrack)}'::jsonb ` +
    `WHERE slug = '${slug}'`,
  ], 30_000);
  return urlRaw;
}

/** The camera's own RTSP URL — what a real ONVIF device would advertise. */
export function cameraRtspUrl(which: keyof typeof CAMERAS): string {
  const cam = CAMERAS[which];
  return `rtsp://${cam.host}:8554/${cam.path}`;
}

/**
 * The IP the ONVIF simulator has on the compose bridge.
 *
 * Discovery finds it by itself; this is for the tests that need to name the
 * device — adding it by IP rather than waiting for a scan, which is a supported
 * product path ("Manual IP") and a much faster one.
 */
export async function onvifSimIp(): Promise<string> {
  const out = await docker([
    'inspect', '-f',
    '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}',
    ONVIF.container,
  ]);
  return out.trim();
}

/**
 * Forget the last discovery scan.
 *
 * The wizard's first step renders from the job record in Valkey, not from the
 * device list — so a stack that has ever scanned shows "0 new cameras found"
 * and a "Scan again" button instead of the initial "Start auto-discovery". A
 * test that resets the DATABASE but not this one finds a different first screen
 * depending on what ran before it, which is precisely the inherited state that
 * makes journeys order-dependent.
 *
 * The key is the one scan_manager writes (`_JOB_KEY`); the lock is left alone
 * because a scan in flight should not be torn out from under itself.
 */
export async function clearScanJob(): Promise<void> {
  await docker(['exec', container('redis'), 'valkey-cli', 'DEL', 'discovery:scan:job'])
    .catch(async () => {
      await docker(['exec', container('redis'), 'redis-cli', 'DEL', 'discovery:scan:job']);
    });
}

/** psql against the api's database, inside the stack. Returns stdout, unaligned. */
async function psql(sql: string): Promise<string> {
  return docker([
    'exec', container('postgres'),
    'psql', '-U', 'rtsp', '-d', 'rtsp_relay', '-v', 'ON_ERROR_STOP=1', '-tA', '-c', sql,
  ], 30_000);
}

/**
 * Make one activity addable on AI Config, as the analytics registry would.
 *
 * WHY THIS IS AN INTERVENTION, NOT A SHORTCUT. AI Config only accepts an
 * activity whose catalog row is `available`, and only the analytics service's
 * registry (GET /activities, copied in by analytics_client.sync_activity_catalog)
 * makes a row available. Analytics is a `--profile analytics` service with an
 * ML image, so the E2E stack does not start it, and the catalog stays at the
 * migrations' `unregistered`. This writes the row the sync would have written,
 * from the activity's own definition, so a journey can test what happens AFTER
 * an activity is configured. It does not prove the registry sync itself: that
 * is analytics_client's and activity_catalog's unit and *_db.py suites.
 *
 * The sync cannot undo it mid-run: with analytics unreachable,
 * fetch_activity_definitions returns None and sync_catalog is never called.
 *
 * Returns a function that puts the row back as it was (deleted, if it did not
 * exist), so the journey leaves the catalog as it found it.
 */
export async function seedAvailableActivity(def: {
  key: string; label: string; color: string; zoneRule: 'optional' | 'required' | 'tripwire';
}): Promise<() => Promise<void>> {
  if (!/^[a-z0-9_]+$/.test(def.key)) throw new Error(`unexpected activity key ${def.key}`);
  const before = (await psql(
    `SELECT status || ',' || zone_rule FROM analytics_activity_types WHERE key = '${def.key}'`,
  )).trim();
  const q = (s: string) => `'${s.replace(/'/g, "''")}'`;
  await psql(
    'INSERT INTO analytics_activity_types (key, label, color, sort_order, params_schema, status, zone_rule) '
    + `VALUES (${q(def.key)}, ${q(def.label)}, ${q(def.color)}, `
    + `(SELECT COALESCE(MAX(sort_order), -1) + 1 FROM analytics_activity_types), '[]'::jsonb, 'available', ${q(def.zoneRule)}) `
    + `ON CONFLICT (key) DO UPDATE SET status = 'available', zone_rule = ${q(def.zoneRule)}`,
  );
  return async () => {
    if (!before) {
      await psql(`DELETE FROM analytics_activity_types WHERE key = ${q(def.key)}`);
      return;
    }
    const [status, zoneRule] = before.split(',');
    await psql(`UPDATE analytics_activity_types SET status = ${q(status)}, zone_rule = ${q(zoneRule)} `
      + `WHERE key = ${q(def.key)}`);
  };
}

/** The webhook receiver on the bridge (fixtures/webhook-sink). */
const SINK = container('webhook-sink');

/** Every request a webhook destination has sent the receiver, oldest first. */
export async function webhookReceived(): Promise<{ path: string; headers: Record<string, string>; body: any }[]> {
  const out = await docker(['exec', SINK, 'python3', '-c',
    "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/received').read().decode())"]);
  return JSON.parse(out.trim());
}

/** Forget what the receiver holds, so a test reads only its own requests. */
export async function clearWebhook(): Promise<void> {
  await docker(['exec', SINK, 'python3', '-c',
    "import urllib.request;urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8080/received',method='DELETE')).read()"]);
}
