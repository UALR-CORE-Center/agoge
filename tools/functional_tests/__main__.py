"""Run offline predeployment tests or explicitly selected live integration checks."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
COMMON_SCENARIOS = (
    'common/tests/test_api_readiness.py',
    'build_files/cloud_deployment/tests/test_deployment_command_output.py',
    'tools/functional_tests/test_live_runner.py',
    'tools/functional_tests/test_live_log.py',
    'cloud_functions/tests/test_lab_build_incident_workers.py',
    'tools/functional_tests/test_live_lab_lifecycle.py',
)
SUITES = {
    'community': (
        'cloud_functions/tests/test_community_shared_proxy.py',
        'common/tests/test_shared_guacamole_api.py',
        'common/tests/test_community_guacamole.py',
        'common/tests/test_community_guacamole_startup.py',
        'cloud_functions/tests/test_community_proxy_bootstrap.py',
        'cloud_functions/tests/test_community_proxy_compute_lifecycle.py',
        'cloud_functions/tests/test_unit_dhcp_service.py',
    ),
    'solo': (
        'tools/functional_tests/test_solo_workout.py',
        'tools/functional_tests/test_live_solo_lifecycle.py',
    ),
    'guacamole-tls': (
        'tools/functional_tests/test_live_guacamole_tls.py',
        'cloud_functions/tests/test_guacamole_certificate_issuer.py',
        'common/tests/test_guacamole_tls_startup.py',
        'build_files/cloud_deployment/tests/test_shared_guacamole_tls_setup.py',
        'build_files/cloud_deployment/tests/test_migrate_guacamole_tls.py',
        'build_files/cloud_deployment/tests/test_clean_guacamole_image.py',
        'build_files/cloud_deployment/tests/test_guacamole_image_setup.py',
        'cloud_functions/tests/test_community_proxy_bootstrap.py',
    ),
}


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog='python -m tools.functional_tests',
        description=(
            'Validate community and solo lab lifecycles and Guacamole TLS locally. These scenarios '
            'run application code with fake cloud services and Guacamole transport; '
            'by default they do not create resources or require GCP credentials. '
            'Use --live with an explicit suite and a selected development project.'
        ),
    )
    result.add_argument('--suite', choices=('all', *SUITES), default='all',
                        help='Choose the scenarios to run (default: all).')
    result.add_argument('--live', action='store_true',
                        help='Run the selected live GCP integration suite.')
    result.add_argument('--project', help='Explicit development GCP project ID for --live.')
    result.add_argument('--profile', type=Path, help='JSON profile required for live solo/community builds.')
    result.add_argument('--verbose', action='store_true', help='Show each scenario name.')
    result.add_argument('--list', action='store_true', dest='list_scenarios',
                        help='List the selected scenario files without running them.')
    return result


def add_source_paths():
    # Keep both runners independent of debug_lab.load_backend.
    for relative in ('', 'api', 'cloud_functions', 'build_files'):
        directory = str(REPOSITORY_ROOT / relative)
        if directory not in sys.path:
            sys.path.insert(0, directory)


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    if args.live:
        if not args.project:
            cli.error('--live requires an explicit --project')
        if args.suite == 'all':
            cli.error('--live requires an explicit --suite community, solo, or guacamole-tls')
        if args.list_scenarios:
            cli.error('--list is available only for offline scenarios')
        if args.suite == 'guacamole-tls' and args.profile is not None:
            cli.error('--profile is only supported for live solo/community builds')
        if args.suite in ('community', 'solo') and args.profile is None:
            cli.error('Live solo/community builds require an explicit --profile')
        from .live_log import capture_live

        def run_live():
            add_source_paths()
            if args.suite == 'guacamole-tls':
                from .live_guacamole_tls import run

                return run(args.project, verbose=args.verbose)
            from .live_lab_lifecycle import run

            return run(args.suite, args.project, args.profile, verbose=args.verbose)

        return capture_live(run_live)
    if args.project is not None or args.profile is not None:
        cli.error('--project and --profile require --live')

    names = tuple(SUITES) if args.suite == 'all' else (args.suite,)
    scenarios = tuple(dict.fromkeys([
        *COMMON_SCENARIOS,
        *(path for name in names for path in SUITES[name]),
    ]))
    print('Offline functional tests: ' + ', '.join(names), flush=True)
    print('Real lab lifecycle, Guacamole configuration and TLS logic; fake cloud and HTTP transport.', flush=True)
    print('No GCP credentials, resources, deployment, or remote WireGuard peer are required.', flush=True)
    if args.list_scenarios:
        print('\n'.join(scenarios))
        return 0

    for scenario in scenarios:
        if not (REPOSITORY_ROOT / scenario).is_file():
            print(f'Missing functional scenario: {scenario}', file=sys.stderr)
            return 2

    add_source_paths()
    try:
        import pytest
    except ImportError:
        print('Install the repository requirements first: python -m pip install -r requirements.txt',
              file=sys.stderr)
        return 2

    result = pytest.main([
        '--rootdir', str(REPOSITORY_ROOT),
        '-c', str(REPOSITORY_ROOT / 'pytest.ini'),
        '-v' if args.verbose else '-q',
        *(str(REPOSITORY_ROOT / scenario) for scenario in scenarios),
    ])
    if result == 0:
        print('Offline functional scenarios passed. Live GCP deployment and guest startup remain separate checks.',
              flush=True)
    else:
        print('Offline functional scenarios failed; review the failures before deploying.',
              file=sys.stderr, flush=True)
    return int(result)


if __name__ == '__main__':
    raise SystemExit(main())
