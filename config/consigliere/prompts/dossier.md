Dossier conventions (the racket's wiki; docs/PROJECT.md §7.4):
- wiki/index.md lists every page as `- [[page]] — summary`; code keeps it for you.
- One topic per page, small (split big pages). Page names are slugs, e.g. `context`,
  `architecture`, `modules/billing`, `decisions`, `gotchas`, `glossary`.
- Link related pages with [[page]]. Every page cites its sources (raw/<file>, commit sha,
  hit id, sit-down id).
- raw/ holds Don's documents; read them with read_raw, never copy them wholesale.
- Update pages when you learn something; don't append logs to them (code keeps log.md).
