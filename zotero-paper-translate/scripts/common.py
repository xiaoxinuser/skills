"""Shared, credential-free job and queue primitives."""
import configparser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
MARKERS = re.compile(r'\{v\d+\}|</?style\b[^>]*>')

def now():
    return datetime.now().astimezone().isoformat()

def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    temp.write_text(text, encoding='utf-8')
    os.replace(temp, path)

def save(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')

def sha(path):
    path = Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

def ensure_idle(root):
    if (Path(root) / 'worker.lock').exists():
        raise ValueError('A worker owns this job. Wait for it before editing or publishing.')

def invalidate(root, semantic=True, replay=True):
    root = Path(root)
    names = ['checks.json', 'completion.json', 'visual-review.json']
    if semantic:
        names.append('semantic-review.json')
    for name in names:
        (root / name).unlink(missing_ok=True)
    if replay and (root / 'replay-status.json').exists():
        state = load(root / 'replay-status.json')
        state.update(state='stale', invalidated_at=now())
        save(root / 'replay-status.json', state)

def context_digest(root):
    root = Path(root)
    return digest({name: sha(root / name) for name in
                   ('job.json', 'source.pdf', 'source-index.json', 'document-context.json', 'glossary.json')})

def material_digest(root):
    root = Path(root)
    files = {}
    for kind in ('requests', 'responses'):
        files[kind] = {p.name: sha(p) for p in sorted((root / 'queue' / kind).glob('*.json'))}
    return digest({'context': context_digest(root), 'queue': files})

def local_settings():
    path = SKILL / 'references' / 'local-settings.json'
    return load(path) if path.exists() else {}

def find_profile(explicit=None):
    candidate = explicit or os.environ.get('ZOTERO_PROFILE') or local_settings().get('zotero_profile')
    if candidate and (Path(candidate) / 'prefs.js').is_file():
        return Path(candidate).resolve()
    appdata = os.environ.get('APPDATA')
    roots = [Path(appdata) / 'Zotero' / 'Zotero'] if appdata else []
    roots += [Path.home() / '.zotero' / 'zotero']
    for root in roots:
        ini = root / 'profiles.ini'
        if not ini.exists():
            continue
        cfg = configparser.ConfigParser()
        cfg.read(ini, encoding='utf-8-sig')
        sections = [s for s in cfg if s.startswith('Profile')]
        sections.sort(key=lambda s: cfg[s].get('Default') != '1')
        for section in sections:
            relative = cfg[section].get('Path', '')
            path = root / relative if cfg[section].get('IsRelative', '1') == '1' else Path(relative)
            if (path / 'prefs.js').is_file():
                return path.resolve()
    return None

def runtime(explicit=None):
    settings = local_settings()
    candidates = [explicit, os.environ.get('PDF2ZH_NEXT_PYTHON'), settings.get('python'), sys.executable]
    for name in candidates:
        if not name or not Path(name).is_file():
            continue
        program = ('import json,importlib.metadata as m,importlib.util as u; '
                   'print(json.dumps({"pdf2zh_next":m.version("pdf2zh-next"),'
                   '"babeldoc":m.version("babeldoc"),"fitz":u.find_spec("fitz") is not None}))')
        result = subprocess.run([str(name), '-c', program], capture_output=True, text=True, encoding='utf-8',
                                timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode != 0:
            continue
        python = Path(name).resolve()
        cli = python.parent / ('Scripts/pdf2zh_next.exe' if os.name == 'nt' else 'pdf2zh_next')
        if not cli.exists():
            found = shutil.which('pdf2zh_next')
            if not found:
                continue
            cli = Path(found)
        return {'python': str(python), 'cli': str(cli), 'versions': json.loads(result.stdout)}
    raise RuntimeError('PDF2zh-next Python environment not found. Pass --python or set PDF2ZH_NEXT_PYTHON.')

def protected_paths(profile=None):
    settings = local_settings()
    server = os.environ.get('PDF2ZH_SERVER_DIR') or settings.get('pdf2zh_server_dir')
    paths = [Path(server) / 'config' / n for n in ('config.toml', 'config.json', 'venv.json')] if server else []
    if profile:
        paths.append(Path(profile) / 'prefs.js')
    config = Path.home() / '.config' / 'pdf2zh'
    paths.append(config / 'config.v3.toml')
    paths.extend(sorted((config / 'default').glob('*.toml')))
    return list(dict.fromkeys(str(p.resolve()) for p in paths))

def config_check(job):
    return [{'path': p, 'unchanged': sha(p) == digest} for p, digest in job['config_baseline'].items()]

def request_id(job, source):
    return hashlib.sha256((job['queue_context'] + '\0' + source).encode('utf-8')).hexdigest()

def requests(job_dir):
    path = Path(job_dir) / 'queue' / 'requests'
    return sorted((load(p) for p in path.glob('*.json')), key=lambda row: (row['created_at'], row['id']))

def validate_answer(source, answer, reason):
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError('Translation must be nonempty text.')
    if Counter(MARKERS.findall(source)) != Counter(MARKERS.findall(answer)):
        raise ValueError('Formula/style placeholders differ from source.')
    if '�' in answer:
        raise ValueError('Translation contains a Unicode replacement character.')
    if reason not in {'translated', 'preserved', 'mixed'}:
        raise ValueError('reason must be translated, preserved, or mixed.')
    if source.strip() == answer.strip() and reason != 'preserved':
        raise ValueError('Unchanged text requires reason: preserved and a concrete preservation note.')

def queue_audit(job_dir):
    root = Path(job_dir)
    job = load(root / 'job.json')
    rows = requests(root)
    pending, invalid, translated, preserved = [], [], 0, 0
    for row in rows:
        answer_path = root / 'queue' / 'responses' / (row['id'] + '.json')
        if not answer_path.exists():
            pending.append(row['id'])
            continue
        try:
            response = load(answer_path)
            if request_id(job, row['source']) != row['id'] or response.get('id') != row['id']:
                raise ValueError('Request identity mismatch.')
            validate_answer(row['source'], response['text'], response['reason'])
            if response['reason'] == 'preserved':
                if not isinstance(response.get('note'), str) or not response['note'].strip():
                    raise ValueError('Preservation note is required.')
                preserved += 1
            else:
                translated += 1
        except (ValueError, KeyError, TypeError) as error:
            invalid.append({'id': row['id'], 'error': str(error)})
    return {'total': len(rows), 'pending': pending, 'invalid': invalid,
            'translated': translated, 'preserved': preserved,
            'complete': bool(rows) and not pending and not invalid}
