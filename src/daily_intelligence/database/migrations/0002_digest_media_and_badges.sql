-- Digest media and revision snapshots.
--
-- revised_at is sticky: it records the first collection where an existing
-- article's content hash changed, so an UPDATE badge does not disappear on the
-- next unchanged poll. The edition columns freeze the visual inputs used when
-- the payload was built, keeping expected_messages() byte-identical.

ALTER TABLE articles ADD COLUMN revised_at TEXT;

ALTER TABLE edition_articles ADD COLUMN image_url_snapshot TEXT;

ALTER TABLE edition_articles ADD COLUMN badge_snapshot TEXT;
