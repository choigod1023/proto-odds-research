"""Persistent SQLite store for collector data on the Fly volume.

When ``PROODD_DB_PATH`` is set, runtime state is read and written only through
SQLite.  Repository files are development fixtures, never production state.
"""
from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import hashlib
import gzip
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Iterable, Iterator, Mapping
try:
    import ijson.backends.python as streaming_json
    import ijson
    from ijson.common import JSONError, ObjectBuilder, file_source
    from ijson.utils import coroutine, coros2gen
except ImportError:
    # A checkout update can precede the collector's new dependency image. Keep
    # the old reader usable until deployment; never bypass the memory gate.
    ijson = None
from runtime_datasets import DatasetStore, RESULT_SCHEMA


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "data" / "runtime" / "proodd.sqlite3"

_JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")


def _strict_number_tokens(target):
    """Validate ijson's Python lexer numbers before its permissive converter."""
    while True:
        position, token = yield
        if token and token[0] in "+-.0123456789":
            if not _JSON_NUMBER.fullmatch(token):
                raise JSONError("Invalid JSON number")
            if "." in token or "e" in token.lower():
                try:
                    Decimal(token)
                except InvalidOperation:
                    # Decimal limits exponent magnitude; json.loads uses float,
                    # whose huge exponents safely become signed zero/infinity.
                    number = float(token)
                    token = ("-1e400" if number < 0 else "1e400") if math.isinf(number) else repr(number)
        try:
            target.send((position, token))
        except StopIteration:
            return


def _python_json_events(blob):
    # Pin ijson's version: this pipeline inserts validation between the Python
    # backend's lexer and parser while retaining arbitrary precision integers.
    return coros2gen(
        file_source(blob),
        (streaming_json.parse_value, (False, False), {}),
        (coroutine(_strict_number_tokens), (), {}),
        (streaming_json.Lexer, (), {}),
        (streaming_json.utf8_encoder, (), {}),
    )


def _strict_json_events(blob):
    # YAJL replaces lone high surrogates and rejects lone low surrogates, unlike
    # json.loads. Route escaped surrogate input through the compatible backend.
    tail = b""
    surrogate = False
    while chunk := blob.read(65536):
        data = tail + chunk
        if re.search(rb"\\u[dD][89aAbBcCdDeEfF]", data):
            surrogate = True
            break
        tail = data[-5:]
    blob.seek(0)
    return _python_json_events(blob) if surrogate or ijson.backend == 'python' else ijson.basic_parse(blob)


def _build_json(events):
    builder = ObjectBuilder()
    # json.loads shares repeated field names within a document. Do the same:
    # creating new keys for every game otherwise costs more than the source text.
    keys = {}
    for event, value in events:
        if event == "map_key":
            if value in keys:
                value = keys[value]
            elif len(keys) < 16384:
                keys[value] = value
        elif event == "number" and isinstance(value, Decimal):
            value = float(value)
        builder.event(event, value)
    return builder.value


def _picks_json_fragments(payload, encoder):
    if type(payload) is not dict or not all(isinstance(key, str) for key in payload):
        yield from encoder.iterencode(payload)
        return

    yield "{"
    for index, (key, value) in enumerate(payload.items()):
        if index:
            yield ","
        yield encoder.encode(key)
        yield ":"
        if type(value) is not list:
            yield encoder.encode(value)
            continue

        # Encode one array item with the native JSON encoder, including archived
        # fixtures and result rows. Python field-by-field encoding is expensive.
        yield "["
        for row_index, game in enumerate(value):
            if row_index:
                yield ","
            yield encoder.encode(game)
        yield "]"
    yield "}"


def _json_chunks(payload):
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    pending = bytearray()
    for token in _picks_json_fragments(payload, encoder):
        pending.extend(token.encode("utf-8"))
        if len(pending) >= 65536:
            yield bytes(pending)
            pending.clear()
    if pending:
        yield bytes(pending)


def _slip_json_fragments(payload):
    # Keep one fixture in memory at a time, including only its offered prices.
    game_fields = ("year", "round", "date", "home", "away", "sport", "league")
    option_fields = ("게임번호", "market", "label", "line", "선택", "배당", "_live")
    encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode
    yield '{"generated_at":'
    yield encode(payload.get("generated_at"))
    yield ',"live":['
    live = payload.get("live")
    games = (game for game in live if isinstance(game, Mapping)) if isinstance(live, (list, tuple)) else ()
    for index, game in enumerate(games):
        if index:
            yield ","
        options = game.get("options")
        yield encode({
            **{key: game[key] for key in game_fields if key in game},
            "options": [
                {key: option[key] for key in option_fields if key in option}
                for option in options if isinstance(option, Mapping)
            ] if isinstance(options, (list, tuple)) else [],
        })
    yield "]}"


def configured_path() -> Path:
    return Path(os.environ.get("PROODD_DB_PATH", DEFAULT_PATH))


def database_enabled() -> bool:
    """운영 DB가 명시된 환경인지 확인한다. 테스트/일회 분석은 파일만 써도 된다."""
    return bool(os.environ.get("PROODD_DB_PATH"))


