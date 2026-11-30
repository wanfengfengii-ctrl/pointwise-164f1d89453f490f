'''Loopback transport controls and sample cuts for the visitor workbench.'''
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from socket import SHUT_WR
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch
from urllib.parse import urlencode

from demo import initialize_samples
from guide.audition.http import GuideRequestHandler, make_server, serve
from guide.edit.revision import revise
from guide.release.publish import issue
from guide.source.catalog import connect_database
from guide.source.register import ingest
from tests.support import GuideDocument


class BodyGate:
    def __init__(self, phase):
        if phase not in ('before', 'part'):
            raise ValueError('phase must be before or part')
        self.phase = phase
        self.reached = Event()
        self.finished = Event()
        self.chunks = []
        self._resume = Event()
        self.disconnect = False

    def release(self, *, disconnect=False):
        if not self._resume.is_set():
            self.disconnect = disconnect
            self._resume.set()

    def wait_for_release(self):
        self.reached.set()
        if not self._resume.wait(10):
            raise TimeoutError('fixture did not release response write')


class ObservedWriter:
    def __init__(self, writer, connection, gate):
        self.writer = writer
        self.connection = connection
        self.gate = gate
        self.in_headers = True

    def write(self, data):
        if self.in_headers:
            if data.endswith(b'\r\n\r\n'):
                self.in_headers = False
            return self.writer.write(data)
        if not data or self.gate.reached.is_set():
            return self.write_body(data)
        split = 1 if self.gate.phase == 'part' and len(data) > 1 else 0
        if split:
            self.write_body(data[:split])
        self.gate.wait_for_release()
        if self.gate.disconnect:
            self.connection.shutdown(SHUT_WR)
        return split + self.write_body(data[split:])

    def write_body(self, data):
        count = self.writer.write(data)
        if count:
            self.gate.chunks.append(bytes(data[:count]))
        return count

    def __getattr__(self, name):
        return getattr(self.writer, name)


@contextmanager
def observed_server(database, gates):
    with make_server(database) as server:
        original_get = GuideRequestHandler.do_GET

        def observed_get(handler):
            if handler.server is not server:
                return original_get(handler)
            gate = gates.get(handler.headers.get('X-Excerpt-Lab'))
            if gate is None:
                return original_get(handler)
            writer = handler.wfile
            handler.wfile = ObservedWriter(writer, handler.connection, gate)
            try:
                return original_get(handler)
            finally:
                handler.wfile = writer
                gate.finished.set()

        with patch.object(GuideRequestHandler, 'do_GET', observed_get):
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
            worker.start()
            try:
                yield server.server_port
            finally:
                for gate in gates.values():
                    gate.release()
                server.shutdown()
                worker.join(timeout=5)
                if worker.is_alive():
                    raise RuntimeError('fixture HTTP server failed to stop')


def http_get(port, path, *, observe=None):
    headers = {} if observe is None else {'X-Excerpt-Lab': observe}
    with closing(HTTPConnection('127.0.0.1', port, timeout=8)) as client:
        client.request('GET', path, headers=headers)
        with client.getresponse() as response:
            return response.status, response.read()


def seed_revisions(connection):
    first = initialize_samples(connection)
    by_recording = {entry.recording_id: entry.id for entry in first.occurrences}
    original = by_recording['R-B']
    ingest(connection, 'R-C', 'C-01', 1, {'0': '岸'})
    second = revise(connection, first.guide_id, first.id, [
        {'occurrence_id': by_recording['R-A']},
        {'occurrence_id': original},
        {'copy_of': original, 'pieces': [[2, 3]]},
        {'recording_id': 'R-C', 'pieces': [[0, 1]]},
    ])
    return first, second


def visitor_lines(response):
    status, body = response
    if status != 200:
        raise RuntimeError(f'ordinary visitor HTTP status {status}')
    document = GuideDocument(body.decode('utf-8'))
    return [row['text'] for row in document.rows]


def post_form(port, path, fields):
    with closing(HTTPConnection('127.0.0.1', port, timeout=8)) as client:
        client.request('POST', path, body=urlencode(fields),
                       headers={'Content-Type': 'application/x-www-form-urlencoded'})
        with client.getresponse() as response:
            return response.status, response.read()


