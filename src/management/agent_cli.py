"""Standard-library-only Agent client: python -m src.management.agent_cli --help."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, urlsplit


def redact(message, token=''):
    """Redact credentials and private endpoints from CLI diagnostics."""
    if token:
        message = message.replace(token, '[redacted]')
    message = re.sub(r'(?i)\b[a-z][a-z0-9+.-]*://[^\s<>"\']+', '[redacted URL]', message)
    message = re.sub(r'(?i)\b(?:authorization|proxy-authorization|cookie|set-cookie|token|password|api[_-]?key|secret)'
                     r'\b["\']?\s*[:=][^\n]*', '[redacted credential]', message)
    return re.sub(r'(?i)\b(?:rst_|rss_)[A-Za-z0-9_-]+|\b\d{1,20}:[A-Za-z0-9_-]{20,}|'
                  r'\b(?:Bearer|Basic)\s+[A-Za-z0-9_=+/-]+', '[redacted]', message)


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse may echo unrecognized arguments or invalid choices.
        super().error(redact(message))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def credential(args, parser):
    if args.token_file and not callable(getattr(os, 'getuid', None)):
        parser.error('--token-file requires POSIX ownership checks; use RSSTT_TOKEN or --token-stdin on this platform')
    try:
        if args.token_file:
            with args.token_file.open(encoding='utf-8') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
                    parser.error('token file must be owned by current user with mode 0600')
                token = stream.read().strip()
        else:
            token = sys.stdin.read().strip() if args.token_stdin else os.environ.get('RSSTT_TOKEN', '')
    except (OSError, UnicodeError):
        parser.error('cannot read credentials')
    if not re.fullmatch(r'rst_[a-zA-Z0-9_-]+', token):
        parser.error('provide an integration token through RSSTT_TOKEN, --token-file or --token-stdin')
    return token


def confirmations(method, path, data):
    flags = []
    changes = data.get('changes')
    if (method == 'DELETE' or data.get('action') == 'delete' or data.get('mode') == 'replace'
            or isinstance(changes, dict) and changes.get('remove_recipients')):
        flags.append('--confirm-delete')
    if (path in ('/api/system/restart', '/api/backups/export', '/api/notifications/test',
                 '/api/subscriptions/fetch-now/batch')
            or path.endswith(('/fetch-now', '/role', '/leave')) or path.startswith('/api/guard/runs/')):
        flags.append('--confirm-risk')
    return flags


def preview(data):
    """Only show recognized operations, numeric IDs and counts. Even arbitrary JSON keys can be secrets."""
    safe = {}
    for key, choices in (
        ('action', ('pause', 'resume', 'delete', 'interval', 'settings', 'release', 'ignore', 'replay')),
        ('mode', ('append', 'replace', 'updates', 'test_latest', 'inherit', 'custom', 'off')),
        ('role', ('banned',)),
    ):
        if data.get(key) in choices:
            safe[key] = data[key]
    for key in ('state', 'interval', 'target', 'sub', 'post'):
        if key in data and re.fullmatch(r'-?[0-9]{1,20}', str(data[key])):
            safe[key] = data[key]
    for key in ('urls', 'ids', 'targets', 'add_recipients', 'remove_recipients'):
        if isinstance(data.get(key), list):
            safe[key] = {'count': len(data[key])}
    if isinstance(data.get('changes'), dict):
        safe['changes'] = preview(data['changes'])
    if len(data) > len(safe):
        safe['redacted_fields'] = len(data) - len(safe)
    return safe


def http_error(error, token, data=None, query=''):
    """Keep structured API errors. Never echo a proxy error page, query string or credential."""
    result = {'status': error.code, 'code': 'HTTP_ERROR', 'error': 'Request failed'}
    try:
        payload = json.loads(error.read(16384))
    except (OSError, ValueError, http.client.HTTPException):
        payload = None
    if isinstance(payload, dict):
        code = payload.get('code')
        if isinstance(code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{1,79}', code):
            result['code'] = code
        permission = payload.get('required_permission')
        if isinstance(permission, str) and re.fullmatch(r'[a-z]{1,30}:[a-z_]{1,30}', permission):
            result['required_permission'] = permission
        message = payload.get('error')
        if isinstance(message, str):
            # Body values are not suitable diagnostics, particularly notification channel headers.
            # Redact reflected values before showing the server's human-readable message.
            pending = [data, *(value for _, value in parse_qsl(query))]
            strings = {query} if query else set()
            while pending:
                value = pending.pop()
                if isinstance(value, dict):
                    pending.extend(value.values())
                elif isinstance(value, list):
                    pending.extend(value)
                elif isinstance(value, str) and value:
                    strings.add(value)
            message = message[:4096]
            for value in sorted(strings, key=len, reverse=True):
                message = message.replace(value, '[redacted]')
            result['error'] = redact(message, token)
    if error.code == 403:
        result['hint'] = 'Check --permissions for granted capabilities and scope, and --openapi for operation requirements.'
    elif error.code == 401:
        result['hint'] = 'Check whether the token is enabled, unexpired and still valid after rotation.'
    print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
    return 1


def main(argv=None):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--url', default=os.environ.get('RSSTT_URL'), help='HTTP(S) origin, defaults to RSSTT_URL')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--token-file', type=Path, help='Private file owned by you, mode 0600 (otherwise use RSSTT_TOKEN)')
    source.add_argument('--token-stdin', action='store_true')
    parser.add_argument('--method', choices=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'], default='GET')
    parser.add_argument('--data', type=Path, help='JSON request body file; keep private data mode 0600')
    parser.add_argument('--apply', action='store_true', help='Execute a write; otherwise only print a redacted local plan')
    parser.add_argument('--confirm-delete', action='store_true', help='Confirm deletion, recipient replacement or removal')
    parser.add_argument('--confirm-risk', action='store_true', help='Confirm delivery, guard review, blocking, leaving, restart or backup export')
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--permissions', dest='discovery', action='store_const', const='/api/session',
                           help='Show the current token’s capabilities, scopes and expiry')
    operation.add_argument('--openapi', dest='discovery', action='store_const', const='/api/openapi.json',
                           help='Show operation requirements for this API version')
    operation.add_argument('path', nargs='?', help='API path, e.g. /api/subscriptions?target=-1001')
    args = parser.parse_args(argv)
    if args.discovery and (args.method != 'GET' or args.data):
        parser.error('--permissions and --openapi only support GET without --data')
    target = args.discovery or args.path
    try:
        parsed = urlsplit(args.url or '')
        _ = parsed.port
    except ValueError:
        parser.error('--url must be an HTTP(S) origin')
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        parser.error('--url must be an HTTP(S) origin')
    if parsed.scheme != 'https' and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
        parser.error('Remote credentials require HTTPS')
    path = target.partition('?')[0]
    # Validate the same canonical path used by the confirmation checks. Query values can still be URL encoded.
    if (not re.fullmatch(r'/api/(?:openapi\.json|[A-Za-z0-9-]+(?:/[A-Za-z0-9-]+)*)', path)
            or '#' in target or '\\' in target or any(ord(c) <= 32 or ord(c) == 127 for c in target)):
        parser.error('use a canonical /api/ path and URL-encode query values')
    data = None
    if args.data:
        try:
            data = json.loads(args.data.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            parser.error('--data must name a readable UTF-8 JSON file')
        if not isinstance(data, dict):
            parser.error('--data must contain a JSON object')
    if args.method != 'GET':
        flags = confirmations(args.method, path, data or {})
        if not args.apply:
            plan = {'dry_run': True, 'validation': 'local_plan_only', 'method': args.method, 'path': path,
                    'body': preview(data) if data is not None else None, 'requires': ['--apply', *flags]}
            print(json.dumps(plan, ensure_ascii=False))
            return 0
        if '--confirm-delete' in flags and not args.confirm_delete:
            parser.error('deletion or recipient replacement/removal requires --confirm-delete together with --apply')
        if '--confirm-risk' in flags and not args.confirm_risk:
            parser.error('this operation requires --confirm-risk together with --apply')
    token = credential(args, parser)
    request = urllib.request.Request(args.url.rstrip('/') + target, method=args.method,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=30) as response:
            print(response.read().decode().replace(token, '[redacted]'))
        return 0
    except urllib.error.HTTPError as error:
        return http_error(error, token, data, target.partition('?')[2])
    except (OSError, ValueError, http.client.HTTPException):
        print(json.dumps({'error': 'Connection failed', 'code': 'CONNECTION_FAILED'}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
