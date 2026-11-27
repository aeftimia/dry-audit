#!/usr/bin/env python3
"""Report DRY candidates without modifying sources or invoking a judge."""
import argparse
import json
from pathlib import Path
import sys

from dry_audit.scanner import (MAX_PARAMETERS, MIN_CLONE_NODES, MIN_SHARED_FRACTION,
                               audit, finding_id, head_revision, read_repository)


def main():
    if sys.argv[1:2] == ['--semantic-hook']:
        from .semantic_hook import main as semantic_hook
        return semantic_hook(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--revision', help='audit a historical commit instead of the working tree')
    parser.add_argument('--staged', action='store_true', help='read the Git index, including partially staged files')
    parser.add_argument('--new-only', action='store_true', help='report candidates absent from HEAD; no baseline file')
    parser.add_argument('--include-tests', action='store_true', help='include independent test expectations as candidates')
    parser.add_argument('--min-clone-nodes', type=int, default=MIN_CLONE_NODES)
    parser.add_argument('--min-shared-fraction', type=float, default=MIN_SHARED_FRACTION)
    parser.add_argument('--max-parameters', type=int, default=MAX_PARAMETERS)
    parser.add_argument('--json', action='store_true', help='emit findings and coverage as JSON')
    parser.add_argument('--check', action='store_true', help='exit 1 when candidates exist (default: report only)')
    parser.add_argument('--run-hook', metavar='NAME', help='run an installed hook through the opt-in source updater')
    parser.add_argument('--hook-args', nargs=argparse.REMAINDER, default=[], help='arguments forwarded to --run-hook')
    args = parser.parse_args()
    if args.run_hook is not None:
        from .update_hooks import SOURCES, run_hook
        if args.run_hook not in SOURCES:
            parser.error(f'unknown hook {args.run_hook!r}; choose from {list(SOURCES)}')
        return run_hook(args.run_hook, args.hook_args)
    if args.hook_args:
        parser.error('--hook-args requires --run-hook')
    if args.revision is not None and (args.staged or args.new_only):
        parser.error('--revision cannot be combined with --staged or --new-only')
    sources, excluded = read_repository(args.root, revision=args.revision, staged=args.staged,
                                        include_tests=args.include_tests)
    options = dict(min_nodes=args.min_clone_nodes, min_shared_fraction=args.min_shared_fraction,
                   max_parameters=args.max_parameters)
    report = audit(sources, **options)
    report['existing_candidates'] = 0
    if args.new_only:
        revision = head_revision(args.root)
        baseline_sources = {}
        if revision is not None:
            baseline_sources, _ = read_repository(args.root, revision=revision, include_tests=args.include_tests)
        old_ids = {finding_id(item) for item in audit(baseline_sources, **options)['findings']}
        report['existing_candidates'] = sum(finding_id(item) in old_ids for item in report['findings'])
        report['findings'] = [item for item in report['findings'] if finding_id(item) not in old_ids]
    for item in report['findings']:
        item['id'] = finding_id(item)
    report['excluded_files'] = excluded
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{report['files']} files; {report['constants']} scalar occurrences; "
              f"{report['functions']} functions above size threshold; {len(report['findings'])} candidate groups")
        print(f"{len(excluded)} excluded/deleted files; {len(report['coverage_limits'])} coverage limitations")
        print(f"{report['existing_candidates']} unchanged candidate groups excluded by --new-only")
        print('Coverage details are included in --json output.')
        for item in report['findings']:
            print(f"\n{item['rule']}: {item['reason']}")
            for occurrence in item['occurrences']:
                print(f"  {occurrence['path']}:{occurrence['line']}: {occurrence['role']}")
                if item['rule'] in ('constant-repeat', 'constant-drift', 'literal-repeat'):
                    print(f"    {occurrence['text']}")
            if item['rule'] == 'function-generalization':
                print(item['template'])
                for parameter in item['parameters']:
                    print(f"  {parameter['name']}: {parameter['left']} / {parameter['right']} "
                          f"({parameter['uses']} uses)")
        print('\nCandidates require review; structural similarity does not establish shared policy or safe extraction.')
    return int(args.check and bool(report['findings']))


if __name__ == '__main__':
    raise SystemExit(main())
