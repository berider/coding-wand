import http.client
import http.server
import socket
import threading
import time
import unittest

from coding_wand.ipv4_relay import Ipv4Relay


class _Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"hello over ipv4"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


class Ipv4RelayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = http.server.HTTPServer(("127.0.0.1", 0), _Hello)
        threading.Thread(target=self.target.serve_forever, daemon=True).start()
        self.relay = Ipv4Relay()
        self.relay.start()

    def tearDown(self) -> None:
        self.relay.stop()
        self.target.shutdown()
        self.target.server_close()

    def _tunnel(self, host: str, port: int) -> tuple[int, socket.socket]:
        sock = socket.create_connection(("127.0.0.1", self.relay.port))
        sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1024)
            if not chunk:
                break
            head += chunk
        status = int(head.split(b" ", 2)[1]) if head.startswith(b"HTTP/1.1 ") else 0
        return status, sock

    def test_connect_tunnels_to_an_ipv4_target(self) -> None:
        status, sock = self._tunnel("127.0.0.1", self.target.server_port)
        self.assertEqual(status, 200)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        reply = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            reply += chunk
        self.assertIn(b"hello over ipv4", reply)
        sock.close()

    def test_http_client_can_use_it_as_a_proxy(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=5)
        conn.set_tunnel("127.0.0.1", self.target.server_port)
        conn.request("GET", "/")
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(), b"hello over ipv4")
        conn.close()

    def test_an_ipv6_only_target_is_refused_with_502(self) -> None:
        status, sock = self._tunnel("[::1]", self.target.server_port)
        self.assertEqual(status, 502)
        sock.close()

    def test_plain_requests_get_405(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.relay.port))
        sock.sendall(b"GET http://example.invalid/ HTTP/1.1\r\nHost: example.invalid\r\n\r\n")
        head = sock.recv(1024)
        self.assertTrue(head.startswith(b"HTTP/1.1 405"))
        sock.close()

    def test_url_names_the_loopback_port(self) -> None:
        self.assertEqual(self.relay.url, f"http://127.0.0.1:{self.relay.port}")

    def test_a_reply_after_the_clients_half_close_still_arrives(self) -> None:
        target = socket.socket()
        target.bind(("127.0.0.1", 0))
        target.listen(1)
        self.addCleanup(target.close)

        def serve() -> None:
            connection, _ = target.accept()
            with connection:
                received = b""
                while True:
                    chunk = connection.recv(1024)
                    if not chunk:
                        break
                    received += chunk
                time.sleep(0.2)
                connection.sendall(b"LATE:" + received)

        threading.Thread(target=serve, daemon=True).start()
        status, sock = self._tunnel("127.0.0.1", target.getsockname()[1])
        self.assertEqual(status, 200)
        sock.sendall(b"ping")
        sock.shutdown(socket.SHUT_WR)
        sock.settimeout(5)
        got = b""
        while True:
            chunk = sock.recv(1024)
            if not chunk:
                break
            got += chunk
        self.assertEqual(got, b"LATE:ping")
        sock.close()

    def test_stop_with_an_open_tunnel_returns_at_once_and_ends_it(self) -> None:
        status, sock = self._tunnel("127.0.0.1", self.target.server_port)
        self.assertEqual(status, 200)
        started = time.monotonic()
        self.relay.stop()
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertFalse(self.relay._thread.is_alive())
        sock.settimeout(2)
        self.assertEqual(sock.recv(100), b"")
        sock.close()


if __name__ == "__main__":
    unittest.main()
