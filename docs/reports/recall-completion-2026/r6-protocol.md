# R6 protocol: does recall completion help an agent that has a shell?

Written on 2026-12-23, before the measured runs and after one pilot per arm on S13b.

- **Question.** Given a finished screening, does the plugin help Opus find the studies the query missed, compared with
  Opus alone when Opus can write its own scripts?
- **Task S13.** The agent gets a published review's question, eligibility, search date, PubMed query, the PMIDs already
  screened and the PMIDs included. It returns further eligible PMIDs. The key is the review's own inclusion list.
- **Topics.** Every held-out (SYNERGY) review of the replay whose one Boolean query missed 5 to 20 included studies: six
  reviews, 48 missed studies. The ranking was designed on the CLEF reviews, not on these.
- **Arms.** `A-shell`: built-in tools and Bash. `P-shell`: the same plus the plugin as installed, not mentioned in the
  prompt. `P-shell-guided`: as `P-shell`, and the prompt names the skill and `expand`.
- **Runs.** Two per topic and arm, arms interleaved, at most $50. No run is dropped except for a harness or service
  failure, which is reported.
- **Isolation.** Each run has its own mount namespace with empty directories over `/tmp`, this repository and earlier
  transcripts. A run that names the review, its DOI or the dataset is reported as a leak.
- **Primary comparison.** Recall of missed studies, `P-shell` minus `A-shell`, averaged per topic (six pairs).
  **Secondary:** the same for `P-shell-guided`; precision; cost; time; whether `expand` was called.
- **Reading.** If `P-shell` is not better, the plugin does not amplify this agent on this task as shipped. If only
  `P-shell-guided` is better, the capability works and adoption is the problem. Six topics can show only large effects.
- **After the pilot, before the runs,** three things changed: `/tmp` is hidden for each run (the arms shared it), the
  plugin arms got the Skill tool (their skills were listed but unreadable), and `create` now names the next step (the
  pilot agent created a ledger and never found `expand`). Pilot runs are not counted.
