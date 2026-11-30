from contextlib import closing
from urllib.parse import urlencode

from tests.support import GuideDocument, GuideHTTPTest


class RevocableIssueTests(GuideHTTPTest):
    def setUp(self):
        super().setUp()
        revision = self.ordinary_cut()
        self.guide = '河岸'
        self.revision_id = revision['id']

    def test_audition_page_offers_revocable_issue(self):
        page = self.audition(self.guide, self.revision_id)
        self.assertIn('revocable-issue-form', page.forms)
        form = page.forms['revocable-issue-form']
        self.assertEqual(form.action, '/revocable-issues')
        self.assertEqual(form.fields['guide'], self.guide)
        self.assertEqual(form.fields['revision'], str(self.revision_id))

    def test_revocable_issue_hidden_from_ordinary_visitor(self):
        issued = self.publish_revocable(self.guide, self.revision_id)
        issue_id = issued['issue']
        self.assertTrue(issued['revocable'])
        # 普通领取页不得显示可撤用稿正文。
        self.expect(404, 'GET', f'/visitor?issue={issue_id}')
        # 普通稿照常。
        ordinary = self.publish(self.guide, self.revision_id)
        page = self.visitor(ordinary['issue'])
        self.assertEqual([row['text'] for row in page.rows], ['船', '岸', '桥', '风'])

    def test_revocable_issue_via_page_form_redirects_to_excerpt(self):
        from http.client import HTTPConnection
        page = self.audition(self.guide, self.revision_id)
        fields = page.forms['revocable-issue-form'].fields
        with closing(HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as client:
            client.request('POST', '/revocable-issues', body=urlencode(fields),
                           headers={'Content-Type': 'application/x-www-form-urlencoded'})
            response = client.getresponse()
            self.assertEqual(response.status, 303)
            self.assertTrue(response.getheader('Location').startswith('/excerpt?issue='))
            response.read()

    def test_ordinary_issue_not_available_for_excerpt(self):
        ordinary = self.publish(self.guide, self.revision_id)
        path = '/excerpt?' + urlencode({'issue': ordinary['issue'], 'start': 0, 'end': 1})
        self.expect(404, 'GET', path)


class ExcerptTests(GuideHTTPTest):
    def setUp(self):
        super().setUp()
        revision = self.ordinary_cut()
        self.guide = '河岸'
        self.revision_id = revision['id']
        self.issue_id = self.publish_revocable(self.guide, self.revision_id)['issue']

    def _excerpt_doc(self, start, end, status=200):
        return GuideDocument(self.excerpt(self.issue_id, start, end, status=status))

    def test_excerpt_landing_and_bounded_form(self):
        landing = GuideDocument(self.expect(200, 'GET', '/excerpt'))
        self.assertIn('excerpt-form', landing.forms)
        bounded = GuideDocument(self.expect(
            200, 'GET', '/excerpt?' + urlencode({'issue': self.issue_id})))
        self.assertIn('excerpt-form', bounded.forms)

    def test_excerpt_returns_only_selected_seconds(self):
        doc = self._excerpt_doc(1, 3)
        rows = [(int(row['data-guide-second']), row['text']) for row in doc.rows]
        self.assertEqual(rows, [(1, '岸'), (2, '桥')])
        heading = doc.publication
        self.assertIsNone(heading)

    def test_integer_half_open_interval_validation(self):
        for start, end in ((2, 2), (-1, 1), (3, 2), (0, 5), ('x', 1), (0, 'y')):
            with self.subTest(start=start, end=end):
                self.excerpt(self.issue_id, start, end, status=400)

    def test_unknown_issue_404(self):
        self.expect(404, 'GET', '/excerpt?' + urlencode({'issue': 99999, 'start': 0, 'end': 1}))

    def test_blocked_response_carries_no_subtitle_body(self):
        self.withdrawal(self.guide, 'R-B', 2, 3)
        doc = self._excerpt_doc(1, 2, status=409)
        # 409 页面没有任何字幕行，只有受限提示。
        self.assertEqual(doc.rows, [])
        self.assertIsNotNone(doc.blocked)
        self.assertEqual(doc.blocked['data-blocked'], '1')

    def test_restriction_any_second_blocks_whole_excerpt(self):
        self.withdrawal(self.guide, 'R-B', 2, 3)
        # [0,2) 含受限源秒 2（导览秒 1），整段受限。
        self.excerpt(self.issue_id, 0, 2, status=409)
        # 不相交区间照常。
        doc = self._excerpt_doc(2, 4)
        self.assertEqual([row['text'] for row in doc.rows], ['桥', '风'])

    def test_withdrawal_validation(self):
        self.withdrawal('未知导览', 'R-B', 2, 3, status=404)
        self.withdrawal(self.guide, 'R-Z', 0, 1, status=400)
        self.withdrawal(self.guide, 'R-B', 2, 9, status=400)
        self.withdrawal(self.guide, 'R-B', 3, 2, status=400)

    def test_withdrawal_status_unknown_404(self):
        self.expect(404, 'GET', '/withdrawals?id=99999')

    def test_withdrawal_covers_later_revocable_issue(self):
        # 先撤用，再发行同导览的可撤用稿：后续稿同样受这笔撤用影响。
        self.withdrawal(self.guide, 'R-B', 2, 3)
        later = self.publish_revocable(self.guide, self.revision_id)
        body = self.excerpt(later['issue'], 1, 2, status=409)
        self.assertNotIn('岸', body)
        self.excerpt(later['issue'], 0, 1, status=200)

    def test_restart_persists_withdrawal(self):
        self.withdrawal(self.guide, 'R-B', 2, 3)
        self.restart()
        self.excerpt(self.issue_id, 1, 2, status=409)
        self.excerpt(self.issue_id, 2, 3, status=200)
