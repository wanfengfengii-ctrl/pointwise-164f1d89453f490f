import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, IncompleteRead, RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.parse import urlencode

from excerpt_lab import BodyGate, http_get, observed_server, seed_revisions
from guide.excerpt.ledger import BOUNCED, DELIVERED, INTERRUPTED
from guide.release.publish import issue
from guide.source.catalog import connect_database


def post_form(port, path, fields):
    with closing(HTTPConnection('127.0.0.1', port, timeout=8)) as client:
        client.request('POST', path, body=urlencode(fields),
                       headers={'Content-Type': 'application/x-www-form-urlencoded'})
        with client.getresponse() as response:
            return response.status, response.read()


class WithdrawalFlightTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix='oral-history-flight-')
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / 'guide.sqlite3'
        with closing(connect_database(self.database)) as connection:
            self.first, self.second = seed_revisions(connection)
            self.issue_one = issue(connection, self.first.guide_id, self.first.id, revocable=True)
            self.issue_two = issue(connection, self.second.guide_id, self.second.id, revocable=True)
        self.guide = self.first.guide_id
        # 第一份的 [1,2)、第二份的 [3,5) 落在 R-B 源秒 [2,3) 撤用区间。
        self.restricted_one = f'/excerpt?issue={self.issue_one.id}&start=1&end=2'
        self.restricted_span = f'/excerpt?issue={self.issue_two.id}&start=3&end=5'
        self.cross_source = f'/excerpt?issue={self.issue_two.id}&start=2&end=4'
        # 第二份 [5,6) 是 R-C 的同字「岸」，同文异源不受限。
        self.same_text_other_source = f'/excerpt?issue={self.issue_two.id}&start=5&end=6'
        self.disjoint = f'/excerpt?issue={self.issue_two.id}&start=0&end=2'

    def _withdraw(self, port):
        status, body = post_form(port, '/withdrawals',
                                 {'guide': self.guide, 'recording_id': 'R-B', 'start': '2', 'end': '3'})
        self.assertEqual(status, 201)
        page = body.decode('utf-8')
        return int(page.split('data-withdrawal="')[1].split('"')[0]), page

    def _attempt_rows(self):
        with closing(connect_database(self.database)) as connection:
            return connection.execute(
                'SELECT id, issue_id, start, end, state, body_started, withdrawal_id '
                'FROM excerpt_attempts ORDER BY id').fetchall()

    def test_provenance_restriction_matrix(self):
        blocked_bodies = []
        with observed_server(self.database, {}) as port:
            withdrawal_id, _ = self._withdraw(port)
            # 第一份 [1,2) 受限，409 且无字幕正文。
            status, body = http_get(port, self.restricted_one)
            self.assertEqual(status, 409)
            blocked_bodies.append(body)
            # 第二份 [3,5) 两段复制引用均受限。
            status, body = http_get(port, self.restricted_span)
            self.assertEqual(status, 409)
            blocked_bodies.append(body)
            # 横跨来源 [2,4) 整段受限。
            status, body = http_get(port, self.cross_source)
            self.assertEqual(status, 409)
            blocked_bodies.append(body)
            # 同文异源不受限。
            status, body = http_get(port, self.same_text_other_source)
            self.assertEqual(status, 200)
            self.assertIn('岸'.encode(), body)
            # 相邻的「船」[2,3) 不受限。
            status, body = http_get(port, f'/excerpt?issue={self.issue_two.id}&start=2&end=3')
            self.assertEqual(status, 200)
            self.assertIn('船'.encode(), body)
            # 不相交摘读照常返回。
            status, body = http_get(port, self.disjoint)
            self.assertEqual(status, 200)
            self.assertIn('桥'.encode(), body)
        # 所有受限响应都不含摘读字幕正文。
        for body in blocked_bodies:
            self.assertNotIn('岸'.encode(), body)
        rows = self._attempt_rows()
        self.assertTrue(rows)
        # 受限摘读全部退回，放行摘读全部交付，不存在悬挂的在途记录。
        self.assertTrue(all(row[4] in (BOUNCED, DELIVERED) for row in rows))
        self.assertEqual(
            sorted(row[4] for row in rows),
            sorted([BOUNCED] * len(blocked_bodies) + [DELIVERED, DELIVERED, DELIVERED]),
        )

    def test_part_gate_delivers_in_flight_then_completes(self):
        gate = BodyGate('part')
        with observed_server(self.database, {'hold': gate}) as port, ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(http_get, port, self.restricted_one, observe='hold')
            self.assertTrue(gate.reached.wait(5))
            self.assertEqual(sum(map(len, gate.chunks)), 1)
            withdrawal_id, register_page = self._withdraw(port)
            self.assertIn('待完成', register_page)
            # 旧页面重新请求受限范围：409 且无摘读字幕。
            status, body = http_get(port, self.restricted_one)
            self.assertEqual((status, '岸'.encode() in body), (409, False))
            # 不相交摘读等待期间照常。
            status, body = http_get(port, self.disjoint)
            self.assertEqual(status, 200)
            # 仍可能续写，进度必须是待完成。
            status, page = http_get(port, f'/withdrawals?id={withdrawal_id}')
            self.assertIn('待完成', page.decode())
            gate.release()
            status, body = held.result(timeout=8)
            self.assertEqual(status, 200)
            self.assertIn('岸'.encode(), body)
            self.assertTrue(gate.finished.wait(5))
            # 写完后才可显示完成。
            status, page = http_get(port, f'/withdrawals?id={withdrawal_id}')
            self.assertIn('完成', page.decode())
            self.assertNotIn('待完成', page.decode())
        states = {row[4] for row in self._attempt_rows()}
        self.assertIn(DELIVERED, states)
        # 在途受限摘读登记撤用时已挂到撤用号上，馆员可凭撤用号查到它。
        linked = [row for row in self._attempt_rows() if row[6] == withdrawal_id]
        self.assertEqual(len(linked), 1)
        row = linked[0]
        self.assertEqual((row[1], row[2], row[3]), (self.issue_one.id, 1, 2))
        self.assertEqual(row[4], DELIVERED)
        self.assertEqual(row[5], 1)

    def test_before_gate_can_bounce_before_any_body(self):
        gate = BodyGate('before')
        with observed_server(self.database, {'hold': gate}) as port, ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(http_get, port, self.restricted_one, observe='hold')
            self.assertTrue(gate.reached.wait(5))
            self.assertEqual(sum(map(len, gate.chunks)), 0)
            withdrawal_id, _ = self._withdraw(port)
            gate.release()
            # 状态行已发出、正文一字未写：不交付正文并断开连接。
            with self.assertRaises((RemoteDisconnected, IncompleteRead)):
                held.result(timeout=8)
            self.assertTrue(gate.finished.wait(5))
            status, page = http_get(port, f'/withdrawals?id={withdrawal_id}')
            self.assertIn('完成', page.decode())
        latest = self._attempt_rows()[-1]
        self.assertEqual(latest[4], BOUNCED)
        self.assertEqual(latest[5], 0)

    def test_before_gate_disconnect_bounces_without_body(self):
        gate = BodyGate('before')
        with observed_server(self.database, {'hold': gate}) as port, ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(http_get, port, self.restricted_one, observe='hold')
            self.assertTrue(gate.reached.wait(5))
            withdrawal_id, _ = self._withdraw(port)
            gate.release(disconnect=True)
            with self.assertRaises((RemoteDisconnected, IncompleteRead)):
                held.result(timeout=8)
            self.assertTrue(gate.finished.wait(5))
            status, page = http_get(port, f'/withdrawals?id={withdrawal_id}')
            self.assertIn('完成', page.decode())
        latest = self._attempt_rows()[-1]
        self.assertEqual((latest[4], latest[5]), (BOUNCED, 0))

    def test_part_gate_disconnect_keeps_written_byte(self):
        gate = BodyGate('part')
        with observed_server(self.database, {'hold': gate}) as port, ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(http_get, port, self.restricted_one, observe='hold')
            self.assertTrue(gate.reached.wait(5))
            withdrawal_id, _ = self._withdraw(port)
            gate.release(disconnect=True)
            with self.assertRaises((RemoteDisconnected, IncompleteRead)):
                held.result(timeout=8)
            self.assertTrue(gate.finished.wait(5))
            status, page = http_get(port, f'/withdrawals?id={withdrawal_id}')
            self.assertIn('完成', page.decode())
        # 已写入网络的字节不追回：该摘读记为中断而非退回。
        target = next(row for row in self._attempt_rows() if row[6] == withdrawal_id)
        self.assertEqual(target[4], INTERRUPTED)
        self.assertEqual(target[5], 1)

    def test_status_persists_across_restart(self):
        gate = BodyGate('part')
        with observed_server(self.database, {'hold': gate}) as port, ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(http_get, port, self.restricted_one, observe='hold')
            self.assertTrue(gate.reached.wait(5))
            withdrawal_id, _ = self._withdraw(port)
            gate.release()
            held.result(timeout=8)
        # 服务重开：凭原撤用号查询，受限摘读仍须拦住。
        with observed_server(self.database, {}) as port:
            status, page = http_get(port, f'/withdrawals?id={withdrawal_id}')
            self.assertEqual(status, 200)
            self.assertIn('完成', page.decode())
            status, body = http_get(port, self.restricted_one)
            self.assertEqual((status, '岸'.encode() in body), (409, False))
            status, body = http_get(port, self.disjoint)
            self.assertEqual(status, 200)


if __name__ == '__main__':
    unittest.main()
