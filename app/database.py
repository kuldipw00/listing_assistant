import sqlite3
import re
from pathlib import Path

from app.models import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL CHECK(source IN ('dar_global', 'wasalt')),
  url TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  location TEXT,
  price TEXT,
  bedrooms TEXT,
  property_type TEXT,
  image_url TEXT,
  scraped_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE VIRTUAL TABLE IF NOT EXISTS listing_search USING fts5(
  title, description, location, property_type, content='listings', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS listings_ai AFTER INSERT ON listings BEGIN
  INSERT INTO listing_search(rowid, title, description, location, property_type)
  VALUES (new.id, new.title, new.description, new.location, new.property_type);
END;
CREATE TRIGGER IF NOT EXISTS listings_ad AFTER DELETE ON listings BEGIN
  INSERT INTO listing_search(listing_search, rowid, title, description, location, property_type)
  VALUES ('delete', old.id, old.title, old.description, old.location, old.property_type);
END;
CREATE TRIGGER IF NOT EXISTS listings_au AFTER UPDATE ON listings BEGIN
  INSERT INTO listing_search(listing_search, rowid, title, description, location, property_type)
  VALUES ('delete', old.id, old.title, old.description, old.location, old.property_type);
  INSERT INTO listing_search(rowid, title, description, location, property_type)
  VALUES (new.id, new.title, new.description, new.location, new.property_type);
END;
CREATE INDEX IF NOT EXISTS idx_listings_source ON listings(source);
"""

STOP_WORDS = frozenset({"a", "an", "and", "are", "below", "find", "for", "in", "list", "me", "of", "please", "show", "the", "under", "with"})
TERM_ALIASES = {"apartments": "apartment", "flats": "apartment", "homes": "house", "properties": "property", "villas": "villa", "projects": "project", "bedrooms": "bedroom"}


def search_terms(query: str) -> list[str]:
    terms = []
    for raw in re.findall(r"[\w]+", query.lower(), flags=re.UNICODE):
        term = TERM_ALIASES.get(raw, raw)
        if len(term) > 1 and term not in STOP_WORDS and term not in terms:
            terms.append(term)
    return terms[:12]


class ListingRepository:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def _connection(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        return con

    def initialise(self) -> None:
        with self._connection() as con:
            con.executescript(SCHEMA)

    def upsert(self, listing: Listing) -> None:
        payload = listing.model_dump(mode="json")
        payload["url"] = str(payload["url"])
        with self._connection() as con:
            con.execute(
                """INSERT INTO listings(source,url,title,description,location,price,bedrooms,property_type,image_url)
                VALUES (:source,:url,:title,:description,:location,:price,:bedrooms,:property_type,:image_url)
                ON CONFLICT(url) DO UPDATE SET source=excluded.source,title=excluded.title,
                description=excluded.description,location=excluded.location,price=excluded.price,
                bedrooms=excluded.bedrooms,property_type=excluded.property_type,image_url=excluded.image_url,
                scraped_at=CURRENT_TIMESTAMP""",
                payload,
            )

    def search(self, query: str, source: str = "all", limit: int = 6) -> list[Listing]:
        # FTS syntax is never exposed directly: quoted tokens prevent operator injection.
        tokens = search_terms(query)
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{token}"' for token in tokens)
        source_filter = "" if source == "all" else " AND l.source = ?"
        params: list[object] = [fts_query]
        if source != "all":
            params.append(source)
        params.append(limit)
        sql = f"""SELECT l.* FROM listing_search s JOIN listings l ON l.id=s.rowid
                  WHERE listing_search MATCH ?{source_filter}
                  ORDER BY bm25(listing_search) LIMIT ?"""
        with self._connection() as con:
            rows = con.execute(sql, params).fetchall()
        return [Listing(**dict(row)) for row in rows]

    def recent(self, source: str = "all", limit: int = 20) -> list[Listing]:
        where, params = ("", [limit]) if source == "all" else ("WHERE source = ?", [source, limit])
        with self._connection() as con:
            rows = con.execute(f"SELECT * FROM listings {where} ORDER BY scraped_at DESC LIMIT ?", params).fetchall()
        return [Listing(**dict(row)) for row in rows]

    def count(self) -> int:
        with self._connection() as con:
            return int(con.execute("SELECT count(*) FROM listings").fetchone()[0])

    def counts_by_source(self) -> dict[str, int]:
        with self._connection() as con:
            rows = con.execute("SELECT source, count(*) AS total FROM listings GROUP BY source").fetchall()
        return {str(row["source"]): int(row["total"]) for row in rows}
