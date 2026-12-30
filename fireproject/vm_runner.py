"""Private Firecracker runner. Runs inside the dedicated Compose service.

Only the control plane can reach its Unix socket. It accepts opaque runtime IDs
and a fixed operation vocabulary, never paths, commands or guest-provided config.
"""
from __future__ import annotations
import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path
from .network import Network
from .vm_protocol import guest_socket, read_json, send_line, relay

VM_ID = re.compile(r'^vm-[0-9a-f]{32}$')


class Runner:
    def __init__(self, base, firecracker, jailer, kernel, image, uid, gid,
                 cpus=2, memory=1024, max_vms=4, boot_timeout=90):
        self.base = Path(base).resolve()
        self.fc = Path(firecracker).resolve()
        self.jailer = Path(jailer).resolve()
        self.kernel = Path(kernel).resolve()
        self.image = Path(image).resolve()
        self.uid, self.gid = uid, gid
        self.cpus, self.memory, self.max_vms = cpus, memory, max_vms
        self.boot_timeout = boot_timeout
        self.vms = {}
        self.errors = {}
        self.lock = threading.RLock()
        self.locks = {}
        self.starting = set()
        self.disk_lock = threading.Lock()
        self.stopping = set()
        if not (1 <= cpus <= 32 and 128 <= memory <= 32768 and 1 <= max_vms <= 64):
            raise ValueError('Invalid VM resource limits')
        if uid == 0 or gid == 0:
            raise ValueError('Jailer must drop privileges')
        self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in (self.base, *self.base.parents)):
            raise ValueError('Runner storage must be root-owned and not group/world writable')
        self.base.chmod(0o700)
        (self.base / 'disks').mkdir(mode=0o700, exist_ok=True)
        self.lockfile = (self.base / '.runner.lock').open('a')
        fcntl.flock(self.lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for file in (self.fc, self.jailer, self.kernel, self.image):
            if not file.is_file() or any(p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in (file, *file.parents)):
                raise ValueError(f'Trusted asset required: {file}')
        if not Path('/dev/kvm').exists():
            raise ValueError('KVM unavailable: /dev/kvm is required')
        self.network=Network(uid)
        self.online=set()

    def check_id(self, vm_id):
        if not isinstance(vm_id, str) or not VM_ID.fullmatch(vm_id):
            raise ValueError('Invalid runtime ID')
        return vm_id

    def root(self, vm_id):
        return self.base / self.fc.name / self.check_id(vm_id) / 'root'

    def disk(self, vm_id):
        return self.base / 'disks' / (self.check_id(vm_id) + '.ext4')

    def per_lock(self, vm_id):
        self.check_id(vm_id)
        with self.lock:
            return self.locks.setdefault(vm_id, threading.Lock())

    def running(self, vm_id):
        p = self.vms.get(vm_id)
        return p is not None and p.poll() is None

    def status(self, vm_id):
        root = self.root(vm_id)
        with self.lock:
            if vm_id in self.vms and not self.running(vm_id) and vm_id not in self.stopping and vm_id not in self.starting:
                self.errors.setdefault(vm_id, 'Firecracker process exited unexpectedly')
            state = ('starting' if vm_id in self.starting else
                     'stopping' if vm_id in self.stopping else
                     'running' if self.running(vm_id) else
                     'error' if vm_id in self.errors else
                     'stopped' if self.disk(vm_id).is_file() else 'new')
            return {'state': state, 'runtime_id': vm_id, 'backend': 'firecracker',
                    'vcpu': self.cpus, 'memory_mib': self.memory,
                    'disk_bytes': self.disk(vm_id).stat().st_size if self.disk(vm_id).is_file() else self.image.stat().st_size,
                    'network': 'internet' if vm_id in self.online else 'offline', 'persistent': True,
                    'message': self.errors.get(vm_id) if state == 'error' else None}

    def start(self, vm_id, internet=False):
        with self.per_lock(vm_id):
            with self.lock:
                if internet and not self.network.allowed:
                    raise RuntimeError('Internet disabled globally')
                if self.running(vm_id):
                    if internet != (vm_id in self.online):
                        raise RuntimeError('Stop the VM before changing network mode')
                    return self.status(vm_id)
                count = sum(self.running(k) for k in self.vms if k not in self.starting) + len(self.starting)
                if count >= self.max_vms:
                    raise RuntimeError('VM capacity reached; stop another project')
                memory = {line.split(':', 1)[0]: int(line.split()[1])
                          for line in Path('/proc/meminfo').read_text().splitlines()
                          if line.startswith(('MemTotal:', 'MemAvailable:'))}
                # Reserve host headroom and avoid committing more guest RAM than physical capacity.
                if (count + 1) * (self.memory + 128) + 768 > memory['MemTotal'] // 1024 or self.memory + 256 > memory['MemAvailable'] // 1024:
                    raise RuntimeError('Insufficient host RAM; stop another VM or reduce VM memory')
                self.starting.add(vm_id)
                self.errors.pop(vm_id, None)
            try:
                self.network.remove(vm_id)
                self.online.discard(vm_id)
                root = self.root(vm_id)
                # The jail is disposable; the backing disk lives outside and is linked in.
                if root.parent.exists():
                    shutil.rmtree(root.parent)
                root.mkdir(parents=True, mode=0o700, exist_ok=True)
                disk = self.disk(vm_id)
                # Only first boot copies the immutable image; never mount a guest disk on host.
                with self.disk_lock:
                    if not disk.exists():
                        staging = disk.with_suffix('.partial')
                        staging.unlink(missing_ok=True)
                        if shutil.disk_usage(self.base).free < self.image.stat().st_size + 1024**3:
                            raise RuntimeError('Insufficient disk space (one GiB host reserve required)')
                        subprocess.run(['cp', '--reflink=never', '--sparse=always', '--', str(self.image), str(staging)], check=True, timeout=180)
                        # Reserve capacity up front so thin-provisioned guests cannot fill the host.
                        subprocess.run(['fallocate', '-l', str(staging.stat().st_size), str(staging)], check=True, timeout=180)
                        staging.chmod(0o600)
                        os.chown(staging, self.uid, self.gid)
                        staging.replace(disk)
                os.link(disk, root / 'rootfs.ext4')
                kernel = root / 'vmlinux'
                if not kernel.exists():
                    shutil.copyfile(self.kernel, kernel)
                    kernel.chmod(0o400)
                    os.chown(kernel, self.uid, self.gid)
                for name in ('api.socket', 'guest.socket'):
                    (root / name).unlink(missing_ok=True)
                # Firecracker uses paths inside the jail. No MMDS or host mounts.
                config = {
                    'boot-source': {'kernel_image_path': 'vmlinux', 'boot_args': 'console=ttyS0 reboot=k panic=1 pci=off root=/dev/vda rw init=/sbin/fireproject-init'},
                    'drives': [{'drive_id': 'rootfs', 'path_on_host': 'rootfs.ext4', 'is_root_device': True, 'is_read_only': False}],
                    'machine-config': {'vcpu_count': self.cpus, 'mem_size_mib': self.memory, 'smt': False},
                    'vsock': {'guest_cid': 3, 'uds_path': 'guest.socket'},
                }
                if internet:
                    self.network.attach(vm_id,config)
                    self.online.add(vm_id)
                config_path = root / 'vm.json'
                config_path.write_text(json.dumps(config))
                config_path.chmod(0o400)
                os.chown(config_path, self.uid, self.gid)
                # Under cgroup v2 a nonexistent parent keeps the container cgroup.
                cmd = [str(self.jailer), '--id', vm_id, '--exec-file', str(self.fc),
                       '--uid', str(self.uid), '--gid', str(self.gid),
                       '--chroot-base-dir', str(self.base),
                       '--cgroup-version', '2', '--parent-cgroup', 'fireproject-inherit-'+vm_id, '--resource-limit', 'no-file=1024', '--',
                       '--api-sock', 'api.socket', '--config-file', 'vm.json']
                # Avoid unbounded guest-controlled logs on host.
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True, umask=0o022)
                with self.lock:
                    self.vms[vm_id] = proc
                deadline = time.monotonic() + self.boot_timeout
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError('Firecracker exited during startup; check host prerequisites')
                    try:
                        with guest_socket(root / 'guest.socket'):
                            break
                    except (OSError, ValueError):
                        time.sleep(.2)
                else:
                    raise RuntimeError('Guest did not become ready before boot timeout')
            except BaseException as exc:
                self._kill(vm_id)
                self.online.discard(vm_id)
                self.network.remove(vm_id)
                self.disk(vm_id).with_suffix('.partial').unlink(missing_ok=True)
                print(f'{vm_id}: VM start failed: {str(exc)[:240]}', file=sys.stderr, flush=True)
                with self.lock:
                    self.errors[vm_id] = str(exc)[:240]
                raise
            finally:
                with self.lock:
                    self.starting.discard(vm_id)
            return self.status(vm_id)

    def _kill(self, vm_id):
        proc = self.vms.get(vm_id)
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            except ProcessLookupError:
                pass

    def stop(self, vm_id):
        with self.per_lock(vm_id):
            with self.lock:
                self.stopping.add(vm_id)
            graceful = not self.running(vm_id)
            try:
                if self.running(vm_id):
                    # Guest init handles Ctrl-Alt-Del, terminates its service and syncs.
                    import http.client
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.settimeout(4)
                    try:
                        sock.connect(str(self.root(vm_id) / 'api.socket'))
                        conn = http.client.HTTPConnection('localhost', timeout=4)
                        conn.sock = sock
                        conn.request('PUT', '/actions', json.dumps({'action_type': 'SendCtrlAltDel'}),
                                     {'Content-Type': 'application/json'})
                        response = conn.getresponse()
                        response.read()
                        conn.close()
                        if response.status == 204:
                            self.vms[vm_id].wait(timeout=20)
                            graceful = True
                    except (OSError, subprocess.TimeoutExpired, http.client.HTTPException):
                        pass
                    finally:
                        sock.close()
                    self._kill(vm_id)
                self.online.discard(vm_id)
                self.network.remove(vm_id)
                with self.lock:
                    self.vms.pop(vm_id, None)
                    self.errors.pop(vm_id, None)
            finally:
                with self.lock:
                    self.stopping.discard(vm_id)
            return {**self.status(vm_id), 'graceful': graceful}

    def tunnel(self, vm_id):
        self.check_id(vm_id)
        with self.lock:
            if not self.running(vm_id) or vm_id in self.starting or vm_id in self.stopping:
                raise RuntimeError('Project VM is not running')
        return guest_socket(self.root(vm_id) / 'guest.socket')

    def dispatch(self, cmd, vm_id):
        self.check_id(vm_id)
        if cmd == 'status':
            return self.status(vm_id)
        if cmd == 'start-internet':
            return self.start(vm_id,True)
        if cmd == 'start':
            return self.start(vm_id)
        if cmd == 'stop':
            return self.stop(vm_id)
        raise ValueError('Unknown runner operation')

    def shutdown(self):
        for vm_id in set(self.vms) | self.starting.copy():
            try:
                self.stop(vm_id)
            except Exception:
                self._kill(vm_id)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(10)
        tunneled = False
        try:
            req = read_json(client)
            if set(req) != {'op', 'id'}:
                raise ValueError('Invalid request format')
            op, vm_id = req['op'], req['id']
            if op == 'connect':
                with self.server.runner.tunnel(vm_id) as guest:
                    send_line(client, {'ok': True})
                    tunneled = True
                    client.settimeout(3700)
                    guest.settimeout(3700)
                    relay(client, guest)
            else:
                send_line(client, {'ok': True, 'result': self.server.runner.dispatch(op, vm_id)})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            try:
                if tunneled:
                    return
                send_line(client, {'ok': False, 'error': str(exc)[:240]})
            except OSError:
                pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 64
    def __init__(self, path, runner, group):
        self.runner = runner
        self.slots = threading.BoundedSemaphore(64)
        super().__init__(str(path), Handler)
        os.chown(path, 0, group)
        os.chmod(path, 0o660)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', default='/run/fireproject-runner/runner.sock')
    parser.add_argument('--storage', default='/var/lib/fireproject-runner/vms')
    parser.add_argument('--firecracker', default='/usr/local/bin/firecracker')
    parser.add_argument('--jailer', default='/usr/local/bin/jailer')
    parser.add_argument('--kernel', default='/opt/fireproject-assets/vmlinux')
    parser.add_argument('--image', default='/opt/fireproject-assets/rootfs.ext4')
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    parser.add_argument('--socket-gid', type=int, required=True)
    parser.add_argument('--cpus', type=int, default=2)
    parser.add_argument('--memory', type=int, default=1024)
    parser.add_argument('--max-vms', type=int, default=4)
    args = parser.parse_args()
    runner = Runner(args.storage, args.firecracker, args.jailer, args.kernel, args.image,
                    args.uid, args.gid, args.cpus, args.memory, args.max_vms)
    path = Path(args.socket)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Runtime dir is root-owned; the API gets socket group access only.
    path.unlink(missing_ok=True)
    with Server(path, runner, args.socket_gid) as server:
        def stop(*_):
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            server.serve_forever()
        finally:
            runner.shutdown()
            path.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
