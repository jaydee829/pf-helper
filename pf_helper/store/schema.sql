CREATE TABLE IF NOT EXISTS entries (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    traits      TEXT NOT NULL,   -- comma-separated
    level       INTEGER,
    source_book TEXT,
    text        TEXT NOT NULL,
    stats_json  TEXT NOT NULL DEFAULT '[]',  -- JSON array of [label, value] pairs
    source_url  TEXT NOT NULL DEFAULT '',     -- AON page link
    license     TEXT,                         -- 'ORC', 'OGL', or NULL when unknown
    former_names TEXT NOT NULL DEFAULT '',    -- pre-rename names, one per line
    remastered_in TEXT,                       -- JSON {name, category, source_url} or NULL
    raw_json    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entries_category ON entries(category);
-- COLLATE NOCASE so case-insensitive get_by_name lookups use the index
-- instead of a full table scan.
CREATE INDEX IF NOT EXISTS idx_entries_name ON entries(name COLLATE NOCASE);
-- Names within one category, in name order: what /lookup's autocomplete reads on
-- every keystroke once a category is chosen. Without it, a rare category and a
-- common first letter mean reading thousands of entries to find a few.
CREATE INDEX IF NOT EXISTS idx_entries_category_name ON entries(category, name COLLATE NOCASE);
-- Only the few hundred renamed entries. A name that no entry has falls through to
-- the former-name lookup, which without this reads the whole table: seconds on a
-- small host, for every misspelt name.
CREATE INDEX IF NOT EXISTS idx_entries_former_names ON entries(former_names)
    WHERE former_names != '';
-- Everything a listing filters and orders by (category, level range, traits,
-- book; by level then name), so that it is answered from this index without
-- reading the rows, which carry several KB of text and source JSON each. On the
-- live index that is the difference between 20-350 ms and 1-65 ms a listing.
-- An index built before this existed is still served, at the slower speed.
CREATE INDEX IF NOT EXISTS idx_entries_browse
    ON entries(category, level, name COLLATE NOCASE, traits, source_book);

-- External-content FTS5 table over the searchable fields.
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    name,
    category UNINDEXED,
    traits,
    text,
    former_names,
    content='entries',
    content_rowid='rowid'
);
