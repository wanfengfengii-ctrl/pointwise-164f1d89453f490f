from guide.edit.revision import read_revision
from guide.release.archive import ReleaseArchive
from guide.release.subtitles import compile_subtitles
from guide.review.ledger import MarkLedger
from guide.source.catalog import write_transaction


def issue(connection, guide_id, revision_id, *, revocable=False):
    with write_transaction(connection):
        revision = read_revision(connection, guide_id, revision_id)
        marks = MarkLedger(connection).for_guide(guide_id)
        coverage = (span for mark in marks for span in mark.coverage)
        subtitles = compile_subtitles(connection, revision.timeline, coverage, with_source=revocable)
        publication = ReleaseArchive(connection).append(
            guide_id, revision.id, subtitles, revocable=revocable
        )
    return publication
