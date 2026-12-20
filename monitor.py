#!/usr/bin/env python3
"""HVR monitor. State remains compatible with the original shell script."""
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HEARTBEAT = 'https://gist.githubusercontent.com/Dregen612/264164455a4e5fa12f3b28a43a6af69d/raw/hb.json'
PUBLIC = 'https://www.youtube.com/@HolyVoltageRadio/live'
LINK = 'https://www.youtube.com/watch?v=X0cUEL6VuTw'
TIMEOUT = 20
FUTURE_SKEW = 300


def fetch(url, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.status, response.read()


def heartbeat(now):
    try:
        status, body = fetch(HEARTBEAT + '?t=' + str(now))
        if status != 200:
            raise ValueError('HTTP error')
        value = json.loads(body)
        ts, yt = value['ts'], value['youtube']
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not (0 <= ts <= now + FUTURE_SKEW):
            raise ValueError('invalid timestamp')
        if yt not in ('live', 'notlive', 'none', 'upcoming'):
            raise ValueError('invalid youtube status')
        if yt in ('none', 'upcoming'):
            yt = 'notlive'
        age = max(0, int((now - ts) // 60))
        return yt, age
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        print('Heartbeat unavailable or invalid')
        return 'unknown', None


def public_status():
    try:
        status, body = fetch(PUBLIC, headers={'User-Agent': 'Mozilla/5.0', 'Accept-Language': 'en-US', 'Cookie': 'SOCS=CAI'})
        if status != 200:
            raise ValueError('HTTP error')
        if b'"isLive":true' in body:
            return 'live'
        if b'"isLiveContent"' in body:
            return 'notlive'
    except (OSError, ValueError):
        print('Public YouTube check unavailable')
        return 'unknown'
    print('Public YouTube response unrecognized')
    return 'unknown'


def notify(message, dry_run=False):
    if dry_run:
        print('Telegram dry-run: no delivery attempted')
        return False
    token, chat = os.environ.get('TG_TOKEN'), os.environ.get('TG_CHAT')
    if not token or not chat:
        print('Telegram delivery failed: credentials missing')
        return False
    try:
        data = urllib.parse.urlencode({'chat_id': chat, 'text': message}).encode()
        status, body = fetch('https://api.telegram.org/bot' + token + '/sendMessage', data=data)
        result = json.loads(body)
        receipt = result.get('result', {}).get('message_id')
        if status != 200 or result.get('ok') is not True or isinstance(receipt, bool) or not isinstance(receipt, int) or receipt <= 0:
            raise ValueError('invalid receipt')
        print('Telegram delivery accepted; message_id=' + str(receipt))
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        print('Telegram delivery failed')
        return False


def read_state(path):
    try:
        st, since, last = path.read_text().split()
        since, last = int(since), int(last)
        if st not in ('up', 'suspect', 'down') or since < 0 or last < 0:
            raise ValueError('invalid state')
        return st, since, last
    except FileNotFoundError:
        return 'up', 0, 0


def save_state(path, st, since, last):
    # Write beside the destination so replace is atomic on the same filesystem.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.state-', delete=False) as out:
            temporary = Path(out.name)
            out.write(f'{st} {since} {last}\n')
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def check(state_path=Path('state.txt'), now=None, dry_run=False, readings=None, prefix=''):
    now = int(time.time()) if now is None else now
    if readings is None:
        yt, age = heartbeat(now)
        pub = public_status()
    else:
        yt, age, pub = readings
    st, since, last = read_state(state_path)
    reason = ''
    if pub != 'live':
        if age is not None and age >= 20:
            reason = f"the old Mini stopped checking in {age} min ago and YouTube's public page doesn't show the stream live"
        elif age is not None and yt == 'notlive':
            reason = 'YouTube says the stream is not live'
        elif pub == 'notlive':
            reason = "YouTube's public page shows the stream not live"
    live = pub == 'live' or (yt == 'live' and age is not None and age < 20)
    if reason:
        if st == 'up':
            save_state(state_path, 'suspect', now, 0)
            print('SUSPECT (no alert yet): ' + reason)
            return True
        if last == 0 or now - last >= 3600:
            delivered = notify(prefix + f'🔴 HVR stream problem (confirmed twice): {reason}. Checked from outside your house. {LINK}', dry_run)
            if not delivered:
                save_state(state_path, 'down', since, last)
                return False
            last = now
        save_state(state_path, 'down', since, last)
        print('DOWN: ' + reason)
        return True
    if not live:
        print('UNKNOWN: no positive live evidence; state preserved')
        return False
    if st == 'down' and last:
        if not notify(prefix + f'✅ HVR stream confirmed live again. {PUBLIC}', dry_run):
            return False
    save_state(state_path, 'up', 0, 0)
    print(f'OK age={age} yt={yt} public={pub}')
    return True


def notification_test():
    # Synthetic readings and temporary state never access production state or sources.
    prefix = '[TEST — no real outage] '
    now = int(time.time())
    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory) / 'state.txt'
        bad = ('notlive', 1, 'notlive')
        good = ('live', 1, 'live')
        return (check(state, now, readings=bad, prefix=prefix)
                and check(state, now + 1, readings=bad, prefix=prefix)
                and check(state, now + 2, readings=good, prefix=prefix))


def main():
    if sys.argv[1:] == ['--notification-test']:
        return 0 if notification_test() else 1
    if sys.argv[1:] not in ([], ['--dry-run']):
        print('Usage: check.sh [--dry-run|--notification-test]', file=sys.stderr)
        return 2
    dry_run = bool(sys.argv[1:])
    try:
        success = check(dry_run=dry_run)
        if not dry_run:
            outcome = 'ok' if success else 'error'
            receipt = datetime.datetime.now(datetime.timezone.utc).date().isoformat() + ' ' + outcome + '\n'
            path = Path('last-check.txt')
            if not path.exists() or path.read_text() != receipt:
                path.write_text(receipt)
        return 0 if success else 1
    except (OSError, ValueError) as error:
        print('Monitor failed: ' + type(error).__name__)
        return 1


if __name__ == '__main__':
    sys.exit(main())
