# Bibliography review

Reviewed September 21, 2026 and, for entries added in the December revision,
December 22, 2026, against primary records. Keys match
[references.bib](references.bib); the build rejects undefined, duplicate or unused
keys. This mechanical check does not validate a reference's scientific support.

| Key | Primary record | Use in this manuscript |
| --- | --- | --- |
| `robertson2009bm25` | [Original author-hosted paper](https://www.ccs.neu.edu/home/vip/teach/IRcourse/IR_surveys/robertson_foundations.pdf), [DOI](https://doi.org/10.1561/1500000019) | Established probabilistic lexical ranking; journal article, 2009, 3(4):333–389 |
| `cormack2009rrf` | [Author-hosted SIGIR paper](https://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf), [DOI](https://doi.org/10.1145/1571941.1572114) | Rank fusion attribution; SIGIR 2009, 758–759 |
| `carbonell1998mmr` | [Author publications](https://www.cs.cmu.edu/~jgc/publications.html), [DOI](https://doi.org/10.1145/290941.291025) | Relevance/diversity tradeoff attribution; SIGIR 1998, 335–336 |
| `rethlefsen2021prismas` | [Publisher article](https://link.springer.com/article/10.1186/s13643-020-01542-z) | Search reporting context; Systematic Reviews 10:39; no claim of complete PRISMA-S compliance |
| `vandeschoot2021asreview` | [Publisher article](https://www.nature.com/articles/s42256-020-00287-7) | Screening versus discovery distinction; correct title and Nature Machine Intelligence 3:125–133 |
| `thakur2021beir` | [Official proceedings](https://datasets-benchmarks-proceedings.neurips.cc/paper/2021/hash/65b9eea6e1cc6bb9f0cd2a47751a186f-Abstract-round2.html), [dataset distribution](https://github.com/beir-cellar/beir) | Retrieval evaluation and distribution used by the historical experiment |
| `nfcorpus` | [Publisher chapter / DOI](https://doi.org/10.1007/978-3-319-30671-1_58), [dataset project](https://www.cl.uni-heidelberg.de/statnlpgroup/nfcorpus/) | Boteva, Gholipour, Sokolov and Riezler, 2016, 716–722; distinguish original dataset from BEIR distribution |
| `ajith2024litsearch` | [ACL Anthology](https://aclanthology.org/2024.emnlp-main.840/) | EMNLP 2024 scientific retrieval task, 597 queries; not a biomedical-only evaluation |
| `shen2026scholargym` | [arXiv v3](https://arxiv.org/abs/2601.21654v3) | Static information-gathering tasks; version and approximate corpus size stated, not a completed repo benchmark |
| `burgess2026papersearchqa` | [arXiv](https://arxiv.org/abs/2601.18207), [author project](https://jmhb0.github.io/PaperSearchQA/) | Search/QA task and pilot source; project reports EACL 2026, bibliography cites available preprint |
| `mcp2026` | [Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28) | Communication protocol context, not a claim about retrieval quality |
| `li2026skillsbench` | [arXiv v4](https://arxiv.org/abs/2602.12670v4) | Paired skill evaluation; 87 tasks, 33.9% to 50.5%, and the small-model statement are from the v4 abstract. Earlier versions report other counts |
| `han2026sweskills` | [arXiv v2](https://arxiv.org/abs/2603.15401v2) | 92 of 98 skills without a significant effect, from the v2 abstract |
| `song2025helphurdle` | [arXiv v1](https://arxiv.org/abs/2508.12566v1) | Four evaluation dimensions and the general finding, from the abstract; no number is cited |
| `cohen2006workload` | [DOI](https://doi.org/10.1197/jamia.M1929) | Origin of work saved over sampling; JAMIA 13(2):206–219 |
| `cormack2014cal` | [DOI](https://doi.org/10.1145/2600428.2609601) | Continuous active learning; SIGIR 2014, 153–162 |
| `cormack2016knee` | [DOI](https://doi.org/10.1145/2911451.2911510) | Knee and budget stopping methods; SIGIR 2016, 75–84 |
| `yang2021stopping` | [DOI](https://doi.org/10.1145/3469096.3469873) | Heuristic stopping rules; DocEng 2021 |
| `kanoulas2017cleftar` | [CEUR-WS 1866](https://ceur-ws.org/Vol-1866/) | Source of the CLEF TAR 2017 topics and judgments |
| `hummon1989mainpath` | [DOI](https://doi.org/10.1016/0378-8733(89)90017-8) | Main path analysis; Crossref misspells the second author, Doreian |
| `liu2012mainpath` | [DOI](https://doi.org/10.1002/asi.21692) | Main path variants; JASIST 63(3):528–542, online 2011 |
| `small1973cocitation` | [DOI](https://doi.org/10.1002/asi.4630240406) | Co-citation; JASIS 24(4):265–269 |
| `kessler1963coupling` | [DOI](https://doi.org/10.1002/asi.5090140103) | Bibliographic coupling; 14(1):10–25 |
| `blondel2008louvain` | [DOI](https://doi.org/10.1088/1742-5468/2008/10/P10008) | Modularity communities; P10008 |
| `swanson1986fishoil` | [DOI](https://doi.org/10.1353/pbm.1986.0087) | Unconnected literatures; 30(1):7–18 |
| `hutchins2019icite` | [DOI](https://doi.org/10.1371/journal.pbio.3000385) | Citation data behind the chronicle; 17(10):e3000385 |
| `pirolli1999foraging` | [DOI](https://doi.org/10.1037/0033-295X.106.4.643) | Information foraging; 106(4):643–675. The extension to agents is ours |
| `debruin2023synergy` | [DataCite record](https://api.datacite.org/dois/10.34894/HE6NAQ), checked December 24, 2026 | Source of the 15 held-out reviews in the recall replay and the six R6 topics |
| `greenhalgh2005effectiveness` | [PubMed 16230312](https://pubmed.ncbi.nlm.nih.gov/16230312/), metadata checked December 24, 2026 | Following references and citations is an established complement to database queries |

Crossref DOI metadata was used to cross-check the algorithm, PRISMA-S, ASReview
and NFCorpus publication fields, and every DOI added in December. The December
check covered metadata and, for the three arXiv entries, abstracts; it did not
include a full reading of each work. `openresearch2026` was removed with the
paragraph that cited it. One conflict remains explicitly documented:
the current Crossref response for the BM25 survey reports a different volume/page
range; the bibliography follows the original paper's printed 3(4):333–389 rather
than silently copying the conflicting API fields. The NFCorpus project host was
intermittently unreachable during review; author/title/pages were checked through
its DOI record and the actual experiment's distribution through BEIR.

The old ASReview entry had the wrong title/journal. Unused or insufficiently
verified entries, speculative competitor comparisons and novelty framing from
the [archived bibliography](../archive/publication/references.bib) are not carried
into the new manuscript. Bibliographic provenance is retained without pretending
all older references have been validated.

Reference validation here checks identity and whether a source is appropriate
for the limited claim made. It does not imply replication of external experiments,
endorsement by the cited authors, or review of every statement in those works.
