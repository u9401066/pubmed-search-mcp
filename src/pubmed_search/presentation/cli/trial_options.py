"""Options, columns and help of ``trials``. Imports nothing heavy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .options import DEFAULT_PAGE, _command, _OnceAction, _output_options, _positive, _year_not_day

if TYPE_CHECKING:
    import argparse

TRIAL_DEFAULT_FIELDS = (
    "nct",
    "status",
    "allocation",
    "phase",
    "enrollment",
    "enrollment_type",
    "start_year",
    "completion_year",
    "results_posted",
    "result_pmids",
    "result_sources",
    "conditions",
    "interventions",
    "title",
)
TRIAL_FIELDS = (
    *TRIAL_DEFAULT_FIELDS,
    "arms",
    "arm_descriptions",
    "intervention_descriptions",
    "masking",
    "intervention_model",
    "study_type",
    "primary_outcomes",
    "secondary_outcomes",
    "start_date",
    "start_date_type",
    "primary_completion_date",
    "primary_completion_date_type",
    "completion_date",
    "completion_date_type",
    "submitted_date",
    "registered_date",
    "results_date",
    "sponsor",
    "collaborators",
    "countries",
    "keywords",
    "secondary_ids",
    "aliases",
    "official_title",
    "doubtful_pmids",
    "derived_pmids",
    "background_pmids",
    "url",
    "org_study_id",
    "acronym",
    "primary_outcome_descriptions",
    "secondary_outcome_descriptions",
)
#: Columns of ``trials --papers`` that say how a paper is tied to a trial.
PAIR_FIELDS = ("nct", "pmid", "link", "role", "registrations", "primary_completion")
#: Columns of ``trials --adverse``: the totals of each group of a trial.
ADVERSE_DEFAULT_FIELDS = (
    "nct",
    "group",
    "group_title",
    "group_description",
    "serious_affected",
    "serious_at_risk",
    "other_affected",
    "other_at_risk",
    "deaths_affected",
    "deaths_at_risk",
    "time_frame",
)
ADVERSE_FIELDS = (*ADVERSE_DEFAULT_FIELDS, "other_threshold", "reporting_description")
#: Columns of ``trials --event``: one posted term in one group.
EVENT_DEFAULT_FIELDS = (
    "nct",
    "group",
    "group_title",
    "kind",
    "organ_system",
    "term",
    "affected",
    "at_risk",
    "events",
    # Without it two rows of one term, such as "Infection" of the bladder and of the lung, look the same.
    "notes",
)
EVENT_FIELDS = (
    *EVENT_DEFAULT_FIELDS,
    "vocabulary",
    "assessment",
    "group_description",
    "time_frame",
    "other_threshold",
    "reporting_description",
)
#: Columns of ``trials --outcomes``: a value in one group, or an analysis of several groups.
OUTCOME_DEFAULT_FIELDS = (
    "nct",
    "outcome",
    "type",
    "title",
    "time_frame",
    "kind",
    "group",
    "group_title",
    "class",
    "category",
    "participants",
    "units_analyzed",
    "statistic",
    "value",
    "unit",
    "spread",
    "lower",
    "upper",
    "dispersion",
    "p_value",
    "method",
    "test",
    "notes",
)
OUTCOME_FIELDS = (
    *OUTCOME_DEFAULT_FIELDS,
    "description",
    "population",
    "group_descriptions",
    "outcome_participants",
    "denominator_unit",
    "ci_percent",
    "ci_sides",
    "tested_noninferiority",
    "anticipated_posting",
)

_EPILOG = """\
Columns beside the default ones (--fields +arms,masking adds them, --fields all prints every one):
  arms               TYPE: label [interventions]; arm_descriptions and intervention_descriptions have the text
  masking            with who is masked; intervention_model, study_type
  primary_outcomes   measure [time frame]; secondary_outcomes; primary_outcome_descriptions and
                     secondary_outcome_descriptions have the text
  start_date, primary_completion_date, completion_date   with _type: ACTUAL or ESTIMATED
  submitted_date     first sent to the registry; registered_date, results_date: when it posted trial and results
  org_study_id       the sponsor's own number of the study; secondary_ids: numbers elsewhere; aliases: earlier NCT ones
  acronym, official_title, sponsor, collaborators, countries, keywords, url
  doubtful_pmids, derived_pmids, background_pmids   the registry's references that are not in result_pmids
Values are the registry's codes: NA is its own 'not applicable', an empty cell is not stated.

