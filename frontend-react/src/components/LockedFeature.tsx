/**
 * LockedFeature.tsx — what a principal sees on a page their role does not grant.
 *
 * Denied features used to vanish from the rail. That was quiet, but it turned
 * "I can't do this" into "this product doesn't do this": an operator could not
 * tell a missing licence from a missing permission, and did not know whom to
 * ask. Now the entry stays in the rail with a lock, and its route renders this
 * page in place of the feature.
 *
 * The picture is a video tile under a privacy mask: the console's own way of
 * saying "this exists, and you are not cleared to see it". It is a thumbnail
 * beside the heading, not a hero: it is the least informative thing on the
 * page, and as a hero it pushed the words that help below the fold.
 *
 * The heading says "access", not "locked": "locked" read like a missing
 * licence or a fault, and the cause here is always a permission. "Locked" is
 * said once, by the lock in the rail and on the tile.
 *
 * The page does the asking for the user. The person who can grant access is
 * often not the person reading this, and "ask an administrator" left them to
 * work out what to say. So the request is written out, with the feature, the
 * account, the role and where the setting lives, and a Copy button sits beside
 * it. The text is shown, not hidden behind the button, so the user sees what
 * they would send, and can still select it by hand when copying is refused.
 * That one button is the page's only action: it changes nothing on the server.
 * There is no "Request access" that notifies anyone, because no such workflow
 * exists yet; a button that implied one would be dishonest. The rail is the
 * way on, and a reload picks up a newly granted permission.
 *
 * Rendering this INSTEAD of the page (not on top of it) matters: the page
 * would otherwise mount and fire API calls the server will refuse, and show a
 * row of 403 toasts behind the message.
 *
 * The API stays the authority. This page is presentation only; a principal who
 * edits the client still gets the server's 403.
 */
import { useEffect, useRef, useState } from 'react';
import { BRAND } from './Logo';
import { Icon, type IconName } from './Icon';

type CopyState = 'idle' | 'copied' | 'manual';

/**
 * Copy `text`, falling back for plain-HTTP appliances. navigator.clipboard
 * exists only in a secure context, and an on-prem console is often opened as
 * http://<lan-address>, where it is undefined. execCommand('copy') still works
 * there, on a selection. Returns false when neither did.
 */
async function copyText(text: string, source: HTMLElement | null): Promise<boolean> {
  try {
    if (window.isSecureContext && navigator.clipboard) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* refused: try the selection route */ }
  if (!source) return false;
  const range = document.createRange();
  range.selectNodeContents(source);
  const sel = window.getSelection();
  sel?.removeAllRanges();
  sel?.addRange(range);
  // Deprecated, but it is the only copy a non-secure context has. On failure
  // the text is left selected, so Ctrl+C finishes the job.
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  }
}

/** The message a principal sends to whoever administers the VMS. */
export function accessRequest(feature: string, roles: string[], subject?: string): string {
  const account = subject ? `I'm signed in as ${subject}` : null;
  const role = roles.length === 0 ? "I don't have a VMS role yet"
    : roles.length === 1 ? `my role is ${roles[0]}`
    : `my roles are ${roles.slice(0, -1).join(', ')} and ${roles[roles.length - 1]}`;
  const who = account ? `${account} and ${role}` : role.charAt(0).toUpperCase() + role.slice(1);
  // Says WHAT to change, not which screen: the Roles & permissions page is an
  // extension, and the open-core build (scripts/as-if-open-core.sh) has none,
  // so naming it sent an open-core admin looking for a page that is not there.
  return `Hi, could you give me access to ${feature} in ${BRAND.name}? ${who}. `
    + 'An administrator can grant it by adding the permission to my role.';
}

export function LockedFeature({ feature, icon, description, roles, subject }: {
  /** The feature's label as the rail shows it, e.g. "Smart Search". */
  feature: string;
  icon: IconName | null;
  /** One line on what the feature does, from its rail entry. */
  description?: string;
  /** Every VMS role the principal holds, by label, e.g. ["Operator"]. */
  roles: string[];
  subject?: string;
}) {
  const [copy, setCopy] = useState<CopyState>('idle');
  const msgRef = useRef<HTMLParagraphElement>(null);
  const message = accessRequest(feature, roles, subject);

  useEffect(() => {
    if (copy !== 'copied') return;
    const t = setTimeout(() => setCopy('idle'), 2000);
    return () => clearTimeout(t);
  }, [copy]);

  const why = roles.length === 0 ? <>Your account doesn't have a VMS role yet, so it can't open {feature}.</>
    : roles.length === 1 ? <>Your <strong>{roles[0]}</strong> role doesn't include it.</>
    : <>None of your roles include it.</>;

  return (
    <section className="locked-feature fade" aria-labelledby="locked-title">
      <div className="lf-head">
        <div className="lf-tile" aria-hidden="true">
          {icon && <span className="lf-ghost"><Icon name={icon} size={56} strokeWidth={1.25} /></span>}
          <span className="lf-mask" />
          <span className="lf-seal"><Icon name="lock" size={16} /></span>
        </div>
        <div className="lf-intro">
          <h2 id="locked-title">You don't have access to {feature}</h2>
          {description && <p className="lf-desc">{description}</p>}
          <p className="lf-why">{why}</p>
        </div>
      </div>

      <div className="lf-request">
        <div className="lf-request-head">
          <h3>Ask an administrator for access</h3>
          <button type="button" className={`btn btn-ghost btn-sm${copy === 'copied' ? ' lf-copied' : ''}`}
            onClick={async () => setCopy(await copyText(message, msgRef.current) ? 'copied' : 'manual')}>
            <Icon name={copy === 'copied' ? 'check' : 'copy'} size={14} />
            {copy === 'copied' ? 'Copied' : 'Copy request'}
          </button>
        </div>
        <p className="lf-message" ref={msgRef}>{message}</p>
        <p className="lf-note" role="status">
          {copy === 'manual'
            ? <>Copying is blocked in this browser. The message is selected: press <kbd>Ctrl</kbd>+<kbd>C</kbd> to copy it.</>
            : <>Once they've added it, reload this page. You don't need to sign out.</>}
        </p>
      </div>

      {(subject || roles.length > 0) && (
        <div className="lf-who">
          {subject && <span>Signed in as <strong>{subject}</strong></span>}
          {roles.length > 0 && (
            <span className="lf-who-roles">
              {roles.length === 1 ? 'Role' : 'Roles'}
              {roles.map(r => <span key={r} className="badge badge-gray">{r}</span>)}
            </span>
          )}
        </div>
      )}
    </section>
  );
}
