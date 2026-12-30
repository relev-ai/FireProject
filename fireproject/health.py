import socket
import sys
import urllib.request
from .vm_protocol import send_line, read_json

if __name__ == '__main__':
    if sys.argv[1]=='runner':
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3)
            sock.connect('/run/fireproject-runner/runner.sock')
            send_line(sock, {'op':'status','id':'vm-'+'0'*32})
            if not read_json(sock).get('ok'):
                sys.exit(1)
    else:
        with urllib.request.urlopen('http://127.0.0.1:8202/admin',timeout=3) as r:
            sys.exit(int(r.status!=200))
