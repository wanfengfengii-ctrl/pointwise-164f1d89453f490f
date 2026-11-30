import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from functools import partial
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import SHUT_WR
from urllib.parse import parse_qsl, urlencode, urlsplit

from guide.audition.forms import mark, render_mark_result
from guide.audition.page import open_audition, render_audition
from guide.audition.selection import InvalidSelection
from guide.audition.session import AuditionSessions
from guide.edit.repository import RevisionStore
from guide.edit.revision import GuideNotFound, RevisionNotFound, revise
from guide.edit.validate import InvalidCut
from guide.excerpt import presentation as excerpt_view
from guide.excerpt.delivery import (
    BOUNCED, ExcerptNotRevocable, begin_excerpt, excerpt_lines,
    finish_attempt, load_revocable_issue, parse_selection,
)
from guide.excerpt.guarded import ExcerptBlocked, GuardedBodyWriter
from guide.excerpt.ledger import DELIVERED, ExcerptLedger, INTERRUPTED
from guide.excerpt.restriction import blocking_withdrawal
from guide.release.archive import ReleaseArchive
from guide.release.presentation import render_visitor_guide
from guide.release.publish import issue
from guide.release.reader import IssueNotFound, read
from guide.review.ledger import MarkLedger
from guide.review.presentation import render_worklist
from guide.review.worklist import worklist
from guide.source.catalog import RecordingCatalog, connect_database, write_transaction
from guide.source.register import RecordingConflict, ingest
from guide.source.validate import InvalidRecording
from guide.withdraw.ledger import InvalidWithdrawal, WithdrawalLedger
from guide.withdraw.register import register_withdrawal, withdrawal_status

STYLE_FILE = Path(__file__).resolve().parents[2] / 'static' / 'guide.css'
FORM_TYPE = 'application/x-www-form-urlencoded'

HTML_PATHS = {'/', '/audition', '/marks', '/worklist', '/visitor', '/excerpt',
              '/withdrawals', '/withdrawals/form'}


class BadRequest(ValueError):
    pass


def initialize_database(connection):
    with write_transaction(connection):
        for owner in (RecordingCatalog, RevisionStore, AuditionSessions, MarkLedger,
                      ReleaseArchive, WithdrawalLedger, ExcerptLedger):
            owner(connection).create_schema()
        # 服务重开时，上一轮仍在途的摘读连接已不可能继续写出。
        ExcerptLedger(connection).recover_interrupted()


def _fields(encoded):
    try:
        pairs = parse_qsl(encoded, keep_blank_values=True, strict_parsing=True, errors='strict')
    except ValueError as error:
        raise BadRequest('参数编码无效') from error
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise BadRequest('同名参数不能重复提交')
    return fields


def _require(fields, *keys):
    if not isinstance(fields, dict) or set(fields) != set(keys):
        raise BadRequest('提交须包含这些字段：' + '、'.join(keys))
    return [fields[key] for key in keys]


def _identifier(raw):
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
        raise BadRequest('编号须为正整数')
    result = int(raw)
    if not 0 < result < 2**63:
        raise BadRequest('编号须为有效的正整数')
    return result


def _home(connection):
    links = []
    for guide_id, revision_id in RevisionStore(connection).current_guides():
        audition = escape(urlencode({'guide': guide_id, 'revision': revision_id}))
        review = escape(urlencode({'guide': guide_id}))
        links.append(f'<li><a href="/audition?{audition}">{escape(guide_id)} · 试听修订 {revision_id}</a>'
                     f' <a href="/worklist?{review}">核对清单</a></li>')
    guides = '<ul>' + ''.join(links) + '</ul>' if links else '<p>尚未建立导览剪辑。</p>'
    return (
        '<h1>口述史展导览字幕</h1>' + guides
        + '<form action="/visitor" method="get"><label>发布号 '
        '<input type="number" name="issue" min="1" step="1" required></label>'
        '<button type="submit">查普通访客稿</button></form>'
        '<p><a href="/excerpt">访客摘读（可撤用稿）</a> · '
        '<a href="/withdrawals/form">字幕撤用登记</a></p>'
    )


class GuideRequestHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, database, **kwargs):
        self.database = database
        super().__init__(*args, **kwargs)

    def setup(self):
        super().setup()
        self.wfile = GuardedBodyWriter(self.wfile)

    def do_GET(self):
        self._dispatch(self._get)

    def do_POST(self):
        self._dispatch(self._post)

    def _dispatch(self, route):
        try:
            url = urlsplit(self.path)
        except ValueError:
            self._json(400, {'error': '请求地址无效'})
            return
        wants_html = url.path in HTML_PATHS
        wants_html = wants_html or (url.path in {'/issues', '/revocable-issues'}
                                    and self.headers.get_content_type() == FORM_TYPE)
        try:
            with closing(connect_database(self.database)) as connection:
                route(connection, url.path, _fields(url.query))
        except (GuideNotFound, RevisionNotFound, IssueNotFound, ExcerptNotRevocable, LookupError) as error:
            self._error(404, str(error), wants_html)
        except RecordingConflict as error:
            self._error(409, str(error), wants_html)
        except InvalidSelection as error:
            self._html(400, '未登记待核', render_mark_result(error=str(error)))
        except (InvalidRecording, InvalidCut, BadRequest, InvalidWithdrawal,
                json.JSONDecodeError, UnicodeDecodeError) as error:
            self._error(400, str(error), wants_html)
        except sqlite3.Error:
            self._error(500, '存储操作未完成', wants_html)

    def _get(self, connection, path, query):
        if path == '/':
            self._html(200, '口述史展导览字幕', _home(connection))
        elif path == '/style.css':
            self._send(200, 'text/css; charset=utf-8', STYLE_FILE.read_bytes())
        elif path == '/recordings':
            self._json(200, {'recording_ids': RecordingCatalog(connection).ids()})
        elif path == '/revisions':
            guide_id, = _require(query, 'guide')
            store = RevisionStore(connection)
            with write_transaction(connection):
                head = store.current_id(guide_id)
                if head is None:
                    raise GuideNotFound('未找到导览')
                ids = store.ids(guide_id)
            self._json(200, {'current': head, 'revisions': ids})
        elif path == '/audition':
            guide_id, revision = _require(query, 'guide', 'revision')
            self._html(200, '试听核对', render_audition(open_audition(connection, guide_id, _identifier(revision))))
        elif path == '/worklist':
            guide_id, = _require(query, 'guide')
            self._html(200, '待核清单', render_worklist(guide_id, worklist(connection, guide_id)))
        elif path == '/visitor':
            number, = _require(query, 'issue')
            self._html(200, '展厅访客字幕', render_visitor_guide(read(connection, _identifier(number))))
        elif path == '/excerpt':
            self._excerpt(connection, query)
        elif path == '/withdrawals/form':
            _require(query)
            self._html(200, '字幕撤用登记', excerpt_view.render_withdrawal_form())
        elif path == '/withdrawals':
            self._withdrawal_status(connection, query)
        else:
            self._json(404, {'error': '未找到请求入口'})

    def _post(self, connection, path, query):
        if query:
            raise BadRequest('提交参数须位于请求正文')
        if path == '/recordings':
            arguments = _require(self._json_body(), 'recording_id', 'accession', 'duration', 'subtitles')
            recording = ingest(connection, *arguments)
            self._json(200, {'recording_id': recording.id, 'accession': recording.accession, 'duration': recording.duration})
        elif path == '/revisions':
            arguments = _require(self._json_body(), 'guide', 'base_revision', 'occurrences')
            self._json(201, asdict(revise(connection, *arguments)))
        elif path == '/marks':
            record = mark(connection, self._form_body())
            self._html(201, '已登记待核', render_mark_result(record))
        elif path == '/issues':
            self._publish(connection, revocable=False)
        elif path == '/revocable-issues':
            self._publish(connection, revocable=True)
        elif path == '/withdrawals':
            self._register_withdrawal(connection)
        else:
            self._json(404, {'error': '未找到请求入口'})

    def _publish(self, connection, *, revocable):
        if self.headers.get_content_type() == FORM_TYPE:
            guide_id, revision = _require(self._form_body(), 'guide', 'revision')
            publication = issue(connection, guide_id, _identifier(revision), revocable=revocable)
            location = f'/excerpt?issue={publication.id}' if revocable else f'/visitor?issue={publication.id}'
            self._send(303, 'text/plain; charset=utf-8', b'', location=location)
            return
        guide_id, revision = _require(self._json_body(), 'guide', 'revision')
        publication = issue(connection, guide_id, revision, revocable=revocable)
        self._json(201, {'issue': publication.id, 'guide': publication.guide_id,
                         'revision': publication.revision_id, 'revocable': revocable})

    def _excerpt(self, connection, query):
        if not query:
            self._html(200, '访客摘读', excerpt_view.render_excerpt_form())
            return
        if set(query) == {'issue'}:
            publication = load_revocable_issue(connection, _identifier(query['issue']))
            self._html(200, '访客摘读', excerpt_view.render_excerpt_form(publication))
            return
        issue_raw, start_raw, end_raw = _require(query, 'issue', 'start', 'end')
        publication = load_revocable_issue(connection, _identifier(issue_raw))
        selection = parse_selection(start_raw, end_raw, len(publication.subtitles))
        order, blocked = begin_excerpt(connection, publication, selection)
        if blocked is not None:
            # 受理后到达的受限摘读：409，响应不含摘读正文。
            self._html(409, '摘读受限', excerpt_view.render_blocked(None, blocked, started=False))
            return
        self._deliver_excerpt(connection, order)

    def _deliver_excerpt(self, connection, order):
        attempt_id = order.attempt_id

        def before_first_body():
            # 首个非空正文块写出前复查撤用：受理后到达的撤用在此时拦截。
            withdrawal = blocking_withdrawal(
                connection, order.publication.guide_id, order.source_map,
                order.selection.start, order.selection.end,
            )
            if withdrawal is not None:
                raise ExcerptBlocked(withdrawal)

        def after_first_body():
            # 正文已实际写入网络，此后该摘读只能交付，不再可能退回。
            with write_transaction(connection):
                ExcerptLedger(connection).mark_body_started(attempt_id)

        self.wfile.arm(before_first_body, after_first_body)
        try:
            self._html(200, '访客摘读', excerpt_view.render_excerpt(
                order, excerpt_lines(order.publication, order.selection)))
        except ExcerptBlocked as blocked:
            self.wfile.disarm()
            finish_attempt(connection, attempt_id, BOUNCED)
            if self.wfile.in_headers:
                # 状态行尚未发出：返回完整的 409 拒绝页，且不含摘读正文。
                self._html(409, '摘读受限',
                           excerpt_view.render_blocked(order, blocked.args[0], started=False))
            else:
                # 状态行/响应头已在网络上，无法再改写状态码：不写任何正文，
                # 直接关闭连接（已发出的头不追回，正文确定未写出）。
                self.close_connection = True
                try:
                    self.wfile.writer.flush()
                    self.connection.shutdown(SHUT_WR)
                except OSError:
                    pass
            return
        except (BrokenPipeError, ConnectionResetError, OSError):
            finish_attempt(connection, attempt_id, _interrupted_or_bounced(connection, attempt_id))
            return
        finish_attempt(connection, attempt_id, DELIVERED)

    def _register_withdrawal(self, connection):
        if self.headers.get_content_type() == FORM_TYPE:
            guide_id, recording_id, start, end = _require(
                self._form_body(), 'guide', 'recording_id', 'start', 'end')
            record = register_withdrawal(connection, guide_id, recording_id,
                                         _interval_integer(start), _interval_integer(end))
            self._html(201, '撤用已登记', self._withdrawal_document(connection, record))
            return
        guide_id, recording_id, start, end = _require(
            self._json_body(), 'guide', 'recording_id', 'start', 'end')
        record = register_withdrawal(connection, guide_id, recording_id, start, end)
        self._json(201, {'withdrawal': record.id, 'guide': record.guide_id,
                         'recording_id': record.recording_id, 'start': record.start, 'end': record.end})

    def _withdrawal_status(self, connection, query):
        number, = _require(query, 'id')
        record = withdrawal_status(connection, _identifier(number))
        self._html(200, '撤用进度', self._withdrawal_document(connection, record))

    def _withdrawal_document(self, connection, record):
        ledger = ExcerptLedger(connection)
        attempts = ledger.for_withdrawal(record.id)
        return excerpt_view.render_withdrawal_status(record, attempts,
                                                      pending=ledger.has_running_for(record.id))

    def _body(self, content_type):
        if self.headers.get_content_type() != content_type:
            raise BadRequest(f'请求正文须使用 {content_type}')
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError as error:
            raise BadRequest('需要有效的正文长度') from error
        if length < 0:
            raise BadRequest('正文长度不能为负数')
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise BadRequest('请求正文不完整')
        return raw.decode('utf-8')

    def _json_body(self):
        return json.loads(self._body('application/json'))

    def _form_body(self):
        return _fields(self._body(FORM_TYPE))

    def _error(self, status, message, wants_html):
        if wants_html:
            self._html(status, '请求未完成', f'<h1>请求未完成</h1><p role="alert">{escape(message)}</p>')
        else:
            self._json(status, {'error': message})

    def _html(self, status, title, content):
        body = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f'<title>{escape(title)}</title><link rel="stylesheet" href="/style.css"></head>'
                '<body><nav><a href="/">口述史展</a></nav>'
                f'<main>{content}</main></body></html>')
        self._send(status, 'text/html; charset=utf-8', body.encode('utf-8'))

    def _json(self, status, document):
        self._send(status, 'application/json; charset=utf-8', json.dumps(document, ensure_ascii=False).encode('utf-8'))

    def _send(self, status, content_type, body, *, location=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if location is not None:
            self.send_header('Location', location)
        self.end_headers()
        self.wfile.write(body)


def _interval_integer(raw):
    if not isinstance(raw, str) or not raw.lstrip('-').isdecimal():
        raise InvalidWithdrawal('源秒区间须为整数')
    try:
        return int(raw)
    except ValueError as error:
        raise InvalidWithdrawal('提交的整数超出支持范围') from error


def _interrupted_or_bounced(connection, attempt_id):
    # 连接断开时：正文已开始写出即中断交付（已写入字节不追回），否则退回。
    attempt = ExcerptLedger(connection).get(attempt_id)
    return INTERRUPTED if attempt is not None and attempt.body_started else BOUNCED


def make_server(database, port=0):
    with closing(connect_database(database)) as connection:
        initialize_database(connection)
    handler = partial(GuideRequestHandler, database=database)
    return ThreadingHTTPServer(('127.0.0.1', port), handler)


def serve(database, port=8765):
    with make_server(database, port) as server:
        print(f'http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
