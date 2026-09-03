import sqlite3
import re
from pathlib import Path

from app.models import Listing, QueryPlan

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

STOP_WORDS = frozenset({"a", "an", "and", "are", "available", "below", "find", "for", "from", "get", "in", "list", "located", "looking", "me", "of", "please", "show", "the", "under", "want", "what", "which", "with"})
GENERIC_CATALOGUE_WORDS = frozenset({"catalogue", "listings", "properties", "property"})
TERM_ALIASES = {"apartments": "apartment", "flats": "apartment", "homes": "house", "villas": "villa", "projects": "project", "bedrooms": "bedroom"}


def search_terms(query: str) -> list[str]:
    terms = []
    for raw in re.findall(r"[\w]+", query.lower(), flags=re.UNICODE):
        if raw in GENERIC_CATALOGUE_WORDS:
            continue
        term = TERM_ALIASES.get(raw, raw)
        if (len(term) > 1 or term.isdigit()) and term not in STOP_WORDS and term not in terms:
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
            raw_words = set(re.findall(r"[\w]+", query.lower(), flags=re.UNICODE))
            return self.recent(source, limit) if raw_words & GENERIC_CATALOGUE_WORDS else []
        # Prefix matching handles simple inflections (bedroom/bedrooms) while AND
        # prevents filters such as "3 bedrooms" from returning one-bedroom records.
        fts_query = " AND ".join(f'"{token}"*' for token in tokens)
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

    @staticmethod
    def _price_bounds(price: str | None) -> tuple[float, float] | None:
        if not price:
            return None
        values = []
        for raw in re.findall(r"\d[\d,.]*", price):
            try:
                values.append(float(raw.replace(",", "")))
            except ValueError:
                continue
        return (min(values), max(values)) if values else None

    def search_plan(self, plan: QueryPlan, source: str = "all") -> list[Listing]:
        records = self.recent(source, 1_000)
        if plan.location:
            needle = plan.location.casefold()
            records = [item for item in records if needle in (item.location or "").casefold()]
        if plan.property_type:
            needle = plan.property_type.casefold()
            records = [item for item in records if needle in " ".join((item.property_type or "", item.title)).casefold()]
        if plan.bedrooms is not None:
            bedroom = str(plan.bedrooms)
            records = [item for item in records if bedroom in re.findall(r"\d+", item.bedrooms or "")]
        if plan.min_price is not None:
            records = [item for item in records if (bounds := self._price_bounds(item.price)) and bounds[1] >= plan.min_price]
        if plan.max_price is not None:
            records = [item for item in records if (bounds := self._price_bounds(item.price)) and bounds[0] <= plan.max_price]
        if plan.sort in {"price_asc", "price_desc"}:
            records = [item for item in records if self._price_bounds(item.price)]
            endpoint = 0 if plan.sort == "price_asc" else 1
            records.sort(key=lambda item: self._price_bounds(item.price)[endpoint], reverse=plan.sort == "price_desc")
        return records[:plan.limit]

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
