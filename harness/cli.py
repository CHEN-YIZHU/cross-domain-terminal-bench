"""One repository entry point for control validation and reviewer evaluation."""
import os
import sys


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    from harness import current, reviewer
    if '--help' in args or '-h' in args:
        print('run.sh: validate the offline tasks; with a model configured, also run the reviewer Agent.\n'
              '  ./run.sh --controls-only             Run build, Oracle, NOP and audit controls\n'
              '  BENCH_MODEL=... ./run.sh              Validate, evaluate, and summarize\n'
              '  ./run.sh --agent ... --model ...      Connect your own Harbor Agent\n')
        return reviewer.main(['--help'])
    controls_only = '--controls-only' in args
    args = [a for a in args if a != '--controls-only']
    api_flags = {'--agent', '--model', '--base-url', '--api-format', '--repeats', '--controls'}
    evaluate = bool(os.getenv('BENCH_MODEL') or os.getenv('BENCH_AGENT')) or any(a.split('=', 1)[0] in api_flags for a in args)
    if evaluate and not controls_only:
        return reviewer.main([*args, '--ensure-controls'])
    saved = sys.argv
    try:
        sys.argv = ['run.sh', *args]
        return current.main()
    finally:
        sys.argv = saved


if __name__ == '__main__':
    raise SystemExit(main())
