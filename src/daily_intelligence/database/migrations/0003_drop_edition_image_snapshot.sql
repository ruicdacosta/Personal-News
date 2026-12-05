-- Category thumbnails were removed after visual review: Discord anchors an
-- embed thumbnail beside the body and squeezes the two-column inline grid.
-- The frozen edition no longer needs an image snapshot; article images remain
-- in articles.image_url as feed metadata.

ALTER TABLE edition_articles DROP COLUMN image_url_snapshot;
