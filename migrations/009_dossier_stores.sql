-- 009_dossier_stores: dossier facts, the dossier search index and the old-jobs index move
-- out of the family DB into each dossier's own index.db (D-037): `<racket>/.borgata/index.db`
-- for a racket, `<dossiers_root>/underboss/index.db` for the Underboss. `borgata relocate`
-- copies existing facts there first; the derived indexes are rebuilt from the files and git.
-- The engine refuses to apply this while the old tables still hold rows (see db.migrate).

DROP TABLE IF EXISTS dossier_vectors;
DROP TABLE IF EXISTS dossier_fts;
DROP TABLE IF EXISTS dossier_links;
DROP TABLE IF EXISTS dossier_pages;
DROP TABLE IF EXISTS dossier;
DROP TABLE IF EXISTS old_job_vectors;
DROP TABLE IF EXISTS old_jobs_fts;
DROP TABLE IF EXISTS old_jobs_state;
DROP TABLE IF EXISTS old_jobs;
