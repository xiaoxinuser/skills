"""Full-document reading, contextual queues, and evidence-linked semantic review.
Records are agent attestations; hashes verify versions and coverage, not comprehension.
"""
import re
import unicodedata
import uuid
from difflib import SequenceMatcher
from pathlib import Path

from common import (context_digest, digest, ensure_idle, invalidate, load, material_digest,
                    now, queue_audit, requests, save, sha)

CROSS_CHECKS = ('terminology', 'abbreviations', 'numbers_units', 'negation_conditions',
                'claims', 'captions_tables', 'coverage')

def normalize(text):
    text = re.sub(r'[{]v[0-9]+[}]|<[^>]+>', ' ', text)
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())

def nonempty(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(field + ' requires a substantive note.')

def page_set(rows, field, expected):
    if not isinstance(rows, list):
        raise ValueError(field + ' must be a list.')
    pages = [row.get('page') for row in rows]
    if any(type(p) is not int for p in pages) or len(set(pages)) != len(pages) or set(pages) != set(expected):
        raise ValueError(field + ' must cover each required physical PDF page exactly once.')
    for row in rows:
        nonempty(row.get('notes'), field + '.notes')

def extract_source(root):
    import fitz
    root = Path(root)
    job = load(root / 'job.json')
    pages, text = [], []
    with fitz.open(job['source_copy']) as pdf:
        for index, page in enumerate(pdf):
            blocks = []
            for block in page.get_text('blocks', sort=True):
                if block[6] != 0 or not block[4].strip():
                    continue
                blocks.append({'id': f'p{index+1:04}-b{len(blocks):04}',
                               'bbox': list(block[:4]), 'text': block[4].strip()})
            body = '\n\n'.join(b['text'] for b in blocks)
            pages.append({'page': index+1, 'width': page.rect.width, 'height': page.rect.height,
                          'blocks': blocks, 'text': body, 'needs_visual_read': len(body.strip()) < 80})
            text.append(f'## Physical PDF page {index+1}\n\n' + '\n\n'.join(
                f"[{b['id']}] {b['text']}" for b in blocks))
    save(root / 'source-index.json', {'source_sha256': job['source_sha256'], 'pages': pages,
                                     'note': 'Extracted block order is a reading aid; inspect multi-column and graphical pages.'})
    from common import atomic_text
    atomic_text(root / 'source-text.md', '\n\n'.join(text) + '\n')

def validate_context(root):
    root = Path(root)
    job = load(root / 'job.json')
    path = root / 'document-context.json'
    if not path.exists():
        raise ValueError('Read the whole source first, then record preread --context <json>.')
    context = load(path)
    if (sha(job['source_copy']) != job['source_sha256'] or sha(root / 'source.pdf') != job['source_sha256']
            or context.get('source_sha256') != job['source_sha256']
            or context.get('source_index_sha256') != sha(root / 'source-index.json')):
        raise ValueError('The source or its index changed after prereading. Rebuild/verify the source index and reread.')
    index = load(root / 'source-index.json')
    if index['source_sha256'] != job['source_sha256'] or len(index['pages']) != job['source_pages']:
        raise ValueError('Source index does not match this job.')
    page_set(context.get('page_notes'), 'page_notes', range(1, job['source_pages']+1))
    for field in ('title', 'research_question', 'method', 'findings'):
        nonempty(context.get(field), field)
    sections = context.get('sections')
    if not isinstance(sections, list) or not sections:
        raise ValueError('Describe the source sections and their page ranges.')
    ids, covered = [], set()
    for section in sections:
        for field in ('id', 'title', 'summary'):
            nonempty(section.get(field), 'sections.' + field)
        ids.append(section['id'])
        pages = section.get('pages', [])
        if not pages or any(type(p) is not int or not 1 <= p <= job['source_pages'] for p in pages):
            raise ValueError('Section pages must refer to physical pages of this source.')
        covered.update(pages)
    if len(set(ids)) != len(ids) or covered != set(range(1, job['source_pages']+1)):
        raise ValueError('Sections need unique IDs and must cover the whole source, including appendices/references.')
    notes = {r['page']: r for r in context['page_notes']}
    for page in index['pages']:
        if page['needs_visual_read']:
            nonempty(notes[page['page']].get('visual_notes'), 'Low-text page visual_notes')
    if not isinstance(context.get('terms', {}), dict) or not isinstance(context.get('abbreviations', {}), dict):
        raise ValueError('terms and abbreviations must be dictionaries.')
    for key, value in context.get('terms', {}).items():
        nonempty(key, 'terms key')
        nonempty(value, 'terms translation')
    glossary = load(root / 'glossary.json')
    if not isinstance(glossary, dict):
        raise ValueError('glossary.json must contain an English-to-target-language dictionary.')
    for key, value in glossary.items():
        nonempty(key, 'glossary key')
        nonempty(value, 'glossary translation')
    if not isinstance(context.get('limitations', []), list) or not isinstance(context.get('ambiguities', []), list):
        raise ValueError('limitations and ambiguities must be lists.')
    return context

def preread(root, context_file):
    root = Path(root)
    ensure_idle(root)
    job, context = load(root / 'job.json'), load(context_file)
    if not (root / 'source-index.json').exists():
        extract_source(root)
    # Validate the proposed record without replacing the existing accepted record on failure.
    proposed = dict(context, source_sha256=job['source_sha256'],
                    source_index_sha256=sha(root / 'source-index.json'), recorded_at=now())
    old = (root / 'document-context.json').read_bytes() if (root / 'document-context.json').exists() else None
    save(root / 'document-context.json', proposed)
    try:
        validate_context(root)
    except Exception:
        if old is None:
            (root / 'document-context.json').unlink()
        else:
            (root / 'document-context.json').write_bytes(old)
        raise
    save(root / 'glossary.json', proposed.get('terms', {}))
    invalidate(root)
    return {'preread_recorded': True, 'pages': job['source_pages'], 'sections': len(proposed['sections'])}

def read_source(root, pages, render=False):
    import fitz
    root = Path(root)
    if not (root / 'source-index.json').exists():
        extract_source(root)
    index = load(root / 'source-index.json')
    selected = [row.copy() for row in index['pages'] if row['page'] in pages]
    if render:
        job = load(root / 'job.json')
        with fitz.open(job['source_copy']) as pdf:
            for row in selected:
                path = root / 'source-renders' / f"page-{row['page']:03}.png"
                path.parent.mkdir(exist_ok=True)
                pdf[row['page']-1].get_pixmap(matrix=fitz.Matrix(1.4, 1.4), alpha=False).save(path)
                row['render'] = str(path)
    return {'source_sha256': index['source_sha256'], 'pages': selected,
            'next_step': 'Actually read every page and relevant figures, then record preread. Extraction is not reading.'}

class SourceContext:
    def __init__(self, root):
        self.root = Path(root)
        self.context = validate_context(root)
        self.job = load(self.root / 'job.json')
        self.pages = load(self.root / 'source-index.json')['pages']
        self.normal_pages = {p['page']: normalize(p['text']) for p in self.pages}

    def locate(self, source):
        needle = normalize(source)
        if not needle:
            return []
        # Short table cells cannot be located by arbitrary substrings: '1' occurs
        # on almost every page, and 'Shape' is different from 'shape' in a title.
        # Formula substitution hides the numerical value, so leave that location
        # for visual confirmation rather than manufacture exact matches.
        if re.search(r'[{]v[0-9]+[}]', source) and len(needle) < 20:
            return []
        short = len(needle) < 60
        exact = []
        for page in self.pages:
            if page['page']-1 not in self.job['selected_indices']:
                continue
            if short:
                match = any(unicodedata.normalize('NFKC', line).strip() ==
                            unicodedata.normalize('NFKC', source).strip()
                            for block in page['blocks'] for line in block['text'].splitlines())
            else:
                match = needle in self.normal_pages[page['page']]
            if match:
                exact.append({'page': page['page'], 'match': 'exact_text', 'score': 1.0})
        if exact:
            return exact
        candidates, exact = [], []
        for page in self.pages:
            if page['page']-1 not in self.job['selected_indices']:
                continue
            normalized = self.normal_pages[page['page']]
            if not short and needle in normalized:
                exact.append({'page': page['page'], 'match': 'exact_text', 'score': 1.0})
                continue
            best, block_id = 0, None
            for block in page['blocks']:
                other = normalize(block['text'])
                if not other:
                    continue
                match = SequenceMatcher(None, needle, other, autojunk=False).find_longest_match()
                score = match.size / min(len(needle), len(other))
                score *= min(1, min(len(needle), len(other)) / 40)
                if score > best:
                    best, block_id = score, block['id']
            if best >= .45:
                candidates.append({'page': page['page'], 'block_id': block_id,
                                   'match': 'candidate_verify_against_pdf', 'score': round(best, 3)})
        return exact or sorted(candidates, key=lambda r: -r['score'])[:3]

    def enrich(self, row):
        locations = self.locate(row['source'])
        found_pages = {r['page'] for r in locations}
        sections = [s for s in self.context['sections'] if found_pages.intersection(s['pages'])]
        excerpts = []
        for location in locations[:4]:
            page = self.pages[location['page']-1]
            blocks = page['blocks']
            needle = normalize(row['source'])
            best = max(range(len(blocks)), key=lambda i: SequenceMatcher(
                None, needle[:3000], normalize(blocks[i]['text'])[:3000], autojunk=False).ratio()) if blocks else 0
            excerpts.append({'page': page['page'], 'blocks': blocks[max(0,best-1):best+2]})
        return dict(row, locations=locations, sections=sections, source_neighbors=excerpts,
                    location_warning='Candidates and repeated text need source verification; evidence records confirm actual occurrences.')

def item_status(root, ident, context_sha=None):
    root = Path(root)
    path = root / 'semantic' / 'items' / (ident + '.json')
    if not path.exists():
        return False
    record = load(path)
    return (record.get('context_sha256') == (context_sha or context_digest(root))
            and record.get('request_sha256') == sha(root / 'queue/requests' / (ident + '.json'))
            and record.get('response_sha256') == sha(root / 'queue/responses' / (ident + '.json'))
            and record.get('verdict') in {'pass', 'corrected', 'preserved'})

def audit_pending(root, max_chars=20000, limit=4):
    root = Path(root)
    source = SourceContext(root)
    batch, size, remaining = [], 0, 0
    context_sha = context_digest(root)
    full = False
    for row in requests(root):
        response_path = root / 'queue/responses' / (row['id'] + '.json')
        if not response_path.exists() or item_status(root, row['id'], context_sha):
            continue
        remaining += 1
        if full or len(batch) >= limit:
            continue
        entry = source.enrich(row)
        entry.update(response=load(response_path), response_sha256=sha(response_path))
        length = len(str(entry))
        if len(batch) < limit and (not batch or size + length <= max_chars):
            batch.append(entry)
            size += length
        else:
            full = True
    return {'context': source.context, 'glossary': load(root / 'glossary.json'),
            'remaining': remaining, 'items': batch, 'next_step': 'Review source and translation; supply corrections before recording audit.'}

def record_audit(root, report_file):
    root = Path(root)
    ensure_idle(root)
    source = SourceContext(root)
    rows = {r['id']: r for r in requests(root)}
    report = load(report_file)
    items = report.get('items')
    if not isinstance(items, list) or not items or len({r.get('id') for r in items}) != len(items):
        raise ValueError('Audit report needs nonempty items with unique request IDs.')
    validated = []
    for record in items:
        ident = record.get('id')
        if ident not in rows:
            raise ValueError('Unknown audit request ID.')
        response_path = root / 'queue/responses' / (ident + '.json')
        if not sha(response_path) or record.get('response_sha256') != sha(response_path):
            raise ValueError('Audit refers to an absent or stale response. Read audit-pending again.')
        if record.get('verdict') not in {'pass', 'corrected', 'preserved', 'unresolved'}:
            raise ValueError('Audit verdict must be pass, corrected, preserved, or unresolved.')
        nonempty(record.get('notes'), 'audit notes')
        evidence = record.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            raise ValueError('Each audited fragment requires source-page evidence.')
        evidence_pages = set()
        for item in evidence:
            page = item.get('page')
            if type(page) is not int or page-1 not in source.job['selected_indices']:
                raise ValueError('Audit evidence must refer to a translated physical source page.')
            evidence_pages.add(page)
            nonempty(item.get('notes'), 'evidence.notes')
            quote = item.get('quote')
            if quote:
                if not normalize(quote) or normalize(quote) not in source.normal_pages[page]:
                    raise ValueError('Evidence quote does not occur on the cited source page.')
            else:
                nonempty(item.get('visual_notes'), 'Visual source evidence')
        exact_pages = {r['page'] for r in source.locate(rows[ident]['source']) if r['match'] == 'exact_text'}
        if record.get('verdict') != 'unresolved' and not exact_pages.issubset(evidence_pages):
            raise ValueError('The same source text appears on multiple pages; check every occurrence, or mark unresolved.')
        validated.append(dict(record, request_sha256=sha(root / 'queue/requests' / (ident + '.json')),
                              context_sha256=context_digest(root), recorded_at=now()))
    invalidate(root)
    for record in validated:
        save(root / 'semantic/items' / (record['id'] + '.json'), record)
    save(root / 'semantic/history' / (uuid.uuid4().hex + '.json'), {'recorded_at': now(), 'items': validated})
    return {'audited': len(validated), 'unresolved': sum(r['verdict']=='unresolved' for r in validated)}

def items_digest(root):
    return digest({p.name: sha(p) for p in sorted((Path(root) / 'semantic/items').glob('*.json'))})

def validate_review_passes(job, report):
    # Older receipts remain valid; new jobs explicitly bind the deeper review policy.
    if job.get('translation_review_policy') != 'thorough-v1':
        return
    passes = report.get('review_passes')
    required = {'source_accuracy', 'target_readability'}
    if (not isinstance(passes, list) or len(passes) != 2
            or any(not isinstance(row, dict) for row in passes)
            or {row.get('kind') for row in passes} != required):
        raise ValueError('Thorough translation requires source_accuracy and target_readability full-document review passes.')
    selected = {i+1 for i in job['selected_indices']}
    for review in passes:
        field = 'review_passes.' + review['kind']
        nonempty(review.get('notes'), field + '.notes')
        page_set(review.get('page_checks'), field + '.page_checks', selected)

def semantic_state(root, require=False):
    root = Path(root)
    errors = []
    try:
        validate_context(root)
    except (ValueError, KeyError, FileNotFoundError) as error:
        errors.append(str(error))
    audit = queue_audit(root)
    if not audit['complete']:
        errors.append('Translation queue is incomplete or invalid.')
    context_sha = context_digest(root)
    unreviewed = [r['id'] for r in requests(root) if not item_status(root, r['id'], context_sha)]
    if unreviewed:
        errors.append(f'{len(unreviewed)} fragments need current semantic audits.')
    path = root / 'semantic-review.json'
    if not path.exists():
        errors.append('Whole-document semantic sign-off is missing.')
    else:
        review = load(path)
        if review.get('input_sha256') != material_digest(root) or review.get('items_sha256') != items_digest(root):
            errors.append('Whole-document semantic sign-off is stale.')
        try:
            validate_review_passes(load(root / 'job.json'), review)
        except (ValueError, KeyError, TypeError) as error:
            errors.append(str(error))
    result = {'complete': not errors, 'unreviewed': unreviewed, 'errors': errors}
    if require and errors:
        raise ValueError(' '.join(errors))
    return result

def semantic_signoff(root, report_file):
    root = Path(root)
    ensure_idle(root)
    context = validate_context(root)
    job = load(root / 'job.json')
    audit = queue_audit(root)
    context_sha = context_digest(root)
    if not audit['complete'] or any(not item_status(root, r['id'], context_sha) for r in requests(root)):
        raise ValueError('Translate and audit every current fragment before the whole-document sign-off.')
    report = load(report_file)
    validate_review_passes(job, report)
    selected = {i+1 for i in job['selected_indices']}
    page_set(report.get('page_checks'), 'page_checks', selected)
    expected_sections = {s['id'] for s in context['sections'] if selected.intersection(s['pages'])}
    checked_sections = report.get('sections', [])
    if (len(checked_sections) != len(expected_sections)
            or {s.get('id') for s in checked_sections} != expected_sections):
        raise ValueError('Whole-document review must cover every translated source section.')
    for section in checked_sections:
        nonempty(section.get('notes'), 'section review notes')
    for field in CROSS_CHECKS:
        nonempty(report.get('cross_checks', {}).get(field), 'cross_checks.' + field)
    nonempty(report.get('notes'), 'whole-document review notes')
    for issue in report.get('issues', []):
        if issue.get('status') not in {'resolved', 'accepted_limitation'}:
            raise ValueError('Resolve open translation issues before sign-off.')
        nonempty(issue.get('notes'), 'issue notes')
        if issue['status'] == 'accepted_limitation' and issue.get('severity') in {'critical', 'major'}:
            raise ValueError('Critical/major translation errors cannot be accepted as limitations.')
    invalidate(root, semantic=False)
    record = dict(report, recorded_at=now(), input_sha256=material_digest(root),
                  items_sha256=items_digest(root), source_sha256=job['source_sha256'])
    save(root / 'semantic-review.json', record)
    save(root / 'semantic/history' / (uuid.uuid4().hex + '-whole.json'), record)
    return {'semantic_review_recorded': True, 'fragments': audit['total'], 'pages': len(selected)}

def release_digest(root):
    return digest({'material': material_digest(root), 'review': sha(Path(root) / 'semantic-review.json'),
                   'items': items_digest(root)})
