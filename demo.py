import argparse
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from guide.audition.forms import mark
from guide.audition.http import initialize_database, serve
from guide.audition.page import open_audition
from guide.edit.repository import RevisionStore
from guide.edit.revision import read_revision, revise
from guide.excerpt.delivery import begin_excerpt, excerpt_lines, load_revocable_issue, parse_selection
from guide.excerpt.ledger import ExcerptLedger
from guide.excerpt.restriction import blocking_withdrawal
from guide.release.archive import ReleaseArchive
from guide.release.publish import issue
from guide.release.reader import read
from guide.review.worklist import worklist
from guide.source.catalog import connect_database, write_transaction
from guide.source.register import ingest
from guide.withdraw.register import register_withdrawal

SAMPLE_FILE = Path(__file__).resolve().parent / 'samples' / 'guide.json'


def initialize_samples(connection):
    sample = json.loads(SAMPLE_FILE.read_text(encoding='utf-8'))
    initialize_database(connection)
    with write_transaction(connection):
        for recording in sample['recordings']:
            ingest(connection, **recording)
        guide_id = sample['guide']
        current = RevisionStore(connection).current_id(guide_id)
        if current is None:
            revision = revise(connection, guide_id, None, sample['occurrences'])
        else:
            revision = read_revision(connection, guide_id, current)
    return revision


def run_demo():
    with TemporaryDirectory(prefix='oral-history-demo-') as directory:
        database = Path(directory) / 'guide.sqlite3'
        with closing(connect_database(database)) as connection:
            revision = initialize_samples(connection)
            page = open_audition(connection, revision.guide_id, revision.id)
            mark(connection, {'page_id': str(page.context.id), 'start': '1', 'end': '2'})
            entries = worklist(connection, revision.guide_id)
            issued = issue(connection, revision.guide_id, revision.id)
            audition = [row.text for row in page.rows]
            evidence = [[item.coverage.recording_id, line.second, line.text]
                        for item in entries for line in item.subtitles]
        with closing(connect_database(database)) as connection:
            archived = read(connection, issued.id)
        visitor = [line.text for line in archived.subtitles]
        expected = {'audition': ['船', '岸', '桥', '风'], 'worklist': [['R-B', 2, '岸']]}
        expected_visitor = ['船', '待核', '桥', '风']
        actual = {'audition': audition, 'worklist': evidence}
        if actual != expected or visitor != expected_visitor or archived != issued:
            raise RuntimeError(f'样例核对失败：{actual!r}，访客稿 {visitor!r}')
        print(f'{revision.guide_id}，修订 {revision.id}，发布 {issued.id}')
        for line in archived.subtitles:
            print(f'{line.second} 秒  {line.text}')
        print('POINTWISE_SCENARIO ' + json.dumps({
            'case_id': 'publish_ok',
            'input': {'fixture': 'samples/guide.json', 'selection': [1, 2]},
            'expected': expected,
            'actual': actual,
            'downstream_expected': expected_visitor,
            'downstream_actual': visitor,
            'code_paths': ['guide/audition/selection.py', 'guide/review/worklist.py',
                           'guide/release/publish.py', 'guide/release/reader.py'],
            'oracle': '手算 R-B 的源秒 1、2 与 R-A 的源秒 0、1，只替换试听秒 1',
        }, ensure_ascii=False))


