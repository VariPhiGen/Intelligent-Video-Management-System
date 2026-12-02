/**
 * liveConfig.ts — runtime facts about where live video is served.
 *
 * WHY A MODULE OF ITS OWN. The port arrives with /api/auth/config, which
 * auth.tsx reads before anything else. It is consumed by hlsSrc() in api.ts.
 * api.ts already imports auth.tsx (for authHeaders), so auth.tsx cannot import
 * api.ts back without an import cycle around authentication. This leaf module
 * imports nothing, so both can depend on it.
 *
 * WHY IT IS NOT A CONSTANT. The browser reaches MediaMTX's HLS server on
 * whatever HOST port the deployment publishes. That is 8988 on every appliance
 * so far, which is why it was hardcoded, and why it stays the default. A
 * stack that publishes it elsewhere (the E2E harness uses 19988, so it can run
 * beside a live VMS) says so through HLS_PUBLIC_PORT. A hardcoded number meant
 * such a stack silently played someone else's video, or none.
 */

export const DEFAULT_HLS_PORT = 8988;

let hlsPort = DEFAULT_HLS_PORT;

/** Record the port /api/auth/config reported. Anything that is not a valid
 *  TCP port (an older API that omits the field, a malformed value) keeps the
 *  default rather than producing a URL that can never connect. */
export function setHlsPort(value: unknown): void {
  const n = typeof value === 'string' ? Number(value) : value;
  hlsPort = typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= 65535
    ? n
    : DEFAULT_HLS_PORT;
}

export function getHlsPort(): number {
  return hlsPort;
}
