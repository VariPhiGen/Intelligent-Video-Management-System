"""Label Studio: a rejected Quality review item, uploaded as a false-positive sample.

docs/features/qa-event-review-decision-outputs.md (D2, P1). The destination
holds its own host and token (encrypted, like every destination secret), so a
site can send false positives to a different Label Studio from the one Data
Collection exports to.

ONE TASK, ONE REQUEST. The task is imported as JSON with the frame inline as a
data URI, so the image and what VMS knows about it (camera, label, box,
reviewer's reason) arrive together or not at all. The two-step alternative —
upload the file, then patch the task's data — leaves a task with no context
behind when the second step fails.

The box goes in the task's data, not as a prediction: a prediction must name
the project's own control tags (`from_name`/`to_name`), which VMS cannot know,
and a mismatch makes Label Studio refuse the whole import.

AUTH. What Label Studio calls an "access token" is, on current versions, a
refresh token; older servers take `Token <key>`. Same order as
services/labelstudio_client.py: Bearer as given, then mint an access JWT from
it, then the legacy header. Decisions are rare, so it is probed per send
rather than cached across destinations.
"""
import base64

import httpx

from ....crypto import decrypt
from .. import netguard
from .common import DeliveryError, retry_after


def _base(dest):
    return dest.config['url'].strip().rstrip('/')


def _reason(response):
    """Label Studio's own words for a refusal, short and never the request."""
    try:
        body = response.json()
    except ValueError:
        return ''
    if isinstance(body, dict):
        for key in ('detail', 'validation_errors', 'error'):
            value = body.get(key)
            if value:
                return str(value)[:200]
    return ''


def _raise_for(response, what):
    code = response.status_code
    if 200 <= code < 300:
        return
    why = _reason(response)
    if code == 401:
        raise DeliveryError('Label Studio rejected the token' + (f': {why}' if why else ''), permanent=True)
    if code == 404:
        raise DeliveryError(f'Label Studio has no {what}' + (f': {why}' if why else ''), permanent=True)
    raise DeliveryError(f'Label Studio returned HTTP {code}' + (f': {why}' if why else ''),
                        permanent=not (code in (408, 429) or code >= 500),
                        retry_after=retry_after(response.headers.get('Retry-After')))


async def _headers(client, dest):
    """A working Authorization header, or a permanent failure saying the token is wrong."""
    key = decrypt(dest.secret_enc) if dest.secret_enc else None
    if not key:
        raise DeliveryError('Label Studio token unavailable', permanent=True)
    base = _base(dest)

    async def works(headers):
        response = await client.get(f'{base}/api/projects', params={'page_size': 1}, headers=headers)
        if response.status_code >= 500:
            _raise_for(response, 'projects endpoint')
        return response.status_code == 200

    if await works({'Authorization': f'Bearer {key}'}):
        return {'Authorization': f'Bearer {key}'}
    response = await client.post(f'{base}/api/token/refresh', json={'refresh': key})
    if response.status_code == 200:
        try:
            access = response.json().get('access')
        except ValueError:
            access = None
        if access and await works({'Authorization': f'Bearer {access}'}):
            return {'Authorization': f'Bearer {access}'}
    if await works({'Authorization': f'Token {key}'}):
        return {'Authorization': f'Token {key}'}
    raise DeliveryError('Label Studio rejected the token', permanent=True)


def task_for(envelope, frame):
    """The task Label Studio stores: the frame and what VMS knows about it."""
    d = envelope['data']
    item = d['item']
    return {'data': {
        'image': 'data:image/jpeg;base64,' + base64.b64encode(frame).decode(),
        'verdict': 'false_positive',
        'source': 'vms_quality_review',
        'review_id': d['review_id'],
        'message_id': envelope['message_id'],
        'camera': envelope['camera']['name'],
        'camera_slug': envelope['camera']['slug'],
        'kind': item['kind'],
        'label': item['label'],
        'occurred_at': item['occurred_at'],
        'box_percent': item.get('box_percent'),
        'decided_by': d['decided_by'],
        'decided_at': d['decided_at'],
        'reason': d.get('reason'),
    }}


async def send(dest, envelope, frame=None):
    """Import one task. Returns Label Studio's task id when it says one."""
    try:
        timeout = dest.config.get('timeout_s', 20)
        async with netguard.client(timeout=timeout) as client:
            headers = await _headers(client, dest)
            if envelope.get('type') != 'quality.rejected':
                # A connection test (routers/event_integrations.py): the token
                # works; say whether the default project exists too.
                project = dest.config.get('default_project')
                if project:
                    _raise_for(await client.get(f'{_base(dest)}/api/projects/{project}', headers=headers),
                               f'project {project}')
                return 'connected'
            project = getattr(dest, 'project', None)
            if not project:
                raise DeliveryError('No Label Studio project for this label', permanent=True)
            if not frame:
                why = envelope.get('_frame_reason') or 'unavailable'
                raise DeliveryError(f'No kept frame to upload ({why})', permanent=True)
            response = await client.post(f'{_base(dest)}/api/projects/{project}/import',
                                         json=[task_for(envelope, frame)], headers=headers)
            _raise_for(response, f'project {project}')
            try:
                body = response.json()
            except ValueError:
                body = {}
            ids = body.get('task_ids') if isinstance(body, dict) else None
            return f'task {ids[0]}' if ids else f'project {project}'
    except DeliveryError:
        raise
    except ValueError:
        raise DeliveryError('Label Studio address rejected', permanent=True) from None
    except (httpx.HTTPError, TimeoutError):
        raise DeliveryError('Label Studio could not be reached') from None
    except Exception:
        raise DeliveryError('Label Studio delivery failed') from None