result_pmids has the references the sponsor entered as results and that are not older than the trial, and the
papers in PubMed that carry its number in databank list, title or abstract, are typed as a trial and do not say
that they are a protocol, secondary analysis or review (one that does not say so is among them). result_sources
says which: PMID:registry, PMID:pubmed or both, and after it what speaks against the paper in PubMed's record:
  before_completion   from before the primary completion: an interim or baseline report at best
  3_trials            it names so many registrations, so it may be about another trial or pool several
  another_trial       the sponsor entered it, and it names another registration and not this one
  protocol, review, comment ...  what a paper the sponsor entered says it is (as role below)
  not_in_pubmed       PubMed has no record of the PMID the sponsor entered
No mark means that nothing of this was found, not that the paper reports the outcome.
Empty means that no paper is linked to the registration, not that none is published.
These two columns read PubMed for every trial: for a fast listing of a large set choose --fields without them.

A number of another registry (jRCT, UMIN, ISRCTN, NTR, NL-OMON, ACTRN, ChiCTR, CTRI, EudraCT, CTIS, DRKS, IRCT, PACTR,
TCTR, KCT, SLCTR, RBR) gives its papers in PubMed and the address of its record, which is not read. The digits
identify the trial and belong to the registry named just before them ("ISRCTN, number 01027104", "www.umin.ac.jp/ctr
ID: 000009992"); stderr names papers that have the digits without it. Three or four digits after the name of the
Dutch register are read as NTR up to 7600, those in trialregister.nl/trial/N as NL. In the registry column of articles such a
number is passed over beside an NCT number: it is mostly the same trial, registered twice.

--papers gives one row per trial and paper, from the registry's references and a PubMed search for the number.
year and epub_year are when the paper was published, not when PubMed entered it. link says where the tie comes from:
  registry:RESULT    entered by the sponsor; may be a reading list
  registry:BACKGROUND   the same; left out when it is the only link, unless --background: mostly the protocol's
                  reading list, but it may be the trial's own report
  registry:DERIVED, pubmed:databank      one source: the registry's machine reads PubMed's databank list
  pubmed:abstract the number is in title or abstract
  pubmed:other    it is elsewhere in PubMed's record, such as an author's competing interests or a second
                  abstract
  none_found      no paper was found; background_only: only references that were left out;
                  not_searched: PubMed could not be searched and the registry names none
role is what the paper states about itself, not which trial it reports; ? means read from title or abstract:
  protocol (also design papers), secondary_analysis (also of baseline data), review, comment, notice
  trial_report    typed as a trial and states none of these, which does not make it the primary report
  before_start    older than the trial, so it cannot report it
  mentioned       the only link is pubmed:other: usually another study, whatever its type
  empty           not stated
Other columns:
  registrations   how many registrations the paper names: with several, it may only mention this one
  primary_completion   as registered, maybe an estimate; a paper from before it cannot have the final results

--adverse and --event repeat what the sponsor posted; a group can be several arms together. An empty cell is not
stated, which is not 0; at_risk 0 means that nobody was assessed for it. stderr names the trials without a row.
  deaths_*        from any cause; all three count participants
  affected        participants with the term: one can have several, so terms cannot be added up; events counts events
  other_threshold   other events are listed only above this percentage in a group, serious ones always
  reporting_description   who was assessed and how; vocabulary, assessment: of a term
  notes           the sponsor's, of a term. A few put the event itself there, so one term can have several rows.
                  --event searches the term only, not organ_system; stderr names terms that only the notes match

--outcomes repeats what the sponsor posted and computes nothing. An empty cell is not stated. kind is one of:
  result          a value of an outcome, class and category in one group, with the participants analyzed there;
                  units_analyzed is set when eyes, lesions ... were analyzed too. For a count, unit says which it is;
                  otherwise see the title, and denominator_unit (--fields), the one the registry selects
  analysis        of the groups named (one, two or more); notes tell analyses of one outcome apart
  no_data         that group has no value; notes or participants may say why
  not_posted      the sponsor has not posted this outcome
  left_out        a table on the screen of more than 60 rows has only the primary outcomes that fit, and one row
                  for each other outcome, or for all others of a trial; --outcome, jsonl and -o FILE have every row
dispersion says what spread, lower and upper are; a one-sided interval has one limit. NA is posted for 'not
available', with the reason in notes. test is SUPERIORITY, NON_INFERIORITY (notes may have the margin) ...
Without --outcome, -o or --fields (+notes) a table cuts time frames and notes after 150 characters.

The registry takes about 50 requests a minute, so a large set is read at that pace (1,000 trials a request)."""


def add_trial_options(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    trials = _command(
        commands,
        "trials",
        "Trials registered at ClinicalTrials.gov, by registration number or by search field.\n\n"
        "  pubmed-search trials NCT01206062 --fields nct,primary_outcomes,start_date,submitted_date,org_study_id,secondary_ids\n"
        "  pubmed-search trials NCT01206062 --outcomes   # posted results by arm and their analyses; --outcome 'death|stroke'\n"
        "  pubmed-search trials NCT01206062 --adverse   # deaths and adverse events by arm; by term: --event 'renal|kidney'\n"
        "  pubmed-search trials nct.txt --papers   # the PubMed papers of each\n"
        "  pubmed-search trials --condition depression --intervention psilocybin --allocation randomized --all",
        _EPILOG,
    )
    trials.add_argument(
        "ids", nargs="*", metavar="NUMBER", help="registration numbers, a file, or - for stdin; instead of a search"
    )
    trials.add_argument(
        "--condition", action=_OnceAction, metavar="TEXT", help="condition or disease, with the registry's synonyms"
    )
    trials.add_argument(
        "--intervention",
        action=_OnceAction,
        metavar="TEXT",
        help="intervention or treatment, with the registry's synonyms",
    )
    trials.add_argument(
        "--term",
        action=_OnceAction,
        metavar="TEXT",
        help="any other words; the registry's AND, OR, NOT and AREA[] work",
    )
    trials.add_argument("--sponsor", action=_OnceAction, metavar="TEXT", help="lead sponsor or collaborator")
    trials.add_argument(
        "--status", action="append", metavar="LIST", help="recruiting, active, completed, terminated ..."
    )
    trials.add_argument("--allocation", action="append", metavar="LIST", help="randomized, non-randomized, na")
    trials.add_argument("--phase", action="append", metavar="LIST", help="early1, 1, 2, 3, 4, na; a,b for either")
    trials.add_argument("--results", choices=("yes", "no"), help="whether results are posted in the registry")
    for option, days, help_text in (
        ("--since", "DAY,MAX", "--date in or after this year"),
        ("--until", "MIN,DAY", "--date in or before this year"),
    ):
        year = _year_not_day(f"a day goes in --term, for the start: AREA[StartDate]RANGE[{days}]", "-")
        trials.add_argument(option, type=year, metavar="YEAR", help=help_text)
    trials.add_argument(
        "--date",
        choices=("start", "primary-completion", "completion", "registered", "results"),
        default="start",
        help="the date --since and --until are about; default start, which may be a planned one",
    )
    group = trials.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="every trial of the search")
    group.add_argument("-n", "--limit", type=_positive, metavar="N", help=f"trials read (default {DEFAULT_PAGE})")
    trials.add_argument("--papers", action="store_true", help="one row per trial and paper tied to it")
    trials.add_argument(
        "--background", action="store_true", help="with --papers: also references that are only background"
    )
    trials.add_argument(
        "--outcomes",
        action="store_true",
        help="posted outcome results of registration numbers: values by group with denominators, and analyses",
    )
    trials.add_argument(
        "--outcome",
        action=_OnceAction,
        metavar="REGEX",
        help="only the outcomes with these numbers (1,4) or whose title, class or category matches, in any case, in "
        "full; . for all",
    )
    trials.add_argument(
        "--adverse",
        action="store_true",
        help="posted deaths, serious and other adverse events of registration numbers: one row per trial and group",
    )
    trials.add_argument(
        "--event",
        action=_OnceAction,
        metavar="REGEX",
        help="the posted adverse event terms that match, in any case, instead of the totals: one row per term and "
        "group; . for all",
    )
    trials.add_argument(
        "--fields",
        metavar="LIST",
        help=f"columns: a,b,c; +a,b adds to the default ones ({' '.join(TRIAL_DEFAULT_FIELDS)}); all; the others are "
        f"below. With --papers: those of fetch, always after {' '.join(PAIR_FIELDS)}. With --adverse also "
        f"{' '.join(ADVERSE_FIELDS[len(ADVERSE_DEFAULT_FIELDS) :])}; with --event also "
        f"{' '.join(EVENT_FIELDS[len(EVENT_DEFAULT_FIELDS) :])}; with --outcomes also "
        f"{' '.join(OUTCOME_FIELDS[len(OUTCOME_DEFAULT_FIELDS) :])}",
    )
    _output_options(trials)


__all__ = [
    "ADVERSE_DEFAULT_FIELDS",
    "ADVERSE_FIELDS",
    "EVENT_DEFAULT_FIELDS",
    "EVENT_FIELDS",
    "OUTCOME_DEFAULT_FIELDS",
    "OUTCOME_FIELDS",
    "PAIR_FIELDS",
    "TRIAL_DEFAULT_FIELDS",
    "TRIAL_FIELDS",
    "add_trial_options",
]
