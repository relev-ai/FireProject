"""Small, bounded protocol for the private runner socket. No public listener."""
import json
import socket

GUEST_PROJECT = 'workspace'
GUEST_TOKEN = 'fireproject-vm-internal-v1'  # routing marker; never the host administrator secret
GUEST_PORT = 8000
MAX_CONTROL = 4096
MAX_BODY = 72 * 1024 * 1024
MAX_REPLY = 32 * 1024 * 1024


def send_line(sock, value):
    sock.sendall(json.dumps(value, separators=(',', ':')).encode() + b'\n')


def read_line(sock, limit=MAX_CONTROL):
    # Do not buffer past the delimiter: the same connection becomes a raw tunnel.
    data = bytearray()
    while len(data) < limit:
        chunk = sock.recv(1)
        if not chunk:
            raise ConnectionError('Unexpected EOF on private socket')
        if chunk == b'\n':
            return bytes(data)
        data += chunk
    raise ValueError('Private protocol message too large')


def read_json(sock):
    result = json.loads(read_line(sock))
    if not isinstance(result, dict):
        raise ValueError('Expected object')
    return result


def guest_socket(path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(3)
    try:
        sock.connect(str(path))
        sock.sendall(f'CONNECT {GUEST_PORT}\n'.encode())
        reply = read_line(sock)
        if not reply.startswith(b'OK '):
            raise ConnectionError('Guest vsock not ready')
        sock.settimeout(None)
        return sock
    except BaseException:
        sock.close()
        raise


def relay(left, right):
    """Bidirectional bounded-buffer tunnel. Close both ends on EOF/error."""
    import selectors
    with selectors.DefaultSelector() as sel:
        sel.register(left, selectors.EVENT_READ, right)
        sel.register(right, selectors.EVENT_READ, left)
        while True:
            events = sel.select(timeout=3700)
            if not events:
                return
            for key, _ in events:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)
