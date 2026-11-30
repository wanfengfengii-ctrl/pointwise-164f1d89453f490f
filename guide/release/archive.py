from dataclasses import dataclass

from guide.release.subtitles import SourceSecondRef, VisitorSubtitle


@dataclass(frozen=True)
class PublishedGuide:
    id: int
    guide_id: str
    revision_id: int
    subtitles: tuple[VisitorSubtitle, ...]
    revocable: bool = False


class ReleaseArchive:
    def __init__(self, connection):
        self.connection = connection

    def create_schema(self):
        self.connection.execute('''CREATE TABLE IF NOT EXISTS releases (
            id INTEGER PRIMARY KEY, guide_id TEXT NOT NULL,
            revision_id INTEGER NOT NULL REFERENCES guide_revisions(id),
            revocable INTEGER NOT NULL DEFAULT 0 CHECK(revocable IN (0, 1))
        )''')
        columns = {row[1] for row in self.connection.execute('PRAGMA table_info(releases)')}
        if 'revocable' not in columns:
            self.connection.execute(
                'ALTER TABLE releases ADD COLUMN revocable INTEGER NOT NULL DEFAULT 0 '
                'CHECK(revocable IN (0, 1))'
            )
        self.connection.execute('''CREATE TABLE IF NOT EXISTS release_subtitles (
            release_id INTEGER NOT NULL REFERENCES releases(id), second INTEGER NOT NULL CHECK(second >= 0),
            text TEXT NOT NULL, PRIMARY KEY (release_id, second)
        )''')
        self.connection.execute('''CREATE TABLE IF NOT EXISTS release_sources (
            release_id INTEGER NOT NULL REFERENCES releases(id), guide_second INTEGER NOT NULL,
            recording_id TEXT NOT NULL REFERENCES recordings(id), source_second INTEGER NOT NULL CHECK(source_second >= 0),
            PRIMARY KEY (release_id, guide_second)
        )''')

    def append(self, guide_id, revision_id, subtitles, *, revocable=False):
        cursor = self.connection.execute(
            'INSERT INTO releases(guide_id, revision_id, revocable) VALUES (?, ?, ?)',
            (guide_id, revision_id, 1 if revocable else 0),
        )
        issue_id = cursor.lastrowid
        self.connection.executemany('INSERT INTO release_subtitles VALUES (?, ?, ?)', (
            (issue_id, line.second, line.text) for line in subtitles
        ))
        if revocable:
            self.connection.executemany('INSERT INTO release_sources VALUES (?, ?, ?, ?)', (
                (issue_id, ref.guide_second, ref.recording_id, ref.source_second)
                for ref in self._refs(subtitles)
            ))
        return PublishedGuide(issue_id, guide_id, revision_id, tuple(subtitles), revocable)

    @staticmethod
    def _refs(subtitles):
        return tuple(
            SourceSecondRef(line.second, line.recording_id, line.source_second)
            for line in subtitles
            if line.recording_id is not None
        )

    def get(self, issue_id):
        header = self.connection.execute(
            'SELECT guide_id, revision_id, revocable FROM releases WHERE id = ?', (issue_id,)
        ).fetchone()
        if header is None:
            return None
        lines = self.connection.execute(
            'SELECT second, text FROM release_subtitles WHERE release_id = ? ORDER BY second', (issue_id,)
        )
        subtitles = tuple(VisitorSubtitle(*line) for line in lines)
        return PublishedGuide(issue_id, header[0], header[1], subtitles, bool(header[2]))

    def source_map(self, issue_id):
        rows = self.connection.execute(
            'SELECT guide_second, recording_id, source_second FROM release_sources '
            'WHERE release_id = ? ORDER BY guide_second', (issue_id,)
        )
        return {row[0]: (row[1], row[2]) for row in rows}
