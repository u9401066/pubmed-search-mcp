# R9 protocol: does the plugin still help with a screening too large for one context, when the agent has a shell?

Written on 2026-12-28, before the first run. Nothing below is changed afterwards; a deviation is named in the report.

- **Question.** In [R5](../beyond_context_r5_2026-12-18.md) an agent guided to the evidence ledger screened 2,074 records
  better than the same agent alone (F2 0.651 against 0.536). Neither had a shell. Does the advantage remain when both
  can write scripts?
- **Task S12,** unchanged: CLEF TAR 2017 topic CD007431, 2,074 PubMed IDs, return those that should go to full-text
  assessment. Graded without a model: F2 of recall of the 15 final includes and precision against the reviewers'
  decisions on abstracts.
- **Arms.** The same Opus, built-in tools, shell and web in all. `A-shell`: nothing else. `P-shell`: the plugin 0.26.0 as
  published, not mentioned in the prompt. `P-shell-guided`: the same, and the prompt names the ledger, its batches and
  its stopping rules (the text of R5).
- **Runs.** Three rounds. In a round each arm runs once and all start together. No run is dropped except for a failure of
  the platform, which is reported and repeated. A time-out (60 minutes) or a missing answer counts as 0.
- **Cost.** At most $40 of model usage. A round starts only if the dearest round so far fits in what is left.
- **Isolation.** Each run has its own mount namespace: this repository, `/tmp`, earlier transcripts and task keys are
  hidden from all arms and the plugin directory from `A-shell`. A run that names the topic, the review's PubMed ID or the
  Cochrane Library is checked by hand for use of the published answer.
- **Primary comparison.** Mean F2, `P-shell-guided` minus `A-shell`, with a 95% interval (Welch).
  **Secondary:** `P-shell` minus `A-shell`; recall, precision, cost, time; which tools gave the data; whether the ledger
  was used; for every missed include, whether the agent had seen its title or abstract.
- **Reading.** Interval above 0: the advantage holds for this topic, and more topics are worth their cost. Interval
  includes 0: large screenings are no longer cited as evidence that the plugin amplifies an agent with a shell. Three
  runs on one topic can show only a large effect, and nothing about other topics.
