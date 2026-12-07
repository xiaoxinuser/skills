"""Assistant translation queue -> PDF2zh layout -> checked PDF -> background Zotero import."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import uuid
from collections import Counter
from pathlib import Path

from common import (SKILL, atomic_text, config_check, find_profile, load, local_settings,
                    now, protected_paths, queue_audit, request_id, requests, runtime, save, sha,
                    validate_answer, ensure_idle, invalidate, material_digest)
from zotero_import import ZoteroLocal
from document_review import (SourceContext, audit_pending, extract_source, preread, read_source,
                             record_audit, release_digest, semantic_signoff, semantic_state, validate_context)

def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2), flush=True)

def read_job(root):
    return load(Path(root) / 'job.json')

def pages_list(spec, count):
    if not spec:
        return list(range(count))
    selected = set()
    for token in spec.split(','):
        token = token.strip()
        if re.fullmatch(r'\d+', token):
            first = last = int(token)
        elif re.fullmatch(r'\d*-\d*', token) and token != '-':
            a, b = token.split('-')
            first, last = int(a or 1), int(b or count)
        else:
            raise ValueError('Use one-based PDF pages, for example 1,3-5.')
        if not 1 <= first <= last <= count:
            raise ValueError('Page range is outside the source PDF.')
        selected.update(range(first - 1, last))
    return sorted(selected)

def doctor(args):
    rt = runtime(args.python)
    profile = find_profile(args.profile)
    result = {'runtime': rt, 'profile': str(profile) if profile else None,
              'profile_exists': bool(profile), 'settings_file': str(SKILL / 'references/local-settings.json')}
    try:
        api = ZoteroLocal(profile, args.base_url)
        result['zotero'] = {'running': True, 'instance_id_advertised': bool(api.server_id)}
        key_file = profile / 'localAPIKeys.json' if profile else None
        keys = load(key_file).get('keys', []) if key_file and key_file.exists() else []
        result['zotero']['existing_codex_write_authorization'] = any(
            k.get('appName') == 'Codex' and k.get('remember') and k.get('key') for k in keys)
    except Exception as error:
        result['zotero'] = {'running': False, 'detail': str(error)}
    emit(result)

def search(args):
    api = ZoteroLocal(args.profile, args.base_url)
    query = __import__('urllib.parse', fromlist=['urlencode']).urlencode(
        {'q': args.query, 'qmode': 'titleCreatorYear', 'limit': args.limit})
    result = []
    for row in api.get('/api/users/0/items/top?' + query):
        data = row['data']
        if data.get('itemType') in {'attachment', 'note', 'annotation'}:
            continue
        children = api.get('/api/users/0/items/' + data['key'] + '/children')
        result.append({'key': data['key'], 'title': data.get('title'), 'DOI': data.get('DOI'),
                       'attachments': [{k: c['data'].get(k) for k in ('key', 'title', 'contentType', 'linkMode')}
                                       for c in children if c['data']['itemType'] == 'attachment']})
    emit(result)

def prepare(args):
    import fitz
    root = args.job.resolve()
    if (root / 'job.json').exists():
        raise ValueError('This job already exists. Use status to resume it, or choose another job directory.')
    rt = runtime(args.python)
    profile = find_profile(args.profile)
    parent = None
    source_key = args.source_key
    source = args.source
    if args.parent_key:
        api = ZoteroLocal(profile, args.base_url)
        data = api.get('/api/users/0/items/' + args.parent_key)['data']
        if data['itemType'] in {'attachment', 'note', 'annotation'}:
            raise ValueError('--parent-key must identify a regular paper item.')
        if args.expected_doi and data.get('DOI', '').lower() != args.expected_doi.lower():
            raise ValueError('The parent DOI does not match.')
        parent = {k: data.get(k) for k in ('key', 'title', 'DOI', 'itemType')}
        if source is None:
            attachments = [c['data'] for c in api.get('/api/users/0/items/' + args.parent_key + '/children')
                           if c['data'].get('contentType') == 'application/pdf' and not c['data'].get('deleted')]
            if source_key:
                attachments = [a for a in attachments if a['key'] == source_key]
            else:
                originals = [a for a in attachments if a.get('title', '').lower() in {'全文', 'full text', 'fulltext', 'submitted version', 'accepted version'}]
                attachments = originals or [a for a in attachments if not re.search(
                    r'codex|mono|dual|翻译|译文|中文|bilingual|translation', a.get('title', ''), re.I)]
            if len(attachments) != 1:
                raise ValueError('Original PDF is ambiguous. Specify --source-key from the search results.')
            source_key = attachments[0]['key']
            source = api.stored_file(source_key)
        elif source_key:
            meta = api.get('/api/users/0/items/' + source_key)['data']
            if meta.get('parentItem') != args.parent_key:
                raise ValueError('The source attachment belongs to another parent.')
            if sha(source) != sha(api.stored_file(source_key)):
                raise ValueError('The supplied PDF differs from the specified Zotero attachment.')
    elif not args.local_only:
        raise ValueError('Use --parent-key for Zotero return, or --local-only for PDF-only output.')
    if not source:
        raise ValueError('Supply --source or a parent with an unambiguous original attachment.')
    source = Path(source).resolve(strict=True)
    if b'%PDF-' not in source.read_bytes()[:1024]:
        raise ValueError('The source is not a PDF.')
    with fitz.open(source) as pdf:
        if pdf.needs_pass:
            raise ValueError('The PDF is encrypted and requires a password.')
        page_indices = pages_list(args.pages, len(pdf))
        page_count = len(pdf)
        if not args.ocr and sum(len(pdf[i].get_text().strip()) for i in page_indices) < 20:
            raise ValueError('The selected PDF pages contain little extractable text. Inspect scan/OCR needs first.')
    if root.exists() and any(root.iterdir()):
        raise ValueError('Choose an empty task directory to avoid mixing jobs.')
    root.mkdir(parents=True, exist_ok=True)
    copied = root / 'source.pdf'
    shutil.copy2(source, copied)
    paths = protected_paths(profile)
    context = json.dumps({'source_sha256': sha(copied), 'lang_in': args.lang_in, 'lang_out': args.lang_out,
                          'pages': page_indices, 'translation_policy': 1}, sort_keys=True)
    job = {'schema_version': 2, 'created_at': now(), 'source_original': str(source), 'source_copy': str(copied),
           'source_sha256': sha(copied), 'source_pages': page_count, 'selected_indices': page_indices,
           'pages': args.pages, 'lang_in': args.lang_in, 'lang_out': args.lang_out,
           'name': args.name or source.stem, 'ocr': args.ocr, 'parent': parent, 'source_key': source_key,
           'local_only': args.local_only, 'profile': str(profile) if profile else None,
           'base_url': args.base_url, 'runtime': rt, 'queue_context': context,
           'translation_review_policy': 'thorough-v1',
           'config_baseline': {p: sha(p) for p in paths}}
    save(root / 'job.json', job)
    save(root / 'glossary.json', {})
    for name in ('requests', 'responses', 'missing'):
        (root / 'queue' / name).mkdir(parents=True)
    extract_source(root)
    emit({'job': str(root), 'source_pages': page_count, 'selected_pages': len(page_indices),
          'parent': parent, 'state': 'prepared'})

def start(args):
    root = args.job.resolve()
    job = read_job(root)
    ensure_idle(root)
    validate_context(root)
    if args.stage == 'replay' and not queue_audit(root)['complete']:
        raise ValueError('Translation queue is incomplete. Use pending and supply first.')
    if args.stage == 'replay':
        semantic_state(root, require=True)
    run_id = uuid.uuid4().hex
    lock = root / 'worker.lock'
    with lock.open('x', encoding='utf-8') as handle:
        json.dump({'run_id': run_id, 'launcher_pid': os.getpid(), 'created_at': now()}, handle)
    cmd = [job['runtime']['python'], str(SKILL / 'scripts/run_worker.py'), '--job', str(root),
           '--stage', args.stage, '--timeout', str(args.timeout), '--run-id', run_id]
    try:
        invalidate(root, semantic=args.stage == 'collect')
        save(root / (args.stage + '-status.json'), {'state': 'launched', 'run_id': run_id, 'stage': args.stage})
        with (root / (args.stage + '-worker.log')).open('w', encoding='utf-8') as log:
            proc = subprocess.Popen(cmd, cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        save(root / (args.stage + '-process.json'), {'worker_pid': proc.pid, 'run_id': run_id, 'launched_at': now()})
    except Exception:
        if lock.exists() and load(lock).get('run_id') == run_id:
            lock.unlink()
        save(root / (args.stage + '-status.json'), {'state': 'failed', 'run_id': run_id, 'error': 'Worker launch failed.'})
        raise
    emit({'stage': args.stage, 'worker_pid': proc.pid, 'job': str(root), 'state': 'launched'})

def status(args):
    root = args.job
    job = read_job(root)
    stages = {name: load(root / (name + '-status.json')) if (root / (name + '-status.json')).exists() else None
              for name in ('collect', 'replay')}
    for value in stages.values():
        if value:
            value.pop('queue', None)
    emit({'job': str(root.resolve()), 'stages': stages, 'queue': queue_audit(root),
          'semantic_review': semantic_state(root),
          'translation_review_policy': job.get('translation_review_policy', 'legacy'),
          'configuration': config_check(job), 'has_check_report': (root / 'checks.json').exists(),
          'has_completion_receipt': (root / 'completion.json').exists()})

def pending(args):
    root = args.job
    job = read_job(root)
    source_context = SourceContext(root)
    audit = queue_audit(root)
    pending_ids = set(audit['pending']) | {r['id'] for r in audit['invalid']}
    batch, chars = [], 0
    for row in requests(root):
        if row['id'] not in pending_ids:
            continue
        entry = source_context.enrich({'id': row['id'], 'source': row['source']})
        length = len(json.dumps(entry, ensure_ascii=False))
        if batch and (chars + length > args.max_chars or len(batch) >= args.limit):
            break
        batch.append(entry)
        chars += length
    emit({'lang_in': job['lang_in'], 'lang_out': job['lang_out'], 'glossary': load(root / 'glossary.json'),
          'document_context': source_context.context,
          'translation_review_policy': job.get('translation_review_policy', 'legacy'),
          'remaining': len(pending_ids), 'characters': chars, 'requests': batch})

def supply(args):
    root = args.job
    ensure_idle(root)
    validate_context(root)
    job = read_job(root)
    known = {row['id']: row for row in requests(root)}
    answers = load(args.answers)
    if not isinstance(answers, list):
        raise ValueError('Answers must be a JSON array of {id,text,reason,note}.')
    ids = [row.get('id') for row in answers]
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate response IDs in one batch.')
    validated, reused = [], 0
    for answer in answers:
        ident = answer.get('id')
        if ident not in known:
            raise ValueError('Unknown translation request ID: ' + str(ident))
        row = known[ident]
        if request_id(job, row['source']) != ident:
            raise ValueError('Source identity mismatch.')
        text, reason = answer.get('text'), answer.get('reason', 'translated')
        validate_answer(row['source'], text, reason)
        destination = root / 'queue' / 'responses' / (ident + '.json')
        previous = load(destination) if destination.exists() else None
        note = answer.get('note', previous.get('note', '') if previous and previous.get('text') == text else '')
        if not isinstance(note, str):
            raise ValueError('Response note must be text.')
        if reason == 'preserved' and (not isinstance(note, str) or not note.strip()):
            raise ValueError('Preserved source needs an explicit reason in note.')
        if previous:
            if all(previous.get(k, '') == v for k, v in (('text', text), ('reason', reason), ('note', note))):
                reused += 1
                continue
            if not args.replace:
                raise ValueError('An answer already exists; use --replace for an intentional correction.')
            if previous.get('text') != text and not str(answer.get('note') or '').strip():
                raise ValueError('A revised translation requires an explicit correction reason in note.')
        validated.append((destination, {'id': ident, 'text': text, 'reason': reason, 'note': note, 'saved_at': now()}))
    if validated:
        invalidate(root)
    for destination, answer in validated:
        if destination.exists():
            save(root / 'revisions' / (uuid.uuid4().hex + '.json'),
                 {'revised_at': now(), 'before': load(destination), 'after': answer})
        save(destination, answer)
    emit({'saved': len(validated), 'reused': reused, 'queue': queue_audit(root)})

def current_outputs(root):
    semantic_state(root, require=True)
    state = load(root / 'replay-status.json')
    if state.get('state') != 'succeeded':
        raise ValueError('Replay must succeed before checking deliverables.')
    if state.get('input_sha256') != release_digest(root):
        raise ValueError('Replay used older inputs or reviews. Run replay again.')
    result = {}
    for kind in ('mono', 'dual'):
        paths = [Path(p) for p in state['engine_outputs'] if re.search(r'[._-]' + kind + r'\.pdf$', p)]
        if len(paths) != 1:
            raise ValueError('Expected exactly one ' + kind + ' PDF from replay.')
        result[kind] = paths[0]
    return result

def check(args):
    import fitz
    root, job = args.job, read_job(args.job)
    ensure_idle(root)
    audit = queue_audit(root)
    if not audit['complete']:
        raise ValueError('Translation queue is incomplete or invalid.')
    outputs = current_outputs(root)
    checks = {'created_at': now(), 'queue': audit, 'outputs': [], 'warnings': [], 'errors': [],
              'input_sha256': release_digest(root),
              'configuration': config_check(job), 'source_sha256': sha(job['source_copy'])}
    source = fitz.open(job['source_copy'])
    if sha(job['source_copy']) != job['source_sha256']:
        checks['errors'].append('Source copy changed.')
    qa = root / 'qa'
    qa.mkdir(exist_ok=True)
    for kind, path in outputs.items():
        pages = []
        with fitz.open(path) as doc:
            if len(doc) != len(job['selected_indices']):
                checks['errors'].append(kind + ' page count differs from selected source pages.')
            for i, page in enumerate(doc):
                text = page.get_text()
                if re.search(r'\{v\d+\}', text) or '\ufffd' in text:
                    checks['errors'].append(f'{kind} page {i+1}: unresolved placeholder or replacement character.')
                src = source[job['selected_indices'][i]] if i < len(job['selected_indices']) else None
                if src:
                    factor = 2 if kind == 'dual' else 1
                    if abs(page.rect.width - src.rect.width * factor) > 2 or abs(page.rect.height - src.rect.height) > 2:
                        checks['errors'].append(f'{kind} page {i+1}: unexpected page geometry.')
                if not text.strip() and src and src.get_text().strip():
                    checks['errors'].append(f'{kind} page {i+1}: text unexpectedly disappeared.')
                cjk = len(re.findall(r'[\u3400-\u9fff]', text))
                if kind == 'mono' and job['lang_out'].lower().startswith('zh') and not cjk and src and len(src.get_text()) > 500:
                    checks['warnings'].append(f'Page {i+1} has no Chinese text; inspect bibliography, formulas or missing translation.')
                render_path = qa / f'{kind}-page-{i+1:03}.png'
                if not args.no_render:
                    scale = min(1.5, 1800 / page.rect.width)
                    page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(render_path)
                pages.append({'page': i+1, 'cjk_characters': cjk, 'render': str(render_path) if not args.no_render else None})
            checks['outputs'].append({'kind': kind, 'path': str(path), 'sha256': sha(path), 'pages': len(doc), 'page_checks': pages})
    source.close()
    if args.regions:
        panels = load(args.regions)
        numeric = []
        with fitz.open(job['source_copy']) as src, fitz.open(outputs['mono']) as mono:
            for panel in panels:
                index = int(panel['source_page']) - 1
                output_index = job['selected_indices'].index(index)
                rect = fitz.Rect(panel['rect'])
                normalize = lambda t: Counter(re.findall(r'\d+(?:\.\d+)?', unicodedata.normalize('NFKC', t)))
                before, after = normalize(src[index].get_text(clip=rect)), normalize(mono[output_index].get_text(clip=rect))
                row = {'source_page': index+1, 'rect': panel['rect'], 'passed': before == after,
                       'missing': dict(before-after), 'added': dict(after-before)}
                numeric.append(row)
                if not row['passed']:
                    checks['errors'].append(f'Table numbers differ on source page {index+1}.')
        checks['numeric_regions'] = numeric
    if not args.no_render:
        from PIL import Image, ImageDraw
        for kind in outputs:
            pictures = [Path(row['render']) for output in checks['outputs'] if output['kind'] == kind
                        for row in output['page_checks']]
            for start in range(0, len(pictures), 4):
                sheet = Image.new('RGB', (1500, 1900), '#eeeeee')
                draw = ImageDraw.Draw(sheet)
                for k, picture in enumerate(pictures[start:start+4]):
                    with Image.open(picture) as im:
                        im.thumbnail((720, 880))
                        x, y = 15 + k % 2 * 750, 35 + k // 2 * 950
                        draw.text((x, y-22), picture.stem, fill='black')
                        sheet.paste(im, (x, y))
                sheet.save(qa / f'{kind}-contact-{start//4+1:03}.jpg', quality=90)
    checks['rendered_all_pages'] = not args.no_render
    checks['automated_checks_passed'] = not checks['errors']
    save(root / 'checks.json', checks)
    emit({k: checks[k] for k in ('automated_checks_passed', 'warnings', 'errors', 'rendered_all_pages')})
    return 0 if checks['automated_checks_passed'] else 1

def review(args):
    root = args.job
    ensure_idle(root)
    current_outputs(root)
    checks = load(root / 'checks.json')
    if checks.get('input_sha256') != release_digest(root):
        raise ValueError('QA refers to stale translation inputs. Run replay and check again.')
    if not checks['automated_checks_passed'] or not checks['rendered_all_pages']:
        raise ValueError('Pass automated checks and render all pages before visual sign-off.')
    for output in checks['outputs']:
        if sha(output['path']) != output['sha256']:
            raise ValueError('PDF changed after verification. Run check again.')
    save(root / 'visual-review.json', {'reviewed_at': now(), 'notes': args.notes,
                                      'checks_sha256': sha(root / 'checks.json'),
                                      'output_hashes': {r['kind']: r['sha256'] for r in checks['outputs']}})
    emit({'visual_review_recorded': True})

def finish(args):
    root, job = args.job, read_job(args.job)
    ensure_idle(root)
    current_outputs(root)
    checks = load(root / 'checks.json')
    review = load(root / 'visual-review.json')
    if not checks['automated_checks_passed'] or sha(root / 'checks.json') != review['checks_sha256']:
        raise ValueError('QA sign-off is missing or stale. Run check and review again.')
    if checks.get('input_sha256') != release_digest(root) or not checks['rendered_all_pages']:
        raise ValueError('QA does not cover the current reviewed inputs and rendered PDFs.')
    if not queue_audit(root)['complete']:
        raise ValueError('Translations are incomplete.')
    if job['parent'] and not job['local_only'] and not args.import_zotero:
        raise ValueError('This job requires Zotero return. Use --import-zotero after QA.')
    parent = job.get('parent')
    api = ZoteroLocal(job['profile'], job['base_url'], require_write=True) if args.import_zotero else None
    if api:
        if not parent:
            raise ValueError('No parent was bound when the job was prepared.')
        current = api.get('/api/users/0/items/' + parent['key'])['data']
        if current.get('itemType') != parent['itemType'] or current.get('deleted') or current.get('DOI', '') != (parent.get('DOI') or ''):
            raise ValueError('The bound Zotero parent changed. Verify the destination before proceeding.')
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', job['name']).strip(' .') or 'paper'
    receipt = {'completed_at': now(), 'source_sha256': job['source_sha256'], 'parent': parent,
               'selected_source_pages': [i+1 for i in job['selected_indices']], 'outputs': [], 'attachments': [],
               'translator': 'Current assistant via saved CLITranslator queue', 'ui_input_used': False,
               'visual_review': review['notes'], 'configuration': config_check(job)}
    receipt['semantic_review'] = load(root / 'semantic-review.json')
    receipt['translation_review_policy'] = job.get('translation_review_policy', 'legacy')
    receipt['preread'] = {'pages': job['source_pages'], 'context_sha256': sha(root / 'document-context.json')}
    receipt['input_sha256'] = release_digest(root)
    # Check the full set before any publication or library mutation.
    for output in checks['outputs']:
        if sha(output['path']) != output['sha256']:
            raise ValueError('PDF changed since QA. Run check again.')
        label = '中文单语版' if output['kind'] == 'mono' and job['lang_out'].lower().startswith('zh') else (
            '中英对照版' if output['kind'] == 'dual' and job['lang_out'].lower().startswith('zh') else output['kind'])
        suffix = '-选页' if len(job['selected_indices']) != job['source_pages'] else '-全文'
        target = output_dir / f'{safe_name}{suffix}-{label}.pdf'
        if target.exists() and sha(target) != output['sha256']:
            raise ValueError('A different output already exists. Choose another output directory or job name.')
        receipt['outputs'].append({'kind': output['kind'], 'path': str(target), 'sha256': output['sha256'],
                                   'pages': output['pages'], 'engine_path': output['path']})
    for entry in receipt['outputs']:
        if not Path(entry['path']).exists():
            shutil.copy2(entry['engine_path'], entry['path'])
    partial = root / 'completion-progress.json'
    save(partial, receipt)
    if api:
        for entry in receipt['outputs']:
            title = 'Codex-' + entry['kind'] + ('（选页译文）' if len(job['selected_indices']) != job['source_pages'] else '（全文译文）')
            receipt['attachments'].append(api.import_pdf(parent['key'], title, Path(entry['path'])))
            save(partial, receipt)
    receipt['completed'] = True
    receipt['original_configuration_unchanged'] = all(c['unchanged'] for c in receipt['configuration'])
    # Config drift may be the user's concurrent changes. Report it; never overwrite their settings.
    save(root / 'completion.json', receipt)
    report = output_dir / (safe_name + '-翻译验收.json')
    save(report, receipt)
    quality_report = output_dir / (safe_name + '-语义审校.json')
    save(quality_report, {'preread': load(root / 'document-context.json'),
                          'semantic_review': receipt['semantic_review'],
                          'fragment_audits': [load(p) for p in sorted((root / 'semantic/items').glob('*.json'))],
                          'revisions': [load(p) for p in sorted((root / 'revisions').glob('*.json'))]})
    emit({'completed': True, 'outputs': receipt['outputs'], 'attachments': receipt['attachments'],
          'configuration_unchanged': receipt['original_configuration_unchanged'], 'report': str(report),
          'semantic_report': str(quality_report)})

def source(args):
    job = read_job(args.job)
    pages = [i+1 for i in pages_list(args.pages, job['source_pages'])]
    emit(read_source(args.job, pages, args.render))

def reading(args):
    emit(preread(args.job, args.context))

def audit_pending_command(args):
    emit(audit_pending(args.job, args.max_chars, args.limit))

def audit(args):
    emit(record_audit(args.job, args.report))

def semantic(args):
    emit(semantic_signoff(args.job, args.report))

def main():
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('doctor', 'search', 'prepare'):
        p = sub.add_parser(name)
        p.add_argument('--python')
        p.add_argument('--profile', type=Path)
        p.add_argument('--base-url', default=local_settings().get('zotero_url', 'http://127.0.0.1:23119'))
    p = sub.choices['search']
    p.add_argument('--query', required=True)
    p.add_argument('--limit', type=int, default=12)
    p = sub.choices['prepare']
    p.add_argument('--job', type=Path, required=True)
    p.add_argument('--source', type=Path)
    p.add_argument('--parent-key')
    p.add_argument('--source-key')
    p.add_argument('--expected-doi')
    p.add_argument('--local-only', action='store_true')
    p.add_argument('--lang-in', default='en')
    p.add_argument('--lang-out', default='zh-CN')
    p.add_argument('--name')
    p.add_argument('--pages')
    p.add_argument('--ocr', action='store_true')
    for name in ('start', 'status', 'pending', 'supply', 'check', 'review', 'finish',
                 'source', 'preread', 'audit-pending', 'audit', 'semantic'):
        p = sub.add_parser(name)
        p.add_argument('--job', type=Path, required=True)
    p = sub.choices['start']
    p.add_argument('--stage', choices=['collect', 'replay'], required=True)
    p.add_argument('--timeout', type=int, default=3600)
    p = sub.choices['pending']
    p.add_argument('--max-chars', type=int, default=14000)
    p.add_argument('--limit', type=int, default=6)
    p = sub.choices['supply']
    p.add_argument('--answers', type=Path, required=True)
    p.add_argument('--replace', action='store_true')
    p = sub.choices['check']
    p.add_argument('--no-render', action='store_true')
    p.add_argument('--regions', type=Path)
    p = sub.choices['review']
    p.add_argument('--notes', required=True)
    p = sub.choices['finish']
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--import-zotero', action='store_true')
    p = sub.choices['source']
    p.add_argument('--pages', required=True, help='Physical source pages, e.g. 1-4.')
    p.add_argument('--render', action='store_true')
    sub.choices['preread'].add_argument('--context', type=Path, required=True)
    sub.choices['audit-pending'].add_argument('--max-chars', type=int, default=20000)
    sub.choices['audit-pending'].add_argument('--limit', type=int, default=4)
    for name in ('audit', 'semantic'):
        sub.choices[name].add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    function = {'preread': reading, 'audit-pending': audit_pending_command}.get(args.command)
    code = (function or globals()[args.command])(args)
    return code or 0

if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
