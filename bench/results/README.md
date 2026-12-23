# Results

The reports here were produced with the scripts in `bench/` and are kept so the numbers in
docs/EVALUATION.md can be checked.

| file | what |
| --- | --- |
| `agent_prs.md` | 448 agent pull requests, final engine (fingerprint `4dc045ef5d83d9a4`) |
| `labels_agent_prs.csv` | every error finding in that run, hand-checked in the source |
| `human_commits_tuning.md` | 240 human commits used while fixing false alarms |
| `human_commits_heldout.md` | 240 different human commits, run once before any fix for them |
| `labels_human_heldout.csv` | the three held-out commits with an error, hand-checked |

The two human-commit reports were run on engine `71ed9698d4ad52ba`. The only engine change
after that (commit "Held-out false alarms") can remove findings and never adds one, so
the tuning set stays at zero errors; the held-out report is kept exactly as measured.
