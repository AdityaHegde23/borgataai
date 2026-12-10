-- 016_jimmy_turn: which hit answered a spoken question (docs/jimmy/README.md).
-- The Jimmy tab joins the ear's spans (by question) to the turn's spans (by hit).

ALTER TABLE questions ADD COLUMN hit_id TEXT;