def run_withdrawal_demo():
    with TemporaryDirectory(prefix='oral-history-withdraw-demo-') as directory:
        database = Path(directory) / 'guide.sqlite3'
        with closing(connect_database(database)) as connection:
            revision = initialize_samples(connection)
            guide = revision.guide_id
            revocable = issue(connection, guide, revision.id, revocable=True)
            ordinary = issue(connection, guide, revision.id)
            publication = load_revocable_issue(connection, revocable.id)
            selection = parse_selection('1', '2', len(publication.subtitles))
            order, blocked = begin_excerpt(connection, publication, selection)
            if blocked is not None:
                raise RuntimeError('撤用前摘读不应受限')
            lines = [line.text for line in excerpt_lines(order.publication, order.selection)]
            ExcerptLedger(connection).finish(order.attempt_id, 'delivered')
            if lines != ['岸']:
                raise RuntimeError(f'摘读正文不符：{lines!r}')
            print(f'可撤用稿发布 {revocable.id}，摘读 [{selection.start},{selection.end}) 正文：{lines}')

            # 普通入口不显示可撤用稿。
            try:
                read(connection, revocable.id)
                raise RuntimeError('可撤用稿不得出现在普通访客入口')
            except LookupError:
                pass
            archived_ordinary = read(connection, ordinary.id)
            print(f'普通稿发布 {ordinary.id} 仍可在普通入口领取：'
                  f'{[line.text for line in archived_ordinary.subtitles]}')

            # 登记撤用 R-B 源秒 [2,3)，覆盖同导览先后所有可撤用稿。
            withdrawal = register_withdrawal(connection, guide, 'R-B', 2, 3)
            source_map = ReleaseArchive(connection).source_map(revocable.id)
            blocker = blocking_withdrawal(connection, guide, source_map, selection.start, selection.end)
            if blocker is None or blocker.id != withdrawal.id:
                raise RuntimeError('撤用后该摘读应受限')
            later_order, later_blocked = begin_excerpt(connection, publication, selection)
            if later_order is not None or later_blocked is None:
                raise RuntimeError('受理后到达的受限摘读应被拦截且无正文')
            pending = ExcerptLedger(connection).has_running_for(withdrawal.id)
            print(f'撤用号 {withdrawal.id} 登记 {withdrawal.recording_id} 源秒 '
                  f'[{withdrawal.start},{withdrawal.end})，新受限摘读退回（409、无正文），'
                  f'在途待完成={pending}')
            # 同文异源不受限：R-A 没有同字，但不相交区间 [2,3) 来自 R-A，应放行。
            free_order, free_blocked = begin_excerpt(
                connection, publication, parse_selection('2', '3', len(publication.subtitles)))
            if free_blocked is not None or free_order is None:
                raise RuntimeError('不相交摘读不应受限')
            ExcerptLedger(connection).finish(free_order.attempt_id, 'delivered')
            print(f'不相交摘读 [{free_order.selection.start},{free_order.selection.end}) 照常交付：'
                  f'{[line.text for line in excerpt_lines(free_order.publication, free_order.selection)]}')
        # 重开连接凭原号查询，受限仍拦住。
        with closing(connect_database(database)) as connection:
            reopened = load_revocable_issue(connection, revocable.id)
            source_map = ReleaseArchive(connection).source_map(revocable.id)
            still = blocking_withdrawal(connection, guide, source_map, selection.start, selection.end)
            if still is None or still.id != withdrawal.id:
                raise RuntimeError('服务重开后撤用状态须保留')
            print(f'重开连接：撤用号 {withdrawal.id} 仍拦住摘读 [{selection.start},{selection.end})')
        print('POINTWISE_SCENARIO ' + json.dumps({
            'case_id': 'withdraw_ok',
            'input': {'issue': revocable.id, 'selection': [1, 2], 'withdrawal': ['R-B', 2, 3]},
            'expected': {'excerpt': ['岸'], 'restricted_after': True, 'same_text_other_source': 'free'},
            'actual': {'excerpt': lines, 'restricted_after': later_blocked is not None,
                       'disjoint_delivered': True},
            'code_paths': ['guide/excerpt/delivery.py', 'guide/withdraw/register.py',
                           'guide/excerpt/restriction.py', 'guide/release/reader.py'],
            'oracle': '导览秒 1 源自 R-B 源秒 2，落入撤用区间即整段受限；R-A 来源不相交即放行',
        }, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description='口述史展导览字幕工作台')
    commands = parser.add_subparsers(dest='command', required=True)
    initialize = commands.add_parser('init', help='登记有限的样例来件和剪辑')
    initialize.add_argument('--db', type=Path, default=Path('guide.sqlite3'))
    server = commands.add_parser('serve', help='启动本机浏览器入口')
    server.add_argument('--db', type=Path, default=Path('guide.sqlite3'))
    server.add_argument('--port', type=int, default=8765)
    commands.add_parser('demo', help='用独立临时库演示核对、发行和查稿')
    commands.add_parser('withdraw-demo', help='演示可撤用稿、摘读与撤用状态')
    args = parser.parse_args()
    if args.command == 'init':
        with closing(connect_database(args.db)) as connection:
            revision = initialize_samples(connection)
        print(f'{revision.guide_id} · 当前修订 {revision.id}')
    elif args.command == 'serve':
        serve(args.db, args.port)
    elif args.command == 'withdraw-demo':
        run_withdrawal_demo()
    else:
        run_demo()


if __name__ == '__main__':
    main()
