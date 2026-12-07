"""One hidden, bounded PDF2zh run. It never calls a remote translation service."""
import argparse
import json
import importlib.util
import os
import shlex
import subprocess
import sys
from pathlib import Path

from common import SKILL, atomic_text, config_check, load, now, queue_audit, save, sha
from document_review import release_digest, semantic_state, validate_context

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--stage', choices=['collect', 'replay'], required=True)
    parser.add_argument('--timeout', type=int, default=3600)
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args()
    root = args.job.resolve()
    lock = root / 'worker.lock'
    if not lock.exists() or load(lock).get('run_id') != args.run_id:
        raise RuntimeError('Worker does not own the launch lock.')
    save(lock, dict(load(lock), worker_pid=os.getpid()))
    status_path = root / (args.stage + '-status.json')
    status = {'stage': args.stage, 'state': 'running', 'worker_pid': os.getpid(), 'started_at': now(),
              'run_id': args.run_id}
    save(status_path, status)
    proc = None
    try:
        job = load(root / 'job.json')
        validate_context(root)
        if sha(job['source_copy']) != job['source_sha256']:
            raise RuntimeError('The job source changed; prepare a new job.')
        if args.stage == 'replay' and not queue_audit(root)['complete']:
            raise RuntimeError('Supply all translations before replay.')
        if args.stage == 'replay':
            semantic_state(root, require=True)
            status['input_sha256'] = release_digest(root)
        out = root / 'engine' / args.stage / args.run_id
        out.mkdir(parents=True, exist_ok=True)
        bridge_args = [job['runtime']['python'], str(SKILL / 'scripts/translation_bridge.py'),
                       '--job', str(root), '--mode', args.stage]
        # CLITranslator uses POSIX shlex even on Windows. Forward slashes avoid backslash escapes.
        bridge_command = shlex.join([str(v).replace('\\', '/') for v in bridge_args])
        cfg = ['clitranslator = true', '[translation]',
               'lang_in = ' + json.dumps(job['lang_in']), 'lang_out = ' + json.dumps(job['lang_out']),
               'ignore_cache = true', 'qps = 12', 'pool_max_workers = 8',
               'no_auto_extract_glossary = true', '[pdf]',
               'watermark_output_mode = "no_watermark"',
               'no_dual = ' + ('true' if args.stage == 'collect' else 'false'), 'no_mono = false',
               '[clitranslator_detail]', 'translate_engine_type = "CLITranslator"',
               'support_llm = "no"', 'clitranslator_command = ' + json.dumps(bridge_command),
               'clitranslator_timeout = 120']
        config = root / (args.stage + '.toml')
        atomic_text(config, '\n'.join(cfg) + '\n')
        cmd = [job['runtime']['cli'], job['source_copy'], '--config-file', str(config),
               '--clitranslator', '--no-auto-extract-glossary', '--ignore-cache',
               '--output', str(out), '--watermark-output-mode', 'no_watermark']
        if job.get('pages'):
            cmd += ['--pages', job['pages'], '--only-include-translated-page']
        if job.get('ocr'):
            cmd += ['--ocr-workaround']
        env = os.environ.copy()
        env.update(PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
        env.pop('PDF2ZH_ASSISTANT_PROBE', None)
        env['PDF2ZH_ASSISTANT_RUN_ID'] = args.run_id
        package = importlib.util.find_spec('pdf2zh_next')
        utils = Path(package.origin).parent / 'translator/utils.py' if package and package.origin else None
        if utils and utils.exists() and 'translator.translate("Hello", ignore_cache=True)' in utils.read_text(encoding='utf-8'):
            env['PDF2ZH_ASSISTANT_PROBE'] = 'Hello'
        with (root / (args.stage + '.log')).open('w', encoding='utf-8') as log:
            proc = subprocess.Popen(cmd, cwd=root, stdout=log, stderr=subprocess.STDOUT, env=env,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            status['engine_pid'] = proc.pid
            save(status_path, status)
            try:
                code = proc.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    proc.kill()
                proc.wait(timeout=20)
                raise RuntimeError('PDF2zh exceeded the job timeout; this job process was stopped.')
        status.update(exit_code=code, engine_outputs=[str(p) for p in sorted(out.glob('*.pdf'))])
        if code != 0:
            raise RuntimeError('PDF2zh failed. Inspect the job log; do not publish intermediate PDFs.')
        audit = queue_audit(root)
        status['queue'] = audit
        if args.stage == 'replay' and not audit['complete']:
            raise RuntimeError('Replay discovered new or invalid translation requests. Supply and rerun replay.')
        if args.stage == 'replay' and status['input_sha256'] != release_digest(root):
            raise RuntimeError('Inputs changed during replay; repeat the affected review and replay.')
        status['state'] = 'succeeded'
    except Exception as error:
        status.update(state='failed', error=str(error))
    finally:
        status['finished_at'] = now()
        status['configuration'] = config_check(load(root / 'job.json'))
        save(status_path, status)
        if lock.exists() and load(lock).get('run_id') == args.run_id:
            lock.unlink()
    return 0 if status['state'] == 'succeeded' else 1

if __name__ == '__main__':
    sys.exit(main())
