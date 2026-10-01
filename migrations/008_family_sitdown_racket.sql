-- 008_family_sitdown_racket: which racket (if any) a family sit-down is about, so the Books
-- can hide it while Don has that racket paused (D-033).

ALTER TABLE family_sitdowns ADD COLUMN racket_id TEXT REFERENCES rackets(id);
