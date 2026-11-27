from pathlib import Path
from contextlib import closing
import csv
import sqlite3
from .normalization import normalize_arabic
from .lexical_search import ensure_index, phrase_across
from .person_names import credible_alias, name_lookup
from .topic_witnesses import has_pilot

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "library.sqlite3"
DEFAULT_SOURCE = ROOT / "data" / "source.mARkdown"
DEFAULT_DICTIONARY = ROOT / "reference" / "topic_dictionary.csv"


def connect(db_path=DEFAULT_DB) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path), timeout=60)
    connection.row_factory = sqlite3.Row
    connection.create_function("arabic_normalize", 1, normalize_arabic, deterministic=True)
    connection.create_function("lexical_phrase_across", 3, phrase_across, deterministic=True)
    connection.create_function("person_name_lookup", 1, name_lookup, deterministic=True)
    connection.create_function("credible_person_alias", 2, credible_alias, deterministic=True)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=60000")
    return connection


def import_dictionary(connection, dictionary_path=DEFAULT_DICTIONARY):
    with Path(dictionary_path).open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            category = connection.execute("SELECT id FROM topics WHERE parent_id IS NULL AND name=?", (row["الباب"],)).fetchone()
            if category is None:
                category_id = connection.execute("INSERT INTO topics(name) VALUES (?)", (row["الباب"],)).lastrowid
            else:
                category_id = category["id"]
            connection.execute("INSERT INTO topics(parent_id,name,search_terms_csv,dictionary_status) VALUES (?,?,?,?) ON CONFLICT(parent_id,name) DO UPDATE SET search_terms_csv=excluded.search_terms_csv,dictionary_status=excluded.dictionary_status",
                               (category_id, row["الموضوع"], row["الألفاظ المقترحة"], row["حالة التوثيق"]))


def initialize(db_path=DEFAULT_DB, dictionary_path=DEFAULT_DICTIONARY):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(db_path)) as connection, connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript((ROOT / "db" / "schema.sql").read_text(encoding="utf-8-sig"))
        ensure_index(connection)
        if has_pilot(connection):
            curation_schema = ROOT / "backend" / "curation_schema.sql"
            if curation_schema.exists():
                connection.executescript(curation_schema.read_text(encoding="utf-8-sig"))
            connection.execute("CREATE INDEX IF NOT EXISTS idx_pilot_evidence_segment ON pilot_evidence(segment_id)")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_pilot_events_evidence ON pilot_events(evidence_id)")
        if dictionary_path and Path(dictionary_path).exists():
            import_dictionary(connection, dictionary_path)
