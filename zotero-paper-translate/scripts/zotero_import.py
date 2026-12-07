"""Attach translated PDFs through Zotero's authorized local API, without UI input.
Uses only Python's standard library and an existing persistent Codex authorization.
Does not request new access, alter preferences, or open a PDF reader.
"""
import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from common import find_profile

ALPHABET = '23456789ABCDEFGHIJKLMNPQRSTUVWXYZ'

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class ZoteroLocal:
    def __init__(self, profile=None, base_url='http://127.0.0.1:23119', require_write=False):
        profile = find_profile(profile)
        self.profile = profile
        self.base = base_url.rstrip('/')
        parsed = urllib.parse.urlparse(self.base)
        if parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}:
            raise ValueError('A localhost Zotero URL is required.')
        self.origin = parsed.netloc
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.server_id = None
        self.api_key = None
        _, headers, _ = self.request('GET', '/api/')
        self.server_id = headers.get('Zotero-Server-ID')
        if not self.server_id:
            raise RuntimeError('This Zotero does not advertise the authorized local write API.')
        self.authorization_hash = None
        if not require_write:
            return
        if not profile:
            raise RuntimeError('No Zotero profile found. Pass --profile.')
        key_file = profile / 'localAPIKeys.json'
        if not key_file.is_file():
            raise RuntimeError('No existing local write authorization. No access settings were changed.')
        self.authorization_hash = hashlib.sha256(key_file.read_bytes()).hexdigest()
        keys = json.loads(key_file.read_text(encoding='utf-8-sig')).get('keys', [])
        existing = [k for k in keys if k.get('appName') == 'Codex' and k.get('remember') is True and k.get('key')]
        if not existing:
            raise RuntimeError('An existing persistent Codex authorization is required; no access was changed.')
        self.api_key = existing[-1]['key']

    def request(self, method, path, body=None, content_type=None, extra_headers=None):
        if path.startswith('http:'):
            parsed = urllib.parse.urlparse(path)
            if parsed.netloc != self.origin or not parsed.path.startswith('/api/local/uploads/'):
                raise RuntimeError('Zotero returned an unexpected upload destination.')
            url = path
        else:
            if not path.startswith('/api/'):
                raise ValueError('Only Zotero local API routes are supported.')
            url = self.base + path
        headers = {'Zotero-API-Version': '3'}
        if self.server_id:
            headers['Zotero-Server-ID'] = self.server_id
        if method != 'GET':
            headers['Zotero-API-Key'] = self.api_key
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            content_type = 'application/json'
        if content_type:
            headers['Content-Type'] = content_type
        headers.update(extra_headers or {})
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=45) as response:
                raw = response.read()
                text = raw.decode('utf-8')
                result = json.loads(text) if 'json' in response.headers.get('Content-Type', '') and text else text
                return response.status, response.headers, result
        except urllib.error.HTTPError as error:
            message = error.read().decode('utf-8', errors='replace')
            raise RuntimeError(f'Zotero local API HTTP {error.code}: {message}') from None

    def get(self, path):
        return self.request('GET', path)[2]

    def get_or_none(self, path):
        try:
            return self.get(path)
        except RuntimeError as error:
            if str(error).startswith('Zotero local API HTTP 404:'):
                return None
            raise

    def stored_file(self, key):
        url = self.get(f'/api/users/0/items/{key}/file/view/url')
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != 'file' or parsed.netloc not in {'', 'localhost'}:
            raise RuntimeError('Expected a local file URL for the stored attachment.')
        return Path(urllib.request.url2pathname(parsed.path))

    def import_pdf(self, parent_key, title, source, dry_run=False):
        source = source.resolve(strict=True)
        data = source.read_bytes()
        if b'%PDF-' not in data[:1024]:
            raise ValueError(f'Not a PDF: {source}')
        sha256 = hashlib.sha256(data).hexdigest()
        # Reuse matching content even when an earlier run used a different title.
        for child in self.get(f'/api/users/0/items/{parent_key}/children'):
            meta = child['data']
            if meta.get('itemType') != 'attachment' or meta.get('linkMode') != 'imported_file' or meta.get('deleted'):
                continue
            if meta.get('contentType') != 'application/pdf':
                continue
            candidate = self.stored_file(meta['key'])
            if candidate.is_file() and candidate.stat().st_size == len(data) and hashlib.sha256(candidate.read_bytes()).hexdigest() == sha256:
                return {'action': 'reused_existing', 'key': meta['key'], 'title': meta['title'],
                        'requested_title': title, 'parentItem': parent_key, 'linkMode': 'imported_file',
                        'source': str(source), 'stored_path': str(candidate), 'bytes': len(data),
                        'sha256': sha256, 'verified': True}
        if dry_run:
            return {'action': 'would_create', 'title': title, 'parentItem': parent_key,
                    'source': str(source), 'bytes': len(data), 'sha256': sha256, 'verified': False}
        if not self.api_key:
            raise RuntimeError('An authorized write connection is required.')
        identity = '|'.join((self.server_id, parent_key, title, sha256))
        digest = hashlib.sha256(identity.encode('utf-8')).digest()
        key = ''.join(ALPHABET[b % len(ALPHABET)] for b in digest[:8])
        path = f'/api/users/0/items/{key}'
        item = self.get_or_none(path)
        created_now = item is None
        if item is None:
            metadata = {
                'key': key, 'version': 0, 'itemType': 'attachment',
                'parentItem': parent_key, 'linkMode': 'imported_file',
                'title': title, 'contentType': 'application/pdf', 'filename': source.name,
            }
            _, _, result = self.request('POST', '/api/users/0/items', [metadata])
            if result.get('failed'):
                raise RuntimeError('Attachment metadata could not be created: ' + json.dumps(result['failed']))
            item = self.get(path)
        metadata = item['data']
        if metadata.get('deleted'):
            raise RuntimeError('The matching attachment is in trash; do not restore it silently.')
        if metadata.get('parentItem') != parent_key or metadata.get('title') != title or metadata.get('linkMode') != 'imported_file':
            raise RuntimeError('Attachment identity conflicts with an existing item; nothing was overwritten.')
        stored = self.stored_file(key)
        if stored.exists():
            if hashlib.sha256(stored.read_bytes()).hexdigest() != sha256:
                raise RuntimeError('The existing attachment has different contents; nothing was overwritten.')
            action = 'reused_existing'
        else:
            file_api = path + '/file'
            condition = {'If-None-Match': '*'}
            fields = {
                'md5': hashlib.md5(data).hexdigest(), 'filename': source.name,
                'filesize': len(data), 'mtime': int(source.stat().st_mtime * 1000),
                'contentType': 'application/pdf',
            }
            body = urllib.parse.urlencode(fields).encode('ascii')
            _, _, upload = self.request('POST', file_api, body, 'application/x-www-form-urlencoded', condition)
            if not upload.get('exists'):
                status, _, _ = self.request('POST', upload['url'], data, upload.get('contentType', 'application/pdf'))
                if status != 201:
                    raise RuntimeError('Zotero did not accept the file bytes.')
                register = urllib.parse.urlencode({'upload': upload['uploadKey']}).encode('ascii')
                status, _, _ = self.request('POST', file_api, register, 'application/x-www-form-urlencoded', condition)
                if status != 204:
                    raise RuntimeError('Zotero did not register the uploaded PDF.')
            stored = self.stored_file(key)
            action = 'created' if created_now else 'resumed_upload'
        if not stored.is_file() or hashlib.sha256(stored.read_bytes()).hexdigest() != sha256:
            raise RuntimeError('The stored PDF did not pass verification.')
        current = self.get(path)['data']
        if current.get('parentItem') != parent_key or current.get('contentType') != 'application/pdf':
            raise RuntimeError('Zotero attachment metadata did not pass verification.')
        return {
            'action': action, 'key': key, 'title': title, 'parentItem': parent_key,
            'linkMode': current['linkMode'], 'source': str(source), 'stored_path': str(stored),
            'bytes': len(data), 'sha256': sha256, 'verified': True,
        }

