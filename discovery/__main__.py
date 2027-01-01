"""Local employer intake and authorized NYC vacancy sampling."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path
from time import perf_counter



def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init')
    discover = commands.add_parser('discover', help='freeze an offline, candidate-independent vacancy corpus')
    discover.add_argument('--spec', type=Path, required=True)
    discover.add_argument('--out', type=Path, required=True)
    discover.add_argument('--offline', action='store_true', help='explicitly select the only supported network mode')
    profile = commands.add_parser('profile', help='freeze local profile, policy and history against a G1 corpus')
    profile.add_argument('--corpus', type=Path, required=True)
    profile.add_argument('--input', type=Path, required=True)
    profile.add_argument('--input-format', choices=('json', 'legacy-md'), default='json')
    profile.add_argument('--policy', type=Path, required=True)
    profile.add_argument('--history', type=Path)
    profile.add_argument('--history-format', choices=('json', 'legacy-xlsx'), default='json')
    profile.add_argument('--out', type=Path, required=True)
    qualify = commands.add_parser('qualify', help='screen frozen inputs offline; never release a qualified vacancy')
    qualify.add_argument('--corpus', type=Path, required=True)
    qualify.add_argument('--profile', type=Path, required=True, help='G2 candidate inputs snapshot')
    qualify.add_argument('--out', type=Path, required=True)
    qualify.add_argument('--relationships', type=Path, help='optional locally reviewed evidence relationships')
    qualify.add_argument('--offline', action='store_true', help='explicitly select the only supported mode')
    intake = commands.add_parser('import-employers')
    intake.add_argument('path', type=Path)
    sample = commands.add_parser('nyc-sample', help='retrieve and export a bounded external NYC sample')
    sample.add_argument('--live', action='store_true', required=True)
    sample.add_argument('--limit', type=int, default=100)
    sample.add_argument('--out', type=Path, required=True)
    sample.add_argument('--refresh-existing', action='store_true')
    intake_private = commands.add_parser('import-private', help='read local Tracker and Career Bank')
    intake_private.add_argument('--tracker', type=Path, required=True)
    intake_private.add_argument('--bank', type=Path, required=True)
    intake_private.add_argument('--out', type=Path, default=Path('private/context.json'))
    screen = commands.add_parser('screen', help='rank and screen persisted NYC vacancies offline')
    screen.add_argument('--policy', type=Path)
    screen.add_argument('--out', type=Path, required=True)
    screen.add_argument('--context', type=Path)
    screen.add_argument('--sector', action='store_true')
    pilot = commands.add_parser('sector-pilot', help='fetch a bounded provider snapshot or replay locally')
    source = pilot.add_mutually_exclusive_group(required=True)
    source.add_argument('--live', choices=('jobicy', 'lever'))
    source.add_argument('--replay', action='store_true')
    pilot.add_argument('--snapshot', required=True, type=Path)
    pilot.add_argument('--limit', type=int, default=100)
    args = parser.parse_args(argv)
    if args.command == 'discover':
        from discovery.corpus import export_corpus

        try:
            print(json.dumps(export_corpus(args.spec, args.out), sort_keys=True))
        except (ValueError, UnicodeError, RecursionError) as exc:
            print(f'invalid discovery input: {exc}', file=sys.stderr)
            return 2
        except OSError as exc:
            print(f'discovery I/O error: {exc}', file=sys.stderr)
            return 1
        return 0

    if args.command == 'profile':
        from discovery.candidate import InvalidInput, export_snapshot

        try:
            summary = export_snapshot(args.corpus, args.input, args.policy, args.history, args.out,
                                      input_format=args.input_format, history_format=args.history_format)
        except InvalidInput as exc:
            print(f'invalid candidate input: {exc}', file=sys.stderr)
            return 2
        except (ValueError, RecursionError):
            print('invalid candidate input encoding or structure', file=sys.stderr)
            return 2
        except OSError:
            print('candidate I/O error: check input access and choose a fresh private output path', file=sys.stderr)
            return 1
        print(json.dumps(summary, sort_keys=True))
        return 0

    if args.command == 'qualify':
        from discovery.assessment import export_assessment
        from discovery.candidate import InvalidInput

        try:
            summary = export_assessment(args.corpus, args.profile, args.out, relationships_path=args.relationships)
        except InvalidInput as exc:
            print(f'invalid assessment input: {exc}', file=sys.stderr)
            return 2
        except (ValueError, RecursionError):
            print('invalid assessment input encoding or structure', file=sys.stderr)
            return 2
        except OSError:
            print('assessment I/O error: check input access and choose a fresh private output path', file=sys.stderr)
            return 1
        print(json.dumps(summary, sort_keys=True))
        return 0

    from discovery import nyc, private_inputs, screening, sector
    from discovery.registry import import_employers, open_registry, read_employers

    try:
        if args.command == 'sector-pilot':
            start = perf_counter()
            database = args.db or Path('data/private-sector.sqlite3')
            result = (sector.replay(database, args.snapshot) if args.replay else
                      sector.live(database, args.snapshot, args.live, args.limit))
            print(json.dumps(result, sort_keys=True))
            print(f'Elapsed: {perf_counter() - start:.3f}s')
            return 3 if result.get('failed_feeds') else 0
        if args.command == 'import-private':
            start = perf_counter()
            print(json.dumps(private_inputs.import_inputs(args.tracker, args.bank, args.out), sort_keys=True))
            print(f'Elapsed: {perf_counter() - start:.3f}s')
            return 0
        if args.command == 'screen':
            start = perf_counter()
            context = json.loads(args.context.read_text(encoding='utf-8')) if args.context else None
            database = args.db or Path('data/private-sector.sqlite3' if args.sector else 'data/nyc-vacancies.sqlite3')
            summary = screening.export_screen(database, args.out, screening.load_policy(args.policy),
                                              context=context, sector=args.sector)
            print(json.dumps(summary, sort_keys=True))
            print(f'Elapsed: {perf_counter() - start:.3f}s')
            return 0
        if args.command == 'nyc-sample':
            counts = nyc.run(args.db or Path('data/nyc-vacancies.sqlite3'), args.out, args.limit,
                             refresh_existing=args.refresh_existing)
            print('NYC Open Data (live bounded sample): ' + ', '.join(f'{key}={value}' for key, value in counts.items()))
            return 0
        args.db = args.db or Path('data/discovery.sqlite3')
        records = None
        if args.command == 'import-employers':
            with args.path.open(encoding='utf-8-sig', newline='') as source:
                records = read_employers(source)
        args.db.parent.mkdir(parents=True, exist_ok=True)
        db = open_registry(args.db)
        try:
            if records is not None:
                print(f'added: {import_employers(db, records)}')
            else:
                print('registry initialized; no boards enabled')
        finally:
            db.close()
        return 0
    except nyc.SourceUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (ValueError, UnicodeError) as exc:
        print(f'invalid input: {exc}', file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f'registry error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
