"""PDF2zh CLITranslator bridge. stdout is exclusively the returned translation."""
import argparse
import json
import os
import sys
from pathlib import Path

from common import load, now, request_id, save, validate_answer

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--mode', choices=['collect', 'replay'], required=True)
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    source = sys.stdin.read()
    if not source.strip():
        return
    job = load(args.job / 'job.json')
    # PDF2zh-next 2.9.0 tests the translator with Hello before opening the document.
    # Only the first call of a verified engine run can be that probe; a later real
    # paragraph with the same text must remain in the translation queue.
    run_id = os.environ.get('PDF2ZH_ASSISTANT_RUN_ID')
    probe = os.environ.get('PDF2ZH_ASSISTANT_PROBE')
    if run_id and probe:
        first = args.job / 'bridge-calls' / (run_id + '.json')
        first.parent.mkdir(exist_ok=True)
        try:
            with first.open('x', encoding='utf-8') as handle:
                is_probe = source == probe
                json.dump({'run_id': run_id, 'source': source, 'health_check': is_probe, 'at': now()}, handle)
            if is_probe:
                sys.stdout.write(source)
                return
        except FileExistsError:
            pass
    ident = request_id(job, source)
    request_file = args.job / 'queue' / 'requests' / (ident + '.json')
    if not request_file.exists():
        save(request_file, {'id': ident, 'source': source, 'created_at': now()})
    if args.mode == 'collect':
        sys.stdout.write(source)
        return
    response_file = args.job / 'queue' / 'responses' / (ident + '.json')
    if not response_file.is_file():
        save(args.job / 'queue' / 'missing' / (ident + '.json'), {'id': ident, 'created_at': now()})
        raise RuntimeError('Missing assistant translation: ' + ident)
    answer = load(response_file)
    if answer.get('id') != ident:
        raise RuntimeError('Translation identity mismatch.')
    validate_answer(source, answer['text'], answer['reason'])
    sys.stdout.write(answer['text'])

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
