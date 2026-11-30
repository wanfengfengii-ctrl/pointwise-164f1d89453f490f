from dataclasses import dataclass

from guide.audition.selection import InvalidSelection, Selection, validate_selection
from guide.excerpt.ledger import BOUNCED, ExcerptLedger
from guide.excerpt.restriction import blocking_withdrawal
from guide.release.archive import PublishedGuide, ReleaseArchive
from guide.release.reader import IssueNotFound
from guide.source.catalog import write_transaction


class ExcerptNotRevocable(LookupError):
    pass


@dataclass(frozen=True)
class ExcerptLine:
    second: int
    text: str


@dataclass(frozen=True)
class ExcerptOrder:
    attempt_id: int
    publication: PublishedGuide
    selection: Selection
    source_map: dict


def load_revocable_issue(connection, issue_id):
    publication = ReleaseArchive(connection).get(issue_id)
    if publication is None:
        raise IssueNotFound('未找到发布号')
    if not publication.revocable:
        raise ExcerptNotRevocable('该发布号不提供摘读')
    return publication


def parse_selection(raw_start, raw_end, duration):
    if not isinstance(raw_start, str) or not isinstance(raw_end, str) \
            or not raw_start.lstrip('-').isdecimal() or not raw_end.lstrip('-').isdecimal():
        raise InvalidSelection('摘读区间须为整数秒')
    selection = Selection(int(raw_start), int(raw_end))
    validate_selection(selection, duration)
    return selection


def begin_excerpt(connection, publication, selection):
    ledger = ExcerptLedger(connection)
    with write_transaction(connection):
        attempt_id = ledger.open_attempt(
            publication.id, publication.guide_id, selection.start, selection.end
        )
        source_map = ReleaseArchive(connection).source_map(publication.id)
        blocked = blocking_withdrawal(
            connection, publication.guide_id, source_map, selection.start, selection.end
        )
    if blocked is not None:
        ledger.finish(attempt_id, BOUNCED)
        return None, blocked
    return ExcerptOrder(attempt_id, publication, selection, source_map), None


def excerpt_lines(publication, selection):
    return tuple(
        ExcerptLine(line.second, line.text)
        for line in publication.subtitles
        if selection.start <= line.second < selection.end
    )


def finish_attempt(connection, attempt_id, state):
    with write_transaction(connection):
        ExcerptLedger(connection).finish(attempt_id, state)


__all__ = ['BOUNCED', 'ExcerptNotRevocable', 'ExcerptOrder',
           'begin_excerpt', 'excerpt_lines', 'finish_attempt', 'load_revocable_issue',
           'parse_selection']
