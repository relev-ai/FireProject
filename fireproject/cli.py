"""FIREPROJECT application bootstrap: one projects root, dynamic project registration."""
import argparse
import os
from pathlib import Path
import uvicorn
from .management import create_management_app
from .registry import ProjectRegistry


def main():
    parser = argparse.ArgumentParser(description='FireProject multi-project fileserver')
    parser.add_argument('--root', required=True, help='Base directory containing managed projects')
    parser.add_argument('--state-dir', help='Persistent FIREPROJECT state directory (must be outside --root)')
    parser.add_argument('--runner-socket', default=os.environ.get('FIREPROJECT_RUNNER_SOCKET', '/run/fireproject-runner/runner.sock'),
                        help='Private Firecracker runner Unix socket')
    parser.add_argument('--unsafe-local', action='store_true',
                        help='Opt into legacy host execution (NOT isolated; trusted development only)')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8000)
    # Tool availability is dictated by the environment/image, not command-line flags.
    parser.add_argument('--max-job-history', type=int, default=200, help='Legacy option; jobs are retained indefinitely, default list size is 200')
    parser.add_argument('--generate-token',action='store_true')
    args = parser.parse_args()
    if args.max_job_history < 1:
        parser.error('--max-job-history must be >= 1')
    token = os.environ.get('FIREPROJECT_ADMIN_TOKEN')
    root = Path(args.root).expanduser().resolve()
    state_dir = Path(args.state_dir).expanduser().resolve() if args.state_dir else Path.home() / '.local' / 'state' / 'fireproject' / 'multiproject'
    if not token and args.generate_token:
        import secrets
        state_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
        secret=state_dir/'admin.token'
        if not secret.exists():
            fd=os.open(secret,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as stream:
                stream.write(secrets.token_urlsafe(48)+'\n')
        token=secret.read_text().strip()
    if not token:
        parser.error('Configure FIREPROJECT_ADMIN_TOKEN or --generate-token')
    registry = ProjectRegistry(root, state_dir, None, args.max_job_history)
    if args.unsafe_local:
        import sys
        print('WARNING: Legacy local runtime; pipelines and terminals execute on the server.', file=sys.stderr)
        gateway = None
    else:
        from .vm_gateway import VMGateway, RunnerClient
        gateway = VMGateway(registry, RunnerClient(args.runner_socket))
    uvicorn.run(create_management_app(registry, token, gateway=gateway), host=args.host,
                port=args.port, workers=1, ws_max_size=1024*1024)

if __name__ == '__main__':
    main()