def main():
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--base-url', default='http://127.0.0.1:23119')
    parser.add_argument('--parent-key', required=True)
    parser.add_argument('--expected-doi')
    parser.add_argument('--entry', nargs=2, action='append', metavar=('TITLE', 'PDF'), required=True)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    started = time.monotonic()
    api = ZoteroLocal(args.profile, args.base_url, require_write=not args.dry_run)
    parent = api.get(f'/api/users/0/items/{args.parent_key}')['data']
    if parent['itemType'] in {'attachment', 'note', 'annotation'}:
        raise ValueError('The parent must be a regular Zotero item.')
    if args.expected_doi and parent.get('DOI', '').lower() != args.expected_doi.lower():
        raise ValueError('The parent DOI does not match the requested paper.')
    results = []
    for title, filename in args.entry:
        result = api.import_pdf(args.parent_key, title, Path(filename), dry_run=args.dry_run)
        results.append(result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    key_file = api.profile / 'localAPIKeys.json' if api.profile else None
    result = {
        'completed_at': datetime.now(timezone.utc).astimezone().isoformat(),
        'method': 'Zotero authorized localhost API: attachment metadata + file upload + registration',
        'parent_key': args.parent_key, 'parent_title': parent['title'],
        'ui_input_used': False, 'reader_opened': False,
        'dry_run': args.dry_run,
        'existing_codex_authorization_unchanged': (
            hashlib.sha256(key_file.read_bytes()).hexdigest() == api.authorization_hash
            if api.authorization_hash else None),
        'elapsed_seconds': round(time.monotonic() - started, 3), 'attachments': results,
    }
    if args.report:
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'completed': True, 'elapsed_seconds': result['elapsed_seconds'], 'attachments': len(results)}, ensure_ascii=False))

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