def check_withdrawal_flow():
    with TemporaryDirectory(prefix='oral-history-withdrawal-') as directory:
        database = Path(directory) / 'guide.sqlite3'
        with closing(connect_database(database)) as connection:
            first, second = seed_revisions(connection)
            guide = first.guide_id
            revocable_one = issue(connection, guide, first.id, revocable=True)
            revocable_two = issue(connection, guide, second.id, revocable=True)
            ordinary = issue(connection, guide, first.id)
        restricted = f'/excerpt?issue={revocable_one.id}&start=1&end=2'
        with observed_server(database, {}) as port:
            # 普通领取页不显示可撤用稿。
            status, _ = http_get(port, f'/visitor?issue={revocable_one.id}')
            if status != 404:
                raise RuntimeError('可撤用稿不得出现在普通访客入口')
            if visitor_lines(http_get(port, f'/visitor?issue={ordinary.id}')) != ['船', '岸', '桥', '风']:
                raise RuntimeError('普通访客稿被改动')
            # 撤用前摘读可领。
            status, body = http_get(port, restricted)
            if status != 200 or '岸'.encode() not in body:
                raise RuntimeError('撤用前的受限范围摘读应可交付')
            status, page = post_form(port, '/withdrawals',
                                     {'guide': guide, 'recording_id': 'R-B', 'start': '2', 'end': '3'})
            if status != 201 or '完成'.encode() not in page:
                raise RuntimeError('撤用登记未受理或未给出完成进度（无在途摘读）')
            withdrawal_id = int(page.decode('utf-8').split('data-withdrawal="')[1].split('"')[0])
            # 受理后新到的受限摘读：409，且响应不含正文。
            status, body = http_get(port, restricted)
            if status != 409 or '岸'.encode() in body or b'data-blocked' not in body:
                raise RuntimeError('受限摘读须返回无正文的 409')
            # 同文异源、不相交摘读照常。
            status, body = http_get(port, f'/excerpt?issue={revocable_two.id}&start=5&end=6')
            if status != 200 or '岸'.encode() not in body:
                raise RuntimeError('同文异源摘读不应受限')
            status, body = http_get(port, f'/excerpt?issue={revocable_two.id}&start=0&end=2')
            if status != 200 or '桥'.encode() not in body:
                raise RuntimeError('不相交摘读应照常返回')
            status, body = http_get(port, f'/withdrawals?id={withdrawal_id}')
            if status != 200 or '完成'.encode() not in body:
                raise RuntimeError('无在途连接时撤用应显示完成')
        print(f'撤用号 {withdrawal_id}：受限摘读 409 无正文，同文异源与不相交摘读照常，普通入口隐藏可撤用稿')


def check_fixture():
    with TemporaryDirectory(prefix='oral-history-excerpt-lab-') as directory:
        database = Path(directory) / 'guide.sqlite3'
        with closing(connect_database(database)) as connection:
            first, second = seed_revisions(connection)
            original = issue(connection, first.guide_id, first.id)
            revised = issue(connection, second.guide_id, second.id)
        original_path = f'/visitor?issue={original.id}'
        revised_path = f'/visitor?issue={revised.id}'
        for phase, bytes_at_pause in (('before', 0), ('part', 1)):
            gate = BodyGate(phase)
            with observed_server(database, {'hold': gate}) as port, ThreadPoolExecutor(max_workers=1) as pool:
                held = pool.submit(http_get, port, original_path, observe='hold')
                try:
                    if not gate.reached.wait(5):
                        raise RuntimeError('ordinary response did not reach the write gate')
                    if sum(map(len, gate.chunks)) != bytes_at_pause:
                        raise RuntimeError('wrong number of bytes at write gate')
                    lines = visitor_lines(http_get(port, revised_path))
                    if lines != ['桥', '风', '船', '岸', '岸', '岸']:
                        raise RuntimeError(f'wrong reordered visitor text {lines!r}')
                finally:
                    gate.release()
                response = held.result(timeout=8)
                if visitor_lines(response) != ['船', '岸', '桥', '风']:
                    raise RuntimeError('ordinary visitor text changed during the pause')
                if not gate.finished.wait(5) or b''.join(gate.chunks) != response[1]:
                    raise RuntimeError('recorded writes differ from the HTTP response')
            print(f'普通稿 {original.id} 在正文写出 {bytes_at_pause} 字节时暂停，稿 {revised.id} 同时读出：' + '、'.join(lines))


def main():
    parser = argparse.ArgumentParser(description='访客摘读样例与 HTTP 写出夹具')
    commands = parser.add_subparsers(dest='command', required=True)
    start = commands.add_parser('serve', help='启动浏览器工作台')
    start.add_argument('--host', choices=['127.0.0.1'], default='127.0.0.1')
    start.add_argument('--port', type=int, default=8765)
    start.add_argument('--db', type=Path, default=Path('guide.sqlite3'))
    commands.add_parser('check', help='检查普通稿与环回写出夹具')
    args = parser.parse_args()
    if args.command == 'check':
        check_fixture()
        check_withdrawal_flow()
        return
    with closing(connect_database(args.db)) as connection:
        initialize_samples(connection)
    serve(args.db, args.port)


if __name__ == '__main__':
    main()
