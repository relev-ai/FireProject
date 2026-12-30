"""Administrator-only ephemeral Linux PTY terminal sessions.

No filesystem persistence: sessions die on disconnect. Never expose these to
project Bearer tokens or untrusted networks. The OS/container is the security
boundary, not a parser or shell allowlist.
"""
import asyncio
import os
import pty
import signal
import subprocess
import sys
import fcntl
import termios
import struct
import uuid
from pathlib import Path


class ShellSession:
    def __init__(self, cwd: Path):
        self.id = str(uuid.uuid4())
        master, slave = pty.openpty()
        try:
            self.process = subprocess.Popen(
                [sys.executable, '-c',
                 "import os,fcntl,termios; fcntl.ioctl(0,termios.TIOCSCTTY,0); os.execv('/bin/bash',['bash','--noprofile','--rcfile','/etc/fireproject.bashrc','-i'])"],
                stdin=slave, stdout=slave, stderr=slave,
                cwd=str(cwd), env={**{k:v for k,v in os.environ.items() if not k.startswith('FIREPROJECT_')}, 'TERM': 'xterm-256color', 'PS1': r'fireproject:\W$ '},
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.master = master
        self.resize(24, 100)

    def write(self, text: str):
        if self.process.poll() is None:
            os.write(self.master, text.encode('utf-8'))

    def resize(self, rows, cols):
        if 5 <= rows <= 200 and 20 <= cols <= 300:
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def close(self):
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.wait(timeout=1)
        try:
            os.close(self.master)
        except OSError:
            pass


class ShellManager:
    """Transport independent session lifecycle; one process per terminal tab."""
    def __init__(self, max_sessions=4):
        self.max_sessions = max_sessions
        self.active = {}

    def create(self, cwd: Path):
        if len(self.active) >= self.max_sessions:
            raise RuntimeError('Terminal session limit reached')
        session = ShellSession(cwd)
        self.active[session.id] = session
        return session

    def close(self, id):
        session = self.active.pop(id, None)
        if session:
            session.close()
