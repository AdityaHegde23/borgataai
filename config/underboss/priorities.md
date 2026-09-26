# Priorities (master data)

What P1–P4 mean for a racket, and the routing rules code enforces from them. Code reads the
thresholds from `config/borgata.toml`; this file is the human-readable source that the
Underboss agent's prompt also includes. Change both together. See docs/DECISIONS.md D-003/D-004.

| Priority | Meaning | Capo crew | Queue |
|---|---|---|---|
| **P1** | Business-critical; Don is waiting on it | **Claude (Opus) always** — crew floor `claude` | First |
| **P2** | Important, this week | Local by default; may upgrade to Claude | After P1 |
| **P3** | Normal (default for new rackets) | Local by default; may upgrade to Claude | After P2 |
| **P4** | Background / nice to have | Local by default; may upgrade to Claude | Last; starvation guard lets it progress |

## Routing rules (enforced in code)

1. **Crew floor** (`capo/crew_floor.py`): Claude if the racket is P1, the racket's `crew` is `claude`, the job is `critical`, or the trade says so. Nobody can go below the floor.
2. **Upgrade** (engine): a P2–P4 hit queued on the local crew for longer than `upgrade_wait_min` while the local Capo lane is busy moves to Claude if the Bank is open, weekly utilization is below `upgrade_ceiling` and the racket allows escalation.
3. **Bank closed** (weekly utilization ≥ `bank_close_at`, a limit rejection, or Don closed it): no upgrades; Claude requests above the floor run locally; Claude-floor work (P1, critical) waits for the reset. A P1 fires if P1 work is waiting on a closed Bank.
4. **Local lanes**: one local Capo at a time; Consigliere/Underboss ticks on the local crew run in a second slot alongside it.
5. **Queue order**: racket priority (boosted rackets just after P1) → job priority → deadline → age.

## Alerts

Only P1 alerts reach Don's phone (§8.6). Everything else stays on the Books.
