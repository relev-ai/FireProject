"""Private runner socket and HTTP tunnel contract tests, no KVM required."""
import http.server
import json
import socket
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from fireproject.vm_gateway import RunnerClient, Unavailable
from fireproject.vm_protocol import read_json, send_line, GUEST_TOKEN, relay


class HTTPGuest(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def do_GET(self):
        if self.path == '/redirect':
            self.send_response(307)
            self.send_header('Location','http://external.invalid')
            self.end_headers()
            return
        out=json.dumps({'authorization':self.headers.get('Authorization'),'path':self.path}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class PrivateSocket(socketserver.BaseRequestHandler):
    def handle(self):
        req=read_json(self.request)
        assert req['id']=='vm-'+'a'*32
        if req['op']=='status':
            send_line(self.request,{'ok':True,'result':{'state':'running'}})
        else:
            assert req['op']=='connect'
            send_line(self.request,{'ok':True})
            HTTPGuest(self.request,('localhost',0),self.server)


class TransportTests(unittest.TestCase):
    def test_control_http_and_redirect(self):
        # Socketpair is supported in restricted CI sandboxes that prohibit binding
        # filesystem Unix sockets. This exercises the real framed/tunnel client.
        class PairClient(RunnerClient):
            def _open_socket(self, timeout):
                client,server=socket.socketpair()
                client.settimeout(timeout)
                def handle():
                    with server: PrivateSocket(server,('localhost',0),object())
                threading.Thread(target=handle,daemon=True).start()
                return client
        client=PairClient('unused-in-test')
        vm='vm-'+'a'*32
        self.assertEqual(client.control(vm,'status')['state'],'running')
        status,payload=client.request(vm,'GET','/api/v1/project')
        self.assertEqual(status,200)
        self.assertEqual(payload['authorization'],'Bearer '+GUEST_TOKEN)
        self.assertEqual(payload['path'],'/api/v1/project')
        with self.assertRaises(Unavailable):
            client.request(vm,'GET','/redirect')

    def test_line_no_read_ahead_and_tunnel(self):
        a,b=socket.socketpair()
        c,d=socket.socketpair()
        try:
            a.sendall(b'{"op":"connect"}\nraw')
            self.assertEqual(read_json(b),{'op':'connect'})
            thread=threading.Thread(target=relay,args=(b,c),daemon=True);thread.start()
            self.assertEqual(d.recv(3),b'raw')
            d.sendall(b'answer')
            self.assertEqual(a.recv(6),b'answer')
            a.shutdown(socket.SHUT_RDWR);thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
        finally:
            for sock in (a,b,c,d):sock.close()


if __name__=='__main__':
    unittest.main()
