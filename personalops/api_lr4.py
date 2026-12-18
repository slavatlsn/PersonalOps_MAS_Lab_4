"""Local JSON Mock API and minimal comparison interface (standard library)."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .faults import FAULT_CASES, FAULTS, inputs
from .resilience import MODES, run
from .scenarios import CASES
from .verify import audit


class Handler(BaseHTTPRequestHandler):
    def send_body(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def json_body(self, data, status=200):
        self.send_body(json.dumps(data, ensure_ascii=False).encode(),
                       'application/json; charset=utf-8', status)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        try:
            if url.path == '/':
                self.send_body(Path(__file__).with_name('lr4.html').read_bytes(),
                               'text/html; charset=utf-8')
                return
            if url.path == '/health':
                self.json_body({'status':'ok', 'mock':True})
                return
            if url.path == '/mock/profiles':
                self.json_body({'scenarios':CASES,'faults':FAULT_CASES,'modes':MODES})
                return
            if url.path not in ('/mock/events', '/run', '/compare'):
                self.json_body({'error':'not found'}, 404)
                return
            fault = q.get('fault',['clean'])[0]
            case = q.get('scenario',[FAULT_CASES.get(fault,'overlap')])[0]
            seed = int(q.get('seed',['42'])[0])
            if not 0 <= seed <= 1_000_000 or fault not in FAULTS or case not in CASES:
                raise ValueError('invalid scenario, fault or seed')
            if url.path == '/mock/events':
                self.json_body({'events':inputs(case,seed,fault), 'fault':fault})
                return
            modes = MODES if url.path == '/compare' else (q.get('mode',['protected'])[0],)
            if any(m not in MODES for m in modes):
                raise ValueError('invalid mode')
            results = {}
            for mode in modes:
                r = run(mode,case,seed,fault)
                results[mode] = {**r,'audit':audit(r)}
            self.json_body(results if url.path=='/compare' else results[modes[0]])
        except ValueError as exc:
            self.json_body({'error':str(exc)},400)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8080)
    args = p.parse_args()
    with ThreadingHTTPServer((args.host,args.port), Handler) as server:
        print(f'http://{args.host}:{args.port}',flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
