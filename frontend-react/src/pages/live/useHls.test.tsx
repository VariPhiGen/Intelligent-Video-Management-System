/**
 * useHls.test.tsx — the expanded view's WebRTC first-frame watchdog.
 *
 * A WebRTC session that CONNECTS is not one that shows a picture: a browser can
 * accept an H.265 camera's offer and decode nothing. The expanded / PTZ view
 * then sat black forever because "connected" was its only success test, and
 * the HLS → sub-stream fallback the grid relies on never ran.
 * docs/features/live-webrtc-first-frame.md, criteria 1–5.
 *
 * hls.js and the WHEP client are replaced by controllable fakes; what is under
 * test is the decision logic in useHls, not media plumbing jsdom cannot run.
 * "A frame arrived" is modelled the way the hook reads it: videoWidth > 0.
 */
import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';

const mocks = vi.hoisted(() => ({
  players: [] as Array<{ src: string; destroyed: boolean; emit: (e: string, d: unknown) => void }>,
  sessions: [] as Array<{ close: Mock; videoCodec: string | null }>,
  hevc: false,
  codec: 'H265' as string | null,
}));

vi.mock('hls.js', () => ({
  default: class {
    static isSupported = () => true;
    static Events = { MANIFEST_PARSED: 'manifestParsed', ERROR: 'error' };
    static ErrorDetails = { MANIFEST_INCOMPATIBLE_CODECS_ERROR: 'manifestIncompatibleCodecsError' };
    src = '';
    destroyed = false;
    handlers: Record<string, (event: string, data: unknown) => void> = {};
    constructor() { mocks.players.push(this); }
    on(event: string, handler: (event: string, data: unknown) => void) { this.handlers[event] = handler; }
    emit(event: string, data: unknown) { this.handlers[event]?.(event, data); }
    loadSource(src: string) { this.src = src; }
    attachMedia() {}
    destroy() { this.destroyed = true; }
  },
}));

vi.mock('@/lib/api', () => ({
  hlsSrc: (slug: string, variant: 'main' | 'sub' = 'main') => `hls/${slug}/${variant}`,
  whepSrc: (slug: string) => `whep/${slug}`,
}));

vi.mock('@/pages/playback/hlsShared', () => ({ detectHevc: () => mocks.hevc }));

// Resolves as "connected" — the point at which the old code declared success.
vi.mock('./whep', () => ({
  attachWhep: async () => {
    const pc = new EventTarget() as EventTarget & { connectionState: string };
    pc.connectionState = 'connected';
    const session = { pc, close: vi.fn(), videoCodec: mocks.codec };
    mocks.sessions.push(session);
    return session;
  },
}));

import { useHls, WEBRTC_FIRST_FRAME_MS, type HlsFeed } from './useHls';

let feed: HlsFeed;
let video: HTMLVideoElement;

function Probe({ hasSub }: { hasSub: boolean }) {
  // The expanded view: lowLatency + preferWebRtc, main stream.
  feed = useHls('cam', 0, hasSub, false, true, true);
  return <video ref={feed.videoRef} />;
}

async function mount(hasSub: boolean) {
  const r = render(<Probe hasSub={hasSub} />);
  video = r.container.querySelector('video') as HTMLVideoElement;
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });   // attach + WHEP connect
  return r;
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const showFrame = () => Object.defineProperty(video, 'videoWidth', { configurable: true, value: 1920 });
const levels = (codec: string) => ({ levels: [{ videoCodec: codec }] });
const lastPlayer = () => mocks.players[mocks.players.length - 1];

beforeEach(() => {
  vi.useFakeTimers();
  mocks.players.length = 0;
  mocks.sessions.length = 0;
  mocks.hevc = false;
  mocks.codec = 'H265';
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('a connected WebRTC session must show a frame', () => {
  it('drops a session that connected but showed nothing, and attaches HLS on the main stream', async () => {
    await mount(true);
    expect(mocks.sessions).toHaveLength(1);
    expect(mocks.players).toHaveLength(0);

    await advance(WEBRTC_FIRST_FRAME_MS - 1);
    expect(mocks.sessions[0].close).not.toHaveBeenCalled();   // a slow keyframe is not a failure

    await advance(1);
    expect(mocks.sessions[0].close).toHaveBeenCalledTimes(1);  // released on the relay too
    expect(mocks.players).toHaveLength(1);
    expect(lastPlayer().src).toBe('hls/cam/main');
  });

  it('ends on the H.264 sub, not black, when the main is H.265 and this browser cannot decode it', async () => {
    await mount(true);
    await advance(WEBRTC_FIRST_FRAME_MS);
    act(() => lastPlayer().emit('manifestParsed', levels('hvc1.1.6.L120.90')));   // main over HLS: refused
    await advance(500);                                                            // one swap to the other stream
    expect(lastPlayer().src).toBe('hls/cam/sub');
    act(() => lastPlayer().emit('manifestParsed', levels('avc1.64001f')));

    expect(feed.variant).toBe('sub');
    expect(feed.offline).toBe(false);
    expect(feed.unsupportedCodec).toBe(false);
  });

  it('names H.265 when WebRTC was black on an H.265 answer and the main fails over HLS too, with no sub to try',
    async () => {
      mocks.hevc = true;   // MSE claims H.265, so HLS tries the main rather than refusing it from the playlist
      await mount(false);
      await advance(WEBRTC_FIRST_FRAME_MS);
      act(() => lastPlayer().emit('error', { fatal: true, details: 'bufferAppendError' }));

      expect(feed.offline).toBe(true);
      expect(feed.unsupportedCodec).toBe(true);
    });

  it('still says "Signal lost" when the black WebRTC session was H.264 — the codec is not the reason', async () => {
    mocks.codec = 'H264';
    await mount(false);
    await advance(WEBRTC_FIRST_FRAME_MS);
    act(() => lastPlayer().emit('error', { fatal: true, details: 'manifestLoadError' }));

    expect(feed.offline).toBe(true);
    expect(feed.unsupportedCodec).toBe(false);
  });

  it('keeps a session that shows a frame in time: no teardown, no HLS', async () => {
    await mount(true);
    await advance(2000);
    showFrame();
    await advance(30_000);

    expect(mocks.sessions[0].close).not.toHaveBeenCalled();
    expect(mocks.players).toHaveLength(0);
    expect(feed.offline).toBe(false);
  });

  it('does nothing after unmount: the session is closed once and no HLS is attached later', async () => {
    const r = await mount(true);
    r.unmount();
    expect(mocks.sessions[0].close).toHaveBeenCalledTimes(1);

    await advance(WEBRTC_FIRST_FRAME_MS * 3);
    expect(mocks.sessions[0].close).toHaveBeenCalledTimes(1);
    expect(mocks.players).toHaveLength(0);
  });

  it('does not fall back twice when the dropped session reports its own close', async () => {
    await mount(true);
    await advance(WEBRTC_FIRST_FRAME_MS);
    expect(mocks.players).toHaveLength(1);

    const pc = (mocks.sessions[0] as unknown as { pc: EventTarget & { connectionState: string } }).pc;
    pc.connectionState = 'closed';
    act(() => { pc.dispatchEvent(new Event('connectionstatechange')); });
    // A second fallback would re-attach within 500 ms (markOffline's swap); stay well short of the HLS path's own
    // 10 s first-picture watchdog, which is not under test here.
    await advance(2000);

    expect(mocks.players).toHaveLength(1);
    expect(feed.offline).toBe(false);
  });
});
