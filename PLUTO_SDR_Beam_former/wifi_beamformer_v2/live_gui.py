"""Local-only browser GUI for continuous Pluto/Phaser RX measurements."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
from urllib.parse import urlsplit, parse_qs
import webbrowser

from live_engine import LiveEngine


def create_server(engine, port=8765):
    token = secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, content, mime='application/json; charset=utf-8'):
            data = content.encode('utf-8') if isinstance(content, str) else content
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.end_headers()
            try: self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError): pass

        def host_ok(self):
            return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')

        def do_GET(self):
            if not self.host_ok():
                return self.send(403, '{}')
            url = urlsplit(self.path)
            assets = {'/improvements':('V2_IMPROVEMENTS.html','text/html; charset=utf-8'), '/phase-guide':('PHASE_SWEEP.html','text/html; charset=utf-8'), '/live_view.js':('live_view.js','text/javascript; charset=utf-8'),
                      '/guide':('GUI_GUIDE.html','text/html; charset=utf-8')}
            if url.path in assets:
                name, mime = assets[url.path]
                return self.send(200, (Path(__file__).parent/name).read_bytes(), mime)
            if url.path == '/':
                page = (Path(__file__).parent/'live_gui.html').read_text(encoding='utf-8').replace('__TOKEN__', token)
                return self.send(200, page, 'text/html; charset=utf-8')
            if url.path == '/api/state':
                try:
                    q = parse_qs(url.query)
                    state = engine.snapshot(q.get('view', ['mean'])[0], int(q.get('angle', ['0'])[0]), int(q.get('frequency', ['0'])[0]))
                    return self.send(200, json.dumps(state, ensure_ascii=False, allow_nan=False))
                except (ValueError, OverflowError) as exc:
                    return self.send(400, json.dumps({'error':str(exc)}))
            self.send(404, '{}')

        def do_POST(self):
            if not self.host_ok() or self.headers.get('X-Control-Token') != token:
                return self.send(403, '{}')
            origin = self.headers.get('Origin')
            if origin and origin not in (f'http://127.0.0.1:{self.server.server_port}', f'http://localhost:{self.server.server_port}'):
                return self.send(403, '{}')
            try:
                n = int(self.headers.get('Content-Length', 0))
                if not 0 < n <= 8192: raise ValueError('Invalid request size')
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict): raise ValueError('Invalid request body')
                if self.path == '/api/start': engine.start(body)
                elif self.path == '/api/stop': engine.stop()
                elif self.path == '/api/position': engine.command('position', body.get('label', ''))
                elif self.path == '/api/reference': engine.command('reference', body.get('id', 'current'))
                elif self.path == '/api/save': engine.command('save')
                elif self.path == '/api/move': engine.command('moving')
                elif self.path == '/api/average': engine.command('average',body.get('count'))
                elif self.path == '/api/shutdown':
                    engine.stop()
                    self.send(200, '{"ok":true}')
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                else: return self.send(404, '{}')
                self.send(200, '{"ok":true}')
            except (ValueError, TypeError, OSError) as exc:
                self.send(400, json.dumps({'error':str(exc)}, ensure_ascii=False))
    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--http-port', type=int, default=8765)
    p.add_argument('--no-browser', action='store_true')
    a = p.parse_args()
    engine = LiveEngine()
    server = create_server(engine, a.http_port)
    url = f'http://127.0.0.1:{server.server_port}/'
    print(f'GUI: {url}', flush=True)
    if not a.no_browser: webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        if engine.thread: engine.thread.join(timeout=15)
        server.server_close()


if __name__ == '__main__':
    main()
