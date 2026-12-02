/**
 * whep.test.ts — reading the negotiated video codec out of a WHEP answer.
 *
 * useHls.ts uses it to say WHY a connected WebRTC session showed no picture:
 * an H.265 answer that decodes nothing is a codec problem the operator can act
 * on, not a lost signal. docs/features/live-webrtc-first-frame.md, criterion 6.
 */
import { describe, expect, it } from 'vitest';
import { negotiatedVideoCodec } from './whep';

// Shaped like a mediamtx answer: audio first, so a payload number shared with
// the audio section is a real trap, not a hypothetical one.
const answer = (video: string) => [
  'v=0',
  'o=- 0 0 IN IP4 127.0.0.1',
  's=-',
  't=0 0',
  'm=audio 9 UDP/TLS/RTP/SAVPF 96',
  'a=rtpmap:96 opus/48000/2',
  video,
  '',
].join('\r\n');

describe('the codec a WHEP answer settled on', () => {
  it('reads H.264 from the video section', () => {
    expect(negotiatedVideoCodec(answer(
      'm=video 9 UDP/TLS/RTP/SAVPF 97\r\na=mid:1\r\na=rtpmap:97 H264/90000\r\na=fmtp:97 packetization-mode=1',
    ))).toBe('H264');
  });

  it('reads H.265, whatever case the sender used', () => {
    expect(negotiatedVideoCodec(answer('m=video 9 UDP/TLS/RTP/SAVPF 98\r\na=rtpmap:98 h265/90000'))).toBe('H265');
  });

  it('takes the FIRST payload of the m-line — the one that will be sent', () => {
    expect(negotiatedVideoCodec(answer(
      'm=video 9 UDP/TLS/RTP/SAVPF 98 97\r\na=rtpmap:97 H264/90000\r\na=rtpmap:98 H265/90000',
    ))).toBe('H265');
  });

  it('does not mistake the audio rtpmap for the video one when the payload numbers collide', () => {
    expect(negotiatedVideoCodec(answer('m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000'))).toBe('VP8');
  });

  it('is null when there is no video section, or no rtpmap for its payload', () => {
    expect(negotiatedVideoCodec(answer('a=sendrecv'))).toBeNull();
    expect(negotiatedVideoCodec(answer('m=video 9 UDP/TLS/RTP/SAVPF 97\r\na=mid:1'))).toBeNull();
  });

  it('accepts bare \\n line endings', () => {
    expect(negotiatedVideoCodec('m=video 9 RTP/AVP 97\na=rtpmap:97 H264/90000\n')).toBe('H264');
  });
});
