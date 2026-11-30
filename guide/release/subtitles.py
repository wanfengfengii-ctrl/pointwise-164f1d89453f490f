from collections import defaultdict
from dataclasses import dataclass

from guide.edit.timeline import TimelineSpan
from guide.review.coverage import covers_second
from guide.source.catalog import RecordingCatalog
from guide.source.transcript import slice_transcript

PENDING_TEXT = '待核'


@dataclass(frozen=True)
class VisitorSubtitle:
    second: int
    text: str
    recording_id: str | None = None
    source_second: int | None = None


@dataclass(frozen=True)
class SourceSecondRef:
    guide_second: int
    recording_id: str
    source_second: int


def compile_subtitles(connection, timeline: tuple[TimelineSpan, ...], coverage, *, with_source=False):
    by_occurrence = defaultdict(list)
    for entry in coverage:
        by_occurrence[entry.occurrence_id].append(entry)
    catalog = RecordingCatalog(connection)
    recordings = {}
    subtitles = []
    for span in timeline:
        if span.recording_id not in recordings:
            recordings[span.recording_id] = catalog.get(span.recording_id)
        recording = recordings[span.recording_id]
        evidence = by_occurrence.get(span.occurrence_id, ())
        for offset, original in enumerate(slice_transcript(recording, span.source_start, span.source_end)):
            guide_second = span.guide_start + offset
            pending = any(covers_second(entry, span.occurrence_id, span.recording_id, original.second)
                          for entry in evidence)
            text = PENDING_TEXT if pending else original.text
            if with_source:
                subtitles.append(VisitorSubtitle(guide_second, text, span.recording_id, original.second))
            else:
                subtitles.append(VisitorSubtitle(guide_second, text))
    return tuple(subtitles)


def source_refs(subtitles: tuple[VisitorSubtitle, ...]):
    return tuple(
        SourceSecondRef(line.second, line.recording_id, line.source_second)
        for line in subtitles
        if line.recording_id is not None
    )