class _Connection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class RuntimeDatabase(DatasetStore):
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else configured_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, factory=_Connection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def transaction(self, *, busy_timeout_ms: int | None = None) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            if busy_timeout_ms is not None:
                connection.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(RESULT_SCHEMA)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS odds_snapshots (
                    id INTEGER PRIMARY KEY,
                    observed_at TEXT NOT NULL,
                    season INTEGER NOT NULL,
                    round INTEGER NOT NULL,
                    game_no TEXT NOT NULL,
                    sport TEXT,
                    league TEXT,
                    market_family TEXT,
                    n_way INTEGER,
                    market_label TEXT,
                    home TEXT,
                    away TEXT,
                    date_text TEXT,
                    odds_json TEXT NOT NULL,
                    result TEXT,
                    UNIQUE(observed_at, season, round, game_no)
                );
                CREATE INDEX IF NOT EXISTS idx_odds_game_time
                    ON odds_snapshots(season, round, game_no, observed_at);
                CREATE INDEX IF NOT EXISTS idx_odds_time
                    ON odds_snapshots(observed_at);

                CREATE TABLE IF NOT EXISTS prediction_records (
                    ledger_sequence INTEGER PRIMARY KEY,
                    record_type TEXT NOT NULL,
                    identity TEXT NOT NULL UNIQUE,
                    event_id TEXT,
                    snapshot_id TEXT,
                    captured_at TEXT,
                    record_hash TEXT NOT NULL UNIQUE,
                    record_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_prediction_event
                    ON prediction_records(event_id, ledger_sequence);

                CREATE TABLE IF NOT EXISTS fixture_history (
                    kind TEXT NOT NULL,
                    fixture_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(kind, fixture_key)
                ) WITHOUT ROWID;

                CREATE TABLE IF NOT EXISTS artifacts (
                    name TEXT PRIMARY KEY,
                    generated_at TEXT,
                    payload_json TEXT NOT NULL,
                    stored_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS migration_state (
                    source TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    imported_at TEXT NOT NULL,
                    row_count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS documents (
                    name TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    generated_at TEXT,
                    content_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    stored_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS event_records (
                    id INTEGER PRIMARY KEY,
                    stream TEXT NOT NULL,
                    identity TEXT NOT NULL,
                    observed_at TEXT,
                    content_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    inserted_at TEXT NOT NULL,
                    UNIQUE(stream, identity)
                );
                CREATE INDEX IF NOT EXISTS idx_event_stream_time
                    ON event_records(stream, observed_at, id);
                CREATE TABLE IF NOT EXISTS dataset_revisions (
                    name TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    fieldnames_json TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dataset_rows (
                    dataset TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(dataset, ordinal),
                    FOREIGN KEY(dataset) REFERENCES dataset_revisions(name)
                        ON DELETE CASCADE
                );
                """
            )

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)

    @classmethod
    def _hash(cls, value: Any) -> str:
        return hashlib.sha256(cls._canonical(value).encode("utf-8")).hexdigest()

    def put_document(self, name: str, payload: Any,
                     *, generated_at: str | None = None) -> int:
        """최신 상태 문서를 저장하고 실제 내용이 바뀐 경우에만 revision을 올린다."""
        body = self._canonical(payload)
        embedded_stamp = None
        if isinstance(payload, Mapping):
            embedded_stamp = payload.get("generated_at") or payload.get("updated_at")
        return self.put_document_json(
            name, body, generated_at=generated_at or embedded_stamp)

    def put_document_json(self, name: str, payload_json: str,
                          *, generated_at: str | None = None) -> int:
        """JSON 원문을 객체로 펼치지 않고 저장한다.

        대형 레거시 배열을 json.loads 후 재직렬화하면 실제 파일의 수십 배 메모리를
        사용한다. 이관 경로는 이미 수집기가 만든 JSON 파일을 그대로 보존한다.
        """
        body = payload_json.strip()
        if not body:
            raise ValueError(f"empty JSON document: {name}")
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.transaction() as connection:
            current = connection.execute(
                "SELECT revision,content_hash FROM documents WHERE name=?", (name,)
            ).fetchone()
            if current is not None and current["content_hash"] == digest:
                return int(current["revision"])
            revision = 1 if current is None else int(current["revision"]) + 1
            connection.execute(
                """INSERT INTO documents
                   (name,revision,generated_at,content_hash,payload_json,stored_at)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET
                   revision=excluded.revision,generated_at=excluded.generated_at,
                   content_hash=excluded.content_hash,payload_json=excluded.payload_json,
                   stored_at=excluded.stored_at""",
                (name, revision, generated_at, digest, body, now),
            )
        return revision

    def get_document(self, name: str) -> Any | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM documents WHERE name=?", (name,)
            ).fetchone()
        return json.loads(row["payload_json"]) if row is not None else None

    def player_fixture_document(self, league: str, home: str, away: str,
                                kickoff: str) -> dict:
        """Project at most two exact fixtures; two preserves ambiguity rejection.

        SQLite still parses the source JSON. Avoid transferring/decoding all cached
        leagues into Python; do not claim this eliminates SQLite scan memory.
        """
        from player_fixture_time import fixture_time

        from player_info import canonical_team, _team_map
        from functools import lru_cache
        mapping = _team_map()
        normalize = lru_cache(maxsize=4096)(lambda league, name: canonical_team(league, name, mapping))

        def instant(value, league, source):
            parsed = fixture_time(value, league, source)
            return parsed.isoformat() if parsed is not None else None

        with self.connect() as connection:
            # Interpret only the documented legacy KBO local-time contract.
            # Reuse capture's parser so SQL and Python cannot disagree on timezone.
            connection.create_function("player_fixture_time", 3, instant, deterministic=True)
            connection.create_function("player_team", 2,
                normalize, deterministic=True)
            rows = connection.execute(
                """SELECT j.value FROM documents d, json_each(d.payload_json,'$.games') j
                   WHERE d.name='player_info'
                     AND json_extract(j.value,'$.league')=?
                     AND player_team(json_extract(j.value,'$.league'),json_extract(j.value,'$.home_team'))=?
                     AND player_team(json_extract(j.value,'$.league'),json_extract(j.value,'$.away_team'))=?
                     AND julianday(player_fixture_time(
                         json_extract(j.value,'$.game_datetime'),
                         json_extract(j.value,'$.league'),
                         json_extract(j.value,'$.source')))=julianday(?)
                   LIMIT 2""", (league, canonical_team(league, home, mapping),
                                canonical_team(league, away, mapping), kickoff)).fetchall()
        return {"games": [json.loads(row[0]) for row in rows]}

    def document_metadata(self, name: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT name,revision,generated_at,content_hash,stored_at,
                          length(payload_json) payload_bytes
                   FROM documents WHERE name=?""", (name,)
            ).fetchone()
        return dict(row) if row is not None else None

    def player_fixtures_document(self, fixtures: Iterable[tuple]) -> dict:
        """Scan the player JSON once per refresh, not once per upcoming game.

        Only requested fixtures cross into Python. Keep two matches per fixture
        so the capture layer still rejects ambiguous source records.
        """
        requested = list(dict.fromkeys(fixtures))
        if not requested:
            return {"games": []}
        from player_fixture_time import fixture_time
        from player_info import canonical_team, _team_map
        from functools import lru_cache
        mapping = _team_map()
        normalize = lru_cache(maxsize=4096)(lambda league, name: canonical_team(league, name, mapping))

        def instant(value, league, source):
            parsed = fixture_time(value, league, source)
            return parsed.isoformat() if parsed is not None else None

        with self.connect() as connection:
            connection.create_function("player_fixture_time", 3, instant, deterministic=True)
            connection.create_function("player_team", 2,
                normalize, deterministic=True)
            # A connection-local index avoids scanning the request JSON for every
            # source row. It never changes persistent schemas or source records.
            connection.execute("""CREATE TEMP TABLE requested_fixtures (
                league TEXT, home TEXT, away TEXT, kickoff REAL,
                PRIMARY KEY(league,home,away,kickoff)) WITHOUT ROWID""")
            connection.executemany("""INSERT OR IGNORE INTO requested_fixtures
                SELECT ?,?,?,julianday(?) WHERE julianday(?) IS NOT NULL""",
                [(league, normalize(league, home), normalize(league, away), kickoff, kickoff)
                 for league, home, away, kickoff in requested])
            rows = connection.execute("""
                WITH matched AS (
                  SELECT j.value, ROW_NUMBER() OVER (
                    PARTITION BY json_extract(j.value,'$.league'),
                      player_team(json_extract(j.value,'$.league'),json_extract(j.value,'$.home_team')),
                      player_team(json_extract(j.value,'$.league'),json_extract(j.value,'$.away_team')),
                      julianday(player_fixture_time(json_extract(j.value,'$.game_datetime'),
                        json_extract(j.value,'$.league'),json_extract(j.value,'$.source')))
                    ORDER BY CAST(j.key AS INTEGER)) AS occurrence
                  FROM documents d, json_each(d.payload_json,'$.games') j
                  WHERE d.name='player_info' AND EXISTS (
                    SELECT 1 FROM requested_fixtures r
                    WHERE r.league=json_extract(j.value,'$.league')
                      AND r.home=
                          player_team(json_extract(j.value,'$.league'),json_extract(j.value,'$.home_team'))
                      AND r.away=
                          player_team(json_extract(j.value,'$.league'),json_extract(j.value,'$.away_team'))
                      AND r.kickoff=
                          julianday(player_fixture_time(json_extract(j.value,'$.game_datetime'),
                            json_extract(j.value,'$.league'),json_extract(j.value,'$.source')))))
                SELECT value FROM matched WHERE occurrence<=2
                """)
            return {"games": [json.loads(row[0]) for row in rows]}

    def append_events(self, stream: str, rows: Iterable[Mapping[str, Any]],
                      *, identity_keys: tuple[str, ...] = (),
                      observed_at_key: str = "observed_at") -> int:
        """append-only 원장에 이벤트를 중복 없이 기록한다.

        identity_keys가 없으면 행 전체 해시가 identity다. 관측시각과 원천 ID를
        함께 넘기면 같은 내용을 다시 수집해도 별도 revision으로 보존할 수 있다.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        values = []
        for row in rows:
            # 손상된 옛 CSV는 헤더보다 열이 많아 DictReader가 None 키를 만든다.
            # JSON 객체 키로 정규화해 한 행 때문에 전체 원장을 중단하지 않는다.
            payload = {(str(key) if key is not None else "_extra"): value
                       for key, value in dict(row).items()}
            body = self._canonical(payload)
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
            identity_value = ([payload.get(key) for key in identity_keys]
                              if identity_keys else digest)
            identity = self._hash(identity_value)
            values.append((stream, identity, payload.get(observed_at_key), digest, body, now))
        if not values:
            return 0
        with self.transaction() as connection:
            before = connection.total_changes
            connection.executemany(
                """INSERT OR IGNORE INTO event_records
                   (stream,identity,observed_at,content_hash,payload_json,inserted_at)
                   VALUES (?,?,?,?,?,?)""", values,
            )
            return connection.total_changes - before

    def events(self, stream: str, *, through: str | None = None) -> list[dict[str, Any]]:
        return list(self.iter_events(stream, through=through))

    def iter_events(self, stream: str, *, through: str | None = None,
                    since: str | None = None) -> Iterator[dict[str, Any]]:
        """Decode rows incrementally; never retain both all SQL rows and decoded history."""
        sql = "SELECT payload_json FROM event_records WHERE stream=?"
        params: list[Any] = [stream]
        if since is not None:
            sql += " AND observed_at>=?"
            params.append(since)
        if through is not None:
            sql += " AND observed_at<=?"
            params.append(through)
        sql += " ORDER BY observed_at,id"
        with self.connect() as connection:
            for row in connection.execute(sql, params):
                yield json.loads(row["payload_json"])

    def settlement_input_revisions(self) -> list[Any]:
        """확정 점수와 결장 추적이 바뀌었는지 알아보는 값. 전체 행은 읽지 않는다."""
        with self.connect() as connection:
            results = connection.execute("SELECT max(rowid) FROM match_results").fetchone()[0]
            absence = connection.execute(
                "SELECT revision FROM documents WHERE name='absence_tracker_current'").fetchone()
        return [results, absence["revision"] if absence is not None else None]

    def latest_event(self, stream: str) -> dict[str, Any] | None:
        """Exactly the last row of events(), including observed_at/id tie breaking."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM event_records WHERE stream=? "
                "ORDER BY observed_at DESC,id DESC LIMIT 1", (stream,),
            ).fetchone()
        return json.loads(row["payload_json"]) if row is not None else None

    def export_document(self, name: str, path: Path, *, indent: int | None = 1) -> None:
        payload = self.get_document(name)
        if payload is None:
            raise KeyError(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".db-export.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=indent),
                             encoding="utf-8")
        temporary.replace(path)

    def export_events(self, stream: str, path: Path) -> None:
        rows = self.events(stream)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".db-export.tmp")
        temporary.write_text("".join(self._canonical(row) + "\n" for row in rows),
                             encoding="utf-8")
        temporary.replace(path)

    def export_events_csv(self, stream: str, path: Path,
                          fieldnames: Iterable[str]) -> None:
        """이벤트 원장을 기존 CSV 소비자가 읽을 수 있는 형태로 재생성한다."""
        fields = list(fieldnames)
        rows = self.events(stream)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".db-export.tmp")
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        temporary.replace(path)

    def replace_dataset_csv(self, name: str, source: Path, *, insert_only=False) -> int:
        """Explicit legacy import only; normal producers call replace_dataset_rows."""
        with source.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            fields = list(reader.fieldnames or [])
            if not fields:
                raise ValueError(f"CSV header missing: {source}")
            return self.replace_dataset_rows(name, reader, fields, insert_only=insert_only)

    def put_document_if_absent(self, name: str, payload: Any) -> bool:
        body = self._canonical(payload)
        return self.import_document_json(name, body, insert_only=True)

    def import_document_json(self, name: str, body: str, *, insert_only=False) -> bool:
        # Atomic bootstrap condition: a concurrent live writer always wins over
        # an old/missing-timestamp legacy document.
        try:
            with self.connect() as connection:
                stamp = connection.execute("SELECT json_extract(?, '$.generated_at')", (body,)).fetchone()[0]
        except sqlite3.OperationalError:
            raise ValueError(f"invalid JSON document: {name}") from None
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        conflict = "DO NOTHING" if insert_only else """DO UPDATE SET
          revision=documents.revision+1,generated_at=excluded.generated_at,
          content_hash=excluded.content_hash,payload_json=excluded.payload_json,
          stored_at=excluded.stored_at
          WHERE julianday(excluded.generated_at)>julianday(documents.generated_at)"""
        with self.transaction() as connection:
            cursor = connection.execute(f"""INSERT INTO documents VALUES (?,?,?,?,?,?)
                ON CONFLICT(name) {conflict}""", (name, 1, stamp, digest, body, now))
            return cursor.rowcount > 0

    def import_artifact(self, name: str, payload: Mapping[str, Any]) -> bool:
        with self.transaction() as connection:
            now = self._next_artifact_stamp(connection, name)
            cursor = connection.execute("""INSERT INTO artifacts VALUES (?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET generated_at=excluded.generated_at,
                payload_json=excluded.payload_json,stored_at=excluded.stored_at
                WHERE julianday(excluded.generated_at)>julianday(artifacts.generated_at)""",
                (name, payload.get("generated_at"), self._canonical(payload), now))
            return cursor.rowcount > 0

    def export_dataset_csv(self, name: str, path: Path) -> None:
        with self.connect() as connection:
            meta = connection.execute(
                "SELECT fieldnames_json FROM dataset_revisions WHERE name=?", (name,)
            ).fetchone()
            if meta is None:
                raise KeyError(name)
            fields = json.loads(meta["fieldnames_json"])
            cursor = connection.execute(
                "SELECT payload_json FROM dataset_rows WHERE dataset=? ORDER BY ordinal",
                (name,),
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(path.suffix + ".db-export.tmp")
            with temporary.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                for row in cursor:
                    writer.writerow(json.loads(row["payload_json"]))
            temporary.replace(path)

    def insert_odds(self, rows: Iterable[Mapping[str, Any]], *, busy_timeout_ms: int | None = None) -> int:
        values = []
        for row in rows:
            try:
                odds = [float(value) for value in str(row["odds"]).split(",") if value]
                n_way = (int(row["n_way"])
                         if row.get("n_way") not in (None, "") else None)
                values.append((
                    str(row["ts"]), int(row["year"]), int(row["round"]),
                    str(row["game_no"]), row.get("sport"), row.get("league"),
                    row.get("market_family"), n_way, row.get("market_label"),
                    row.get("home"), row.get("away"), row.get("date_text"),
                    json.dumps(odds, separators=(",", ":")), row.get("result"),
                ))
            except (KeyError, TypeError, ValueError):
                # 일부 옛 CSV에는 쉼표 escaping 오류로 열이 밀린 행이 있다.
                # 한 손상 행 때문에 수백만 정상 관측의 이관을 중단하지 않는다.
                continue
        if not values:
            return 0
        with self.transaction(busy_timeout_ms=busy_timeout_ms) as connection:
            before = connection.total_changes
            connection.executemany(
                """INSERT OR IGNORE INTO odds_snapshots
                   (observed_at,season,round,game_no,sport,league,market_family,n_way,
                    market_label,home,away,date_text,odds_json,result)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                values,
            )
            return connection.total_changes - before

    def latest_odds(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT o.* FROM odds_snapshots o
                   JOIN (
                     SELECT season,round,game_no,MAX(observed_at) observed_at
                     FROM odds_snapshots GROUP BY season,round,game_no
                   ) latest USING (season,round,game_no,observed_at)
                   ORDER BY o.round,o.game_no"""
            ).fetchall()
        return [{**dict(row), "odds": json.loads(row["odds_json"])} for row in rows]

    def export_odds_csv(self, path: Path, *, day: str | None = None) -> None:
        """배당 스냅샷 호환 CSV를 DB 원장에서 재생성한다."""
        sql = """SELECT observed_at,season,round,game_no,sport,league,
                        market_family,n_way,market_label,home,away,date_text,
                        odds_json,result FROM odds_snapshots"""
        params: list[Any] = []
        if day is not None:
            sql += " WHERE substr(observed_at,1,10)=?"
            params.append(day)
        sql += " ORDER BY observed_at,season,round,game_no"
        fields = ["ts", "year", "round", "game_no", "sport", "league",
                  "market_family", "n_way", "market_label", "home", "away",
                  "date_text", "odds", "result"]
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".db-export.tmp")
        with self.connect() as connection, temporary.open(
                "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in connection.execute(sql, params):
                writer.writerow({
                    "ts": row["observed_at"], "year": row["season"],
                    "round": row["round"], "game_no": row["game_no"],
                    "sport": row["sport"], "league": row["league"],
                    "market_family": row["market_family"], "n_way": row["n_way"],
                    "market_label": row["market_label"], "home": row["home"],
                    "away": row["away"], "date_text": row["date_text"],
                    "odds": ",".join(str(value) for value in
                                     json.loads(row["odds_json"])),
                    "result": row["result"],
                })
        temporary.replace(path)

    def mirror_prediction_records(self, records: Iterable[Mapping[str, Any]]) -> int:
        values = []
        for record in records:
            kind = str(record["record_type"])
            identity = (record.get("snapshot_id") if kind == "prediction"
                        else record.get("settlement_id"))
            values.append((
                int(record["ledger_sequence"]), kind, str(identity),
                record.get("event_id"), record.get("snapshot_id"),
                record.get("captured_at"), str(record["record_hash"]),
                json.dumps(record, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False),
            ))
        if not values:
            return 0
        with self.transaction() as connection:
            before = connection.total_changes
            connection.executemany(
                """INSERT OR IGNORE INTO prediction_records
                   (ledger_sequence,record_type,identity,event_id,snapshot_id,
                    captured_at,record_hash,record_json)
                   VALUES (?,?,?,?,?,?,?,?)""",
                values,
            )
            return connection.total_changes - before

    def prediction_records(self) -> list[dict[str, Any]]:
        return list(self.iter_prediction_records())

    def prediction_record(self, sequence: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT record_json FROM prediction_records WHERE ledger_sequence=?", (sequence,)).fetchone()
        return json.loads(row["record_json"]) if row else None

    def iter_prediction_records(self) -> Iterator[dict[str, Any]]:
        """Do not keep the entire serialized ledger beside its decoded copy."""
        # A decoder normally shares keys only within one record. Feature histories
        # repeat the same hundreds of field names across thousands of records.
        # Share immutable scalars with bounded pools local to this read;
        # dictionaries and lists stay independent.
        keys, strings = {}, {}
        def object_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in keys:
                    key = keys[key]
                elif len(keys) < 16384:
                    keys[key] = key
                if isinstance(value, str) and len(value) <= 128:
                    if value in strings:
                        value = strings[value]
                    elif len(strings) < 16384:
                        strings[value] = value
                result[key] = value
            return result
        # Revisions repeat many odds and model inputs. Cache by JSON token so
        # signed zero and the standard decoder's float conversion are preserved.
        cached_float = lru_cache(maxsize=16384)(float)

        def parse_float(token: str) -> float:
            # Keep the pool bounded even for unusually long legacy numbers.
            return cached_float(token) if len(token) <= 32 else float(token)

        decoder = json.JSONDecoder(
            object_pairs_hook=object_pairs,
            parse_float=parse_float,
        )
        with self.connect() as connection:
            for row in connection.execute(
                "SELECT record_json FROM prediction_records ORDER BY ledger_sequence"
            ):
                yield decoder.decode(row["record_json"])

    @staticmethod
    def _next_artifact_stamp(connection, name: str) -> str:
        # Call inside the write transaction: stored_at is the HTTP cache revision.
        # Same-second writes or a clock rollback cannot reuse a published revision.
        # Never change source generated_at to make stale data appear fresh.
        stored_clock = datetime.now(timezone.utc)
        previous = connection.execute(
            "SELECT stored_at FROM artifacts WHERE name=?", (name,)).fetchone()
        if previous:
            prior = datetime.fromisoformat(previous["stored_at"].replace("Z", "+00:00"))
            if prior.tzinfo is None:
                prior = prior.replace(tzinfo=timezone.utc)
            if stored_clock <= prior:
                stored_clock = prior + timedelta(microseconds=1)
        return stored_clock.isoformat(timespec="microseconds")

    @staticmethod
    def _put_artifact(connection, name, generated_at, body, stored_at):
        connection.execute(
            """INSERT INTO artifacts(name,generated_at,payload_json,stored_at)
               VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET
               generated_at=excluded.generated_at,
               payload_json=excluded.payload_json,stored_at=excluded.stored_at""",
            (name, generated_at, body, stored_at),
        )

    @staticmethod
    def _put_fixture_history(connection, kind, details):
        from fixture_history import encode

        keys = [""]
        def rows():
            # An empty key marks an initialized feed, even when it has no events.
            yield kind, "", "null"
            for key, body in details:
                keys.append(key)
                yield kind, key, body

        connection.executemany(
            """INSERT INTO fixture_history VALUES (?,?,?)
               ON CONFLICT(kind, fixture_key) DO UPDATE SET payload_json=excluded.payload_json
               WHERE fixture_history.payload_json<>excluded.payload_json""",
            rows(),
        )
        connection.execute(
            """DELETE FROM fixture_history WHERE kind=? AND fixture_key NOT IN
               (SELECT value FROM json_each(?))""",
            (kind, encode(keys)),
        )

    def get_fixture_history(self, kind, key) -> bytes | None:
        from fixture_history import canonical_key

        key = canonical_key(kind, key)
        with self.connect() as connection:
            row = connection.execute(
                """SELECT fixture_key,payload_json FROM fixture_history
                   WHERE kind=? AND fixture_key IN (?, '') ORDER BY fixture_key DESC LIMIT 1""",
                (kind, key),
            ).fetchone()
        if row is None:
            return None
        if not row["fixture_key"] and kind == "live_odds":
            return b"[]"
        return row["payload_json"].encode("utf-8")

    def store_artifact(self, name: str, payload: Mapping[str, Any]) -> None:
        if name == "picks_v2":
            return self._store_picks_stream(payload)
        from fixture_history import BUILDERS
        # Keep the original, list and detail responses on the same committed revision.
        summary = None
        if name == "live_odds":
            summary = {key: value for key, value in payload.items() if key != "history"}
        elif name == "live_scores":
            summary = dict(payload)
            if isinstance(payload.get("games"), list):
                summary["games"] = [
                    {key: value for key, value in row.items() if key != "timeline"}
                    if isinstance(row, Mapping) else row
                    for row in payload["games"]
                ]
        summary_body = (json.dumps(summary, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                        if summary is not None else None)
        # Encode independent artifacts before reserving SQLite's sole writer.
        # today_combo depends on prior committed state and stays inside the lock.
        body = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                if name != "today_combo" else None)
        with self.transaction() as connection:
            now = self._next_artifact_stamp(connection, name)
            if name == "today_combo":
                from recommendation_history import (POLICY, attach_official_scores, capture_history,
                                                    performance, settle_history, stamp)
                old = connection.execute("SELECT payload_json FROM artifacts WHERE name=?", (name,)).fetchone()
                previous = json.loads(old["payload_json"]) if old else {}
                incoming_at, old_at = stamp(payload.get("generated_at")), stamp(previous.get("generated_at"))
                if old_at and (not incoming_at or incoming_at < old_at):
                    return
                prices = connection.execute("SELECT payload_json FROM artifacts WHERE name='live_odds'").fetchone()
                history = capture_history(payload, previous, datetime.fromisoformat(now))
                from per_event_shadow import capture as capture_event_shadow
                price_payload = json.loads(prices["payload_json"]) if prices else {}
                settle_history(history, price_payload, datetime.fromisoformat(now))
                import choice_history
                choices = choice_history.capture(
                    payload, previous, price_payload, datetime.fromisoformat(now))
                payload = {**payload, "recommendation_policy": POLICY,
                    "recommendation_history": attach_official_scores(history, connection),
                    "recommendation_performance": performance(history),
                    "choice_history": choices,
                    "choice_performance": choice_history.performance(
                        choices, datetime.fromisoformat(now)),
                    "per_event_shadow": capture_event_shadow(
                        payload, previous, price_payload, datetime.fromisoformat(now))}
                summary = {key: value for key, value in payload.items()
                           if key not in {"recommendation_history", "per_event_shadow", "choice_history"}}
                summary_body = json.dumps(summary, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            if body is None:
                body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            self._put_artifact(connection, name, payload.get("generated_at"), body, now)
            if summary_body is not None:
                self._put_artifact(connection, f"{name}_summary", payload.get("generated_at"), summary_body, now)
            if name in BUILDERS:
                self._put_fixture_history(connection, name, BUILDERS[name](payload))

    @staticmethod
    def _put_spooled_artifact(connection, name, generated_at, stored_at, spool, size):
        connection.execute("""INSERT INTO artifacts(name,generated_at,payload_json,stored_at)
            VALUES (?,?,CAST(zeroblob(?) AS TEXT),?)
            ON CONFLICT(name) DO UPDATE SET generated_at=excluded.generated_at,
            payload_json=excluded.payload_json,stored_at=excluded.stored_at""",
            (name, generated_at, size, stored_at))
        rowid = connection.execute("SELECT rowid FROM artifacts WHERE name=?", (name,)).fetchone()[0]
        remaining = size
        with connection.blobopen("artifacts", "payload_json", rowid) as blob:
            while remaining:
                size_to_read = min(remaining, 1024 * 1024)
                chunk = spool.read(size_to_read)
                if not chunk or len(chunk) > size_to_read:
                    raise ValueError("picks spool size changed during copy")
                blob.write(chunk)
                remaining -= len(chunk)

    def _store_picks_stream(self, payload):
        # Both documents are encoded before taking SQLite's sole writer.
        # The spool bounds RAM and readers keep the previous committed pair.
        with tempfile.TemporaryFile(mode="w+b", prefix="proto-picks-") as spool:
            full_size = sum(spool.write(chunk) for chunk in _json_chunks(payload))
            slip_size = sum(spool.write(fragment.encode("utf-8")) for fragment in _slip_json_fragments(payload))
            spool.seek(0)
            generated_at = payload.get("generated_at")
            with self.transaction() as connection:
                now = self._next_artifact_stamp(connection, "picks_v2")
                self._put_spooled_artifact(connection, "picks_v2", generated_at, now, spool, full_size)
                self._put_spooled_artifact(connection, "picks_slip", generated_at, now, spool, slip_size)

    def get_artifact(self, name: str) -> dict[str, Any] | None:
        if name == "picks_v2" and ijson is not None:
            # Keep rowid and blob on one snapshot even if a writer replaces the
            # artifact between those operations. Never materialize the TEXT value.
            with self.connect() as connection:
                connection.execute("BEGIN")
                row = connection.execute(
                    "SELECT rowid FROM artifacts WHERE name=?", (name,)
                ).fetchone()
                if row is None:
                    return None
                with connection.blobopen("artifacts", "payload_json", row[0], readonly=True) as blob:
                    try:
                        try:
                            return _build_json(_strict_json_events(blob))
                        except InvalidOperation:
                            # Extremely long exponents exceed Decimal's bounds.
                            # Rebuild from the same snapshot using float-compatible
                            # token validation; never reuse a partially built tree.
                            blob.seek(0)
                            return _build_json(_python_json_events(blob))
                    except JSONError as exc:
                        # Match the previous public exception type without loading
                        # or exposing the potentially large malformed payload.
                        raise json.JSONDecodeError(str(exc), "", 0) from exc
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM artifacts WHERE name=?", (name,)
            ).fetchone()
        return json.loads(row["payload_json"]) if row is not None else None

    def get_artifact_gzip(self, name: str):
        """Compress committed UTF-8 TEXT without expanding it in the HTTP parent."""
        with self.connect() as connection:
            connection.execute("BEGIN")
            row = connection.execute("SELECT rowid,stored_at FROM artifacts WHERE name=?", (name,)).fetchone()
            if row is None:
                return None
            output, digest = io.BytesIO(), hashlib.sha256()
            with connection.blobopen("artifacts", "payload_json", row[0], readonly=True) as blob:
                with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=3, mtime=0) as stream:
                    while chunk := blob.read(65536):
                        digest.update(chunk)
                        stream.write(chunk)
            return output.getvalue(), row["stored_at"], 'W/"' + digest.hexdigest() + '"'

    def odds_collection_context(self) -> dict[str, Any] | None:
        """Read collection hints/seeds without decoding the full picks tree in Python.

        SQLite still parses the JSON artifact. A read transaction keeps metadata
        and seeds on the same revision; it does not reserve the writer lock.
        """
        with self.connect() as connection:
            connection.execute("BEGIN")
            row = connection.execute("""
                SELECT generated_at, json_extract(payload_json, '$.rounds') AS rounds
                FROM artifacts WHERE name='picks_v2'
            """).fetchone()
            if row is None:
                return None
            result = {"generated_at": row["generated_at"],
                      "rounds": json.loads(row["rounds"]) if row["rounds"] else [], "live": []}
            for game in connection.execute("""
                SELECT json_extract(g.value, '$.round') AS round,
                       (SELECT json_group_array(json_object(
                           '게임번호',json_extract(o.value, '$.게임번호'),
                           'market',json_extract(o.value, '$.market'),
                           'label',json_extract(o.value, '$.label'),
                           '배당',json_extract(o.value, '$.배당')))
                        FROM json_each(CASE WHEN json_type(g.value, '$.options')='array'
                            THEN json_extract(g.value, '$.options') ELSE '[]' END) o) AS options
                FROM artifacts a, json_each(a.payload_json, '$.live') g
                WHERE a.name='picks_v2' AND g.type='object'
            """):
                result["live"].append({"round": game["round"],
                                       "options": json.loads(game["options"])})
            return result

    def iter_recommendation_context(self):
        """Project only recommendation inputs, avoiding a full picks Python tree."""
        fields = ("date", "sport", "league", "home", "away", "decision_snapshot", "options",
                  "근거해설", "해설", "근거해설방식", "해설방식", "경기근거")
        projection = ",".join(f"'{key}',json_extract(g.value, '$.{key}')" for key in fields)
        with self.connect() as connection:
            # Both sections must belong to one revision, even if a writer
            # publishes new picks while the consumer yields between rows.
            connection.execute("BEGIN")
            for section in ("live", "past"):
                for row in connection.execute(
                    f"SELECT json_object({projection}) FROM artifacts a, "
                    "json_each(a.payload_json, ?) g WHERE a.name='picks_v2'",
                    (f"$.{section}",),
                ):
                    yield json.loads(row[0])

    def get_artifact_json(self, name: str) -> tuple[str, str] | None:
        """Return the stored wire payload and revision without decoding it."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json,stored_at FROM artifacts WHERE name=?", (name,)
            ).fetchone()
        if row is None:
            return None
        return str(row["payload_json"]), str(row["stored_at"])

    def proto_team_labels(self) -> list[dict[str, Any]]:
        """Read only alias-matching fields, not the full prediction object graph.

        SQLite still parses the document, but Python never materializes player
        histories, options or the prediction ledger for a team-name lookup.
        Both sections are read from one consistent statement/snapshot.
        """
        with self.connect() as connection:
            rows = connection.execute("""
                SELECT json_extract(g.value, '$.sport') AS sport,
                       json_extract(g.value, '$.date') AS date,
                       json_extract(g.value, '$.home') AS home,
                       json_extract(g.value, '$.away') AS away
                FROM artifacts a, json_each(a.payload_json) section,
                     json_each(CASE WHEN section.key IN ('live', 'past')
                                    AND section.type='array' THEN section.value ELSE '[]' END) g
                WHERE a.name='picks_v2' AND section.key IN ('live', 'past')
                  AND g.type='object'
            """)
            return [dict(row) for row in rows]

    def artifact_metadata(self, name: str, *, include_size: bool = True) -> dict[str, Any] | None:
        columns = "name,generated_at,stored_at"
        if include_size:
            columns += ",length(CAST(payload_json AS BLOB)) payload_bytes"
        with self.connect() as connection:
            row = connection.execute(
                f"SELECT {columns} FROM artifacts WHERE name=?", (name,)
            ).fetchone()
        return dict(row) if row is not None else None

    def export_artifact(self, name: str, path: Path, *, indent: int | None = 1) -> None:
        payload = self.get_artifact(name)
        if payload is None:
            raise KeyError(name)
        _atomic_json(path, payload, indent=indent)

    def counts(self) -> dict[str, int]:
        with self.connect() as connection:
            return {
                name: int(connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                for name in ("odds_snapshots", "prediction_records", "artifacts")
            }

    def migration_is_current(self, source: str, fingerprint: str) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT fingerprint FROM migration_state WHERE source=?", (source,)
            ).fetchone()
        return row is not None and row["fingerprint"] == fingerprint

    def mark_migrated(self, source: str, fingerprint: str, row_count: int) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO migration_state(source,fingerprint,imported_at,row_count)
                   VALUES (?,?,?,?) ON CONFLICT(source) DO UPDATE SET
                   fingerprint=excluded.fingerprint,
                   imported_at=excluded.imported_at,row_count=excluded.row_count""",
                (source, fingerprint, now, int(row_count)),
            )


def _atomic_json(path: Path, payload: Any, *, indent: int | None = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".json-export.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=indent),
                         encoding="utf-8")
    temporary.replace(path)


def load_artifact(name: str, path: Path) -> dict[str, Any] | None:
    """Load runtime state from its only valid source for this environment."""
    if database_enabled():
        return RuntimeDatabase().get_artifact(name)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def load_document(name: str, path: Path) -> Any | None:
    """DB misses remain misses; old exported files must never re-enter production."""
    if database_enabled():
        return RuntimeDatabase().get_document(name)
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def read_frame(name: str, path: Path, **kwargs):
    """Read typed tabular inputs directly from DB; path is a dev fixture only."""
    from runtime_frames import read_frame as read
    return read(name, path, **kwargs)


def persist_frame(name: str, frame, path: Path) -> None:
    if database_enabled():
        from runtime_frames import frame_rows
        RuntimeDatabase().replace_dataset_rows(name, frame_rows(frame), list(frame.columns))
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        frame.to_csv(path, index=False)


def persist_document(name: str, payload: Any, path: Path,
                     *, indent: int | None = 1) -> None:
    """운영에서는 DB에만 저장하고, 개발 환경에서만 파일 fixture를 갱신한다."""
    if database_enabled():
        RuntimeDatabase().put_document(name, payload)
    else:
        _atomic_json(path, payload, indent=indent)


def persist_artifact(name: str, payload: Mapping[str, Any], path: Path,
                     *, indent: int | None = 1) -> None:
    """운영 산출물은 DB에만 저장한다. ``path``는 로컬 fixture 전용이다."""
    if database_enabled():
        RuntimeDatabase().store_artifact(name, payload)
    else:
        _atomic_json(path, payload, indent=indent)


# Explicit legacy/offline JSON export set. The production site reads the DB API;
# collectors and supervisor never invoke this exporter in DB-native mode.
SITE_ARTIFACTS = ("live_odds", "picks", "picks_v2", "today", "today_combo",
                  "live_scores", "loss_grades", "combo", "info_lag")
# 폴링마다 바뀌는 실시간 산출물은 압축(indent 없음)으로 내보낸다.
_COMPACT_SITE_ARTIFACTS = {"live_odds", "live_scores"}


def export_site_artifacts(root: Path | None = None) -> list[str]:
    """DB 정본 산출물을 사이트가 읽는 ``docs/data/*.json`` 으로 내보낸다.

    운영(``PROODD_DB_PATH`` 설정)에서만 동작한다. DB에 없는 이름은 조용히 건너뛴다.
    실제로 내보낸 산출물 이름 목록을 돌려준다.
    """
    if not database_enabled():
        return []
    base = (root or ROOT) / "docs" / "data"
    database = RuntimeDatabase()
    written: list[str] = []
    for name in SITE_ARTIFACTS:
        indent = None if name in _COMPACT_SITE_ARTIFACTS else 1
        try:
            database.export_artifact(name, base / f"{name}.json", indent=indent)
        except KeyError:
            continue
        written.append(name)
    return written
