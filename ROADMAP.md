# Research roadmap / 研究路線

## Next: from tool to capability amplifier / 下一波：能力放大器

> **R6 之後的更正（2026-12-24）**：R1 到 R5 的對照組沒有 shell。換成能自己寫程式的 Opus 後，補漏閉環沒有量到增益（召回率差 −0.004 ± 0.21，成本 1.5 倍）。下表引用 S12 或 R1 的證據，只適用於沒有 shell 的 agent。[報告](docs/reports/recall_completion_2026-12-23.md)

判斷交給 agent，伺服器提供模型變強之後仍然拿不到的東西：即時、完整、可查核、可重現、可跨 agent 共用的證據。每個方向都要先有一個能推翻它的測試，沒通過就不出貨。依現有證據的強弱排序：

| 順序 | 方向 | 放大什麼 | 現有證據 | 什麼結果會推翻它 |
| --- | --- | --- | --- | --- |
| 0 | **不能執行程式的 agent 與較小的模型**：用 0.26.0 以後的 MCP 工具重測 | 沒有 shell 的 host（聊天介面、手機）能做到的事 | 量到的增益全部來自沒有 shell 的 agent：R1 的三格（兩格是 Haiku）、R5 的 Opus | 這些 agent 加外掛後分數沒有提高，或成本增加而分數不變 |
| 1 | **便宜的第一輪**：ledger 先只給標題，每批交給新 context 的 subagent | 同樣的 context 能讀更多紀錄 | S12 照指引時成本是單獨作業的 2.6 倍；沒有指引時 0/2 選用 ledger | S12 成本沒降，或召回率低於 0.91 |
| 2 | **小模型篩、大模型裁決**：Haiku 篩整批，Opus 只看意見不一與邊緣的紀錄 | 大模型的判斷只用在需要的地方 | R1：Haiku 加外掛後 S8、S9 達到 0.99 以上，5 題成本全降 | S12 的 F2 低於、或成本高於 Opus 單獨作業 |
| 3 | **預設工具變少**：量每輪工具說明的 token，新模型已能自己做好的功能退出預設 | 留給研究內容的 context | R1：Sonnet 與 Opus 的 10 格全部比單獨作業貴 | 精簡與完整工具集成本相同，或精簡後分數下降 |
| 4 | **二次檢視**：關閉 ledger 前，列出最多 20 筆最像納入研究的排除紀錄；摘要不足時先讀全文 | 抓出自己的誤判 | 12 次漏失中有 9 次排在前 20 名，但只涉及 3 篇論文。[報告](docs/reports/second_look_2026-12-22.md)；R6 照指引時，出現過卻沒採用的有 12 篇 | 重看後 F2 沒有提高 |
| 5 | **整批計算、不必讀**：對數千筆直接計數、分組、比較，回傳數字與 PMID | 能回答的問題規模 | 欄位投影讓 Sonnet 的 S7 成本降 82% | S7 擴大到 2,000 筆時，F1 相同但沒有省成本 |
| 6 | **結論失效提醒**：論文被撤稿時，指出哪些既有判定與主張受影響 | 結論的有效期限 | 尚無；事件紀錄與撤稿檢查已具備 | 植入撤稿後漏報或誤報 |
| 7 | **人能快速查核的證據包**：主張 → 紀錄 → 原文段落 | 使用者的查核時間 | 尚無 | 讀者沒有更快，或找到的植入錯誤更少 |

S12 已在有 shell 的對照組下重做（[R9](docs/reports/screening_shell_2026-12-28.md)）：照指引的 F2 只高 0.031（−0.026 到 +0.088），所以**大量篩選不再列為放大「有 shell 的 agent」的證據**。第 1 項的前半（先只給標題）已經出貨；第 1、2、4 項若要再測，對象改為沒有 shell 的 agent。R7（研究缺口的前瞻查核）的結果要靠時間累積，和上表並行。方法與論證見[論文工作稿](docs/publication/README.md)。

## Available in v0.27.0

NCBI-first full text (median of 66 articles 1.9 s instead of 7.6 s), PDFs in the default install, supplementary files, posted trial outcomes, the source of a quote without a PMID, one tested [list of every external service](docs/providers/EXTERNAL_SERVICES.md), and a Claude Code plugin that starts its MCP server. The default install is 56 MB instead of 119 MB, because `biopython` and `numpy` are replaced by our own code. Not yet tested with agents: whether they now choose the MCP tools unprompted, which the earlier plugin never offered them in Claude Code, and whether their rating of 85 rises.

## Available in v0.26.1

Fewer and safer dependencies: 14 direct runtime packages instead of 17, raised minimum versions for known vulnerabilities, no change in results.

## Available in v0.26.0

39 new tasks with and without the plugin (v0.25.0): not worse (difference +0.002, 95% interval -0.003 to +0.006, limit -0.05), not shown to be better. Cost 0.915 times (0.863 to 0.971), but 0.904 in the 10 tasks that did not use our tools, so it is no effect of theirs. Time 0.839 times (0.717 to 0.982), lower only where the tools were used. The command is rated 85, as in the two releases before. The deductions were reproduced and most handled in v0.26.0: adverse events, `--screened`, substances, mapped headings, temporary failures of PMC and ELink. See the [report](docs/reports/noninferiority_duel_2026-12-27.md). The screening of 2,074 records, repeated against an agent with a shell, showed no detectable gain either ([R9](docs/reports/screening_shell_2026-12-28.md)). The remaining 390 tasks are not worth their cost, because both arms are close to the maximum.

## Available in v0.25.0

The last 20 of 60 tasks of gate 2, run with v0.24.0, complete the gate: all 60 are right after blind rulings (53 with the first answer keys), data came from the command unasked in 47. The command is rated 84, as on v0.22.0; the goal of 99 is not reached. The deductions were reproduced and handled in v0.25.0: no text by another article's DOI, PMC pages without an address, `--skip`, journals and Cochrane versions in reference checks, grants and outcome descriptions. See the [report](docs/reports/noninferiority_gate2c_2026-12-26.md).

## Available in v0.24.0

The second 20 of 60 tasks of gate 2, run with v0.23.0: 19 perfect with the first answer keys, all after a blind ruling on one cell. The agent took data from the command unasked in 17, but also called the raw APIs itself in 11 of these, from habit, for fields we did not have, or to check our links (no difference found). 26 obstacles found in its transcripts were verified and handled in v0.24.0: records printed to be read, ORCID iDs and dates, references cited in a passage, MeSH years, right citations of preprints no longer called wrong. See the [report](docs/reports/noninferiority_gate2b_2026-12-26.md).

## Available in v0.23.0

The first 20 of 60 tasks of gate 2, harder than before and run with v0.22.0: all right after independent judges had settled five disputed cells (15 perfect with the first answer keys); the agent used these tools unasked in 16. It rated the command 85 of 100 and its own API calls 90; the goal is 99. The deductions became v0.23.0: table rows with their headings, notices that say what was corrected, long PMID lists, complete reference lists with doubtful links marked, and references that follow the online year or omit the subtitle. See the [report](docs/reports/noninferiority_gate2a_2026-12-25.md).

## Available in v0.22.0

Gate 1 of the [non-inferiority benchmark](docs/design/SHELL_NONINFERIORITY_BENCHMARK.md): 20 new tasks with v0.21.0, plugin not mentioned, all answered perfectly; the agent used these tools in 19. It rated the command 84 of 100, about the same as its own API calls (82), and the MCP tools 68; the goal is 99. The deductions became v0.22.0: complete tables, honest "no full text" replies, many queries or articles at once, two-way citation links, references in other languages, trial papers by registration number. See the [report](docs/reports/noninferiority_gate1_2026-12-25.md).

## Available in v0.21.0

The text an agent reads at the start of a session is under 1,900 characters and leads with the `pubmed-search` command. On ten pilot tasks an agent that was not told about the plugin went from using the command in none to using it in all of them; results were nearly all perfect with and without it, and it still costs about 13% more. The command searches ClinicalTrials.gov (`trials`) and MeSH (`mesh`), filters citation lists by a query, and reads several tables at once. 600 questions compared with independent programs led to the fixes in reference checking, retraction marks and quotes; ratings by the agents that did the tasks (76 to 94 of 100) led to another set. See the [pilot](docs/reports/noninferiority_pilot_2026-12-24.md) and the [comparison](docs/reports/tool_vs_script_2026-12-24.md).

## Available in v0.20.0

The `pubmed-search` shell command gives agents with a shell the same services as the MCP tools: one record per line, never truncated, with study type, retraction status and citations. The MCP replies were reworked after 56 problems reported by blind evaluators, and the stdio default is 14 core tools. `evidence_ledger` `expand` looks for studies the search missed; it helped in replays but gave Opus with a shell no measurable gain.

In a [blind re-test](docs/reports/tool_preference_2026-12-24.md) on ten new tasks every evaluator chose the command first (90 of 100, own scripts 63, MCP tools 75, native connector 33). Next is R8, a [non-inferiority benchmark](docs/design/SHELL_NONINFERIORITY_BENCHMARK.md) against an agent that already has a shell: first the command against raw API scripts, then unprompted agents with and without the plugin. Its [pilot](docs/reports/noninferiority_pilot_2026-12-24.md) (ten tasks) was perfect in both arms, cost more with the plugin and never used the command. After the session-start text was cut, a re-run used the command in all ten tasks and the cost ratio fell from 1.36 to 1.13 (0.94-1.34). Harder tasks come next.

## Available in v0.19.1

Every provider parser was compared with live responses: 114 confirmed defects are corrected, including duplicates across sources, failed official exports, dropped or shifted full-text tables, empty ClinVar fields and a preprint search that read one page of a date feed. A weekly workflow checks the live formats.

## Available in v0.19.0

Prioritized evidence-ledger screening reports two stopping rules (a gain-curve budget and 100 consecutive excludes): replayed on 12 CLEF TAR reviews they stopped after 38% of the records on average (18% on sets of 1,600 or more) and kept at least 98% of the final includes. `record` can return the next batch, and tool descriptions lead with the tasks they answer. R5 measured a 2,074-record screening that does not fit in one context: guided ledger screening reached F2 0.651 (recall 0.91) against 0.536 (0.82) for Opus alone, in a third of the time at 2.6 times the cost; unprompted, Opus screened titles with `fetch_article_details` instead. Unprompted chronicle use on the history task went from 0/5 to 5/5. A structure review fixed cross-process session races, hidden refusals, unbudgeted replies and silently dropped filters, and removed the legacy pipeline search path ([report, 繁中](docs/reports/beyond_context_r5_2026-12-18.md), [friction log](memory-bank/frictionLog.md)). Next: R6, cutting the ledger's context cost with a title-only first pass and screening each batch in a fresh subagent context, then measuring unprompted ledger adoption on the same task; the prospective research-gap study (announced as R5 in the R4 report, renamed R7 because this round took the name) and the remaining R4 follow-ups below.

## Available in v0.18.0

A chronicle can start from 1–20 known papers (`seed_pmids`): the population becomes the seeds and their most related papers by co-citation, shared references and direct citation, and the usual structure is computed on it. Every structure carries research-gap candidates with the counts behind them (unbridged research lines, stalled lines, gap sentences quoted from recent reviews), `check` tests two gap claims (`never_cocited`, `no_study_before`), and the evidence-ledger gap grid separates reviews from primary studies. The pre-registered R4 evaluation rebuilt seven topics at 2015 and 2018: 15 of 17 unbridged-line candidates were cited together within seven years against half of a comparison group, so they mark where a field converges; stalled lines never occurred in growing fields and stay unvalidated ([report, 繁中](docs/reports/research_gaps_r4_2026-12-09.md), [design, 繁中](docs/design/RESEARCH_GAPS.md)). Next: R5, a prospective study that records candidates and agent readings now and scores them later against Opus alone; more declining fields with a fixed comparison group before stalled lines are kept or removed; trial-registry gaps once registry records can be matched to papers by title; and an interactive map exported as an artifact.

## Available in v0.17.0

Several deciders answer one decision point together, as declared policies (`pubmed://decisions/policies`), and each combination was measured before it became a default. Evidence-ledger screening is ordered by local deciders: BM25 on the ledger question until the agents have recorded one include and one exclude, then a classifier retrained on their decisions (WSS@95 0.647 on seven CLEF TAR reviews, against −0.002 for insertion order). Chronicle study designs gain a local classifier trained on the population's own PubMed publication types, labelled `[learned]`. The R3 harness (30 Opus runs) found no accuracy gain on a research history and a 348-record screening that Opus alone already did well (0.75–0.97); with the chronicle and `check`, wrong "builds on" claims fell from 6.4 per history to none and the history took 46 s instead of 166 s, but Opus did not choose the chronicle or the ledger unprompted, and one agent screening every record through the ledger cost 5.6× native ([report, 繁中](docs/reports/local_deciders_and_r3_2026-12-09.md)). Next: route history and lineage questions to the chronicle and `check` and measure adoption in the plugin arm, fewer round trips for one agent screening a whole set (record and take the next batch in one call), and R3 tasks beyond one context (thousands of records, sessions resumed, several agents).

## Available in v0.16.0

`unified_search` records every choice it makes as a decision (value, who made it, basis, the argument that changes it), and `dry_run=true` proposes the plan without searching so an agent can amend one argument and run it. Pipeline search steps call the same source runners as a normal search, and the tenant's registered full text is the `library` source. An optional laya-serve decision model (off by default) can order evidence-ledger screening; measured on seven CLEF TAR reviews it matched a BM25 baseline (WSS@95 0.339 vs 0.332) while learning from the agents' own decisions reached 0.673, and zero-shot study-design labels were too inaccurate to enable by default ([report, 繁中](docs/reports/decision_model_difference_2026-12-09.md), [design, 繁中](docs/design/QUERY_BROKER_AND_DECISIONS.md)). Next: rank screening by learning from the ledger's own decisions, measure `dry_run` amendments against the default plan in the harness, train a local study-design classifier on PubMed publication types, and expose the research workspace, ledger and chronicle as internal sources.

## Available in v0.15.0

Research Chronicle finds a topic's research lines as citation communities (deterministic Louvain modularity split into connected components), each with its cohesion against a random graph, hub papers and the main-path paper it builds on; the agent names them, and vocabulary branches that spread over several lines are marked as such. `read_research_chronicle` `check` verifies an agent's historical claims (precedence, building on, main path, roots, earliest paper) against a stored revision. Chronicle and the evidence ledger exchange integrity facts through an append-only tenant event log rather than a message broker, because the server runs as several short-lived processes with no daemon ([internal event log, 繁中](docs/design/INTERNAL_EVENT_LOG.md)); an architecture test enforces the DDD layers and context boundaries. Next: qualifier and `CommentOn` debate edges (phase C) with a `check` claim for debates, the namer and adjudicator agent roles and R3 tasks that measure whether branches and `check` reduce unsupported history, a scheduled rebuild that consumes the event log, and ports for the two remaining type-only layer exceptions.

## Available in v0.14.0

Research Chronicle computes a knowledge-flow structure on the topic's whole PubMed set (up to 10,000 papers) instead of only the ranked candidates: the citation main path of all literature and of primary studies (PubMed publication types decide which papers are secondary), roots outside the query that much of the set cites, recent papers attached to the path, the translational trajectory, and retracted papers on a path with the share of citation paths through them. Time is modelled on two axes: `as_of_year` builds a separate historical chronicle that stops at that year without ranking entries by later citations, and `recorded_on` reads what had been recorded by a past moment; `diff` and `compare` show how main paths were rewritten. A spatial index was considered and deferred until a query needs one ([time and space design, 繁中](docs/design/RESEARCH_CHRONICLE_TIME_AND_SPACE.md)).

## Available in v0.13.0

MeSH lookups, MeSH correction and query-concept mapping run against a local, versioned copy of NLM's MeSH (descriptors and supplementary concepts) that installs and updates itself with conditional requests; `PUBMED_MESH_RESOLVER` selects `hybrid`, `local` or `network`, and every search reports agreement with PubMed's automatic term mapping. Live searches are about four times faster (exact tier no longer waits for entity resolution, PubTator3 resolution fixed, cooling-down sources fail fast), and session persistence no longer grows in cost with history. Records carry retraction, expression-of-concern and erratum notices, and `verify_reference_list` lists flagged citations first. The R1 Claude Code harness (560 runs, Haiku/Sonnet/Opus) found that the plugin lifts Haiku to large-model quality on grounded extraction and resumable screening while strong models paid more for the same scores; responses now stay within the host's inline budget, `unified_search(options="all")` returns PubMed's complete set in one call, scans of more than 20 records are one line per record, and `fetch_article_details(fields=...)` projects records, after which Sonnet with the plugin is cheaper than native on the evidence-table task. `evidence_check` verifies an answer's PMIDs, quotes and numbers before delivery; `evidence_ledger` lets several agents share a question's screening and extraction with leases, write-time quote checks, conflicts, closure and logged purpose searches (counter-evidence, conflict, consensus, evolution, related, gap); public PubMed records are cached for every tenant with request coalescing. An opt-in 11-tool `core` profile and an experimental `options="hybrid"` exist for evaluation. Next: make provenance and diagnostics opt-in for small responses (what Sonnet still pays for), a complete-set strategy for review skills (Sonnet does not adopt it unprompted), a larger multi-team R2, an httpx E-utilities transport with keep-alive, and an optional embedding entity linker.

## Available in v0.12.0

`get_fulltext` reaches past PMC XML for explicit single-article reads (the public PMC article page), returns a `fulltext_plan` of legal next steps when no body is available, and accepts host- or user-obtained text through `register_fulltext` with required provenance. Structured search output is agent-sized by default, transient upstream failures are retried and reported as retryable, and PubMed records carry their article type, PMCID and open-access status. Next: the R1 agent harness benchmark (Claude Code with Haiku and Sonnet, then Codex, Cline and OpenCode; [plan](docs/design/AGENT_HARNESS_EVAL.md)) and a withdraw path for registered fulltext.

## Available in v0.11.0

Saved pipelines now serve systematic reviews end to end on the PubMed side: complete retrieval of the result set, PRISMA-S run records with the executed query and translation, RIS/CSV/CSL-JSON export, concept-block contribution analysis and a screening log with PRISMA 2020 counts. `unified_search` is precision-first and corrects MeSH headings PubMed cannot resolve, with disclosure. Next: an "other methods" PRISMA branch, grouping reports into studies, and AND-preserving broadening for expert queries.

## Available in v0.10.0

The plugin can compare bounded PubMed concept combinations and open the evidence behind a difference. A tenant-owned research workspace links decisions, evidence and outstanding reading across sessions. The four-review MeSH pilot and its frozen decisions accompany v0.10.0. [Capability inventory](docs/README.md#capability-inventory) · [Release history](CHANGELOG.md)

## Agent plugin delivery plan

2026-11-20 五輪研究目標。第一組宿主選定 **VS Code Copilot 與 Codex**。前一位研究者為什麼選這條檢索式？下一位打開全新對話，多久能找到還沒讀完的那篇原文？

### 分支上已能重用的東西

| 入口 | 目前可驗證的行為 | 下一步從哪裡接 |
| --- | --- | --- |
| Plugin 打包 | 產生器選入 13 個研究技能與 MCP 啟動設定。發行設定啟動 v0.18.0，開發設定啟動 checkout。 | 先讀已連線 server 的工具與輸入 schema，分清正式版與分支能力。[產生器](scripts/build_agent_plugin.py) · [重啟與安裝測試](tests/test_agent_plugin_package.py) |
| 可執行的技能腳本 | 隨包的 `render_handoff.py` 可在離線環境把一頁 workspace JSON 轉成人可讀的交接，包含頁面缺口。 | 同一份受租戶保護的資料可供 agent、命令列與閱覽頁使用。[腳本正本](.claude/skills/pubmed-research-workspace/scripts/render_handoff.py) · [交接測試](tests/test_workspace_handoff_export.py) |
| Copilot 工作區 hooks | 此 repo 的 Bash／PowerShell wrapper 已處理 session 開始、提問、工具前後及 session 結束。部分路徑相對於 checkout，目前這些 hook 隨工作區載入。 | 先選一個事件移植到安裝包，測安裝目錄、一般專案工作目錄與兩套 hook 同時存在時的行為。[現有 hook 合約](docs/development/COPILOT_HOOKS_PIPELINE_ENFORCEMENT.md) |
| 研究服務 | MeSH 差集、workspace 分頁、未完成行動、Chronicle 修訂與來源定位都有既有入口。 | 排序、預算、授權、資料寫入與重試語意繼續由 application service 負責。宿主轉接程式只轉換事件和呈現回覆。[組合預查](src/pubmed_search/application/search/query_comparison.py) · [Workspace](src/pubmed_search/application/research_workspace.py) · [來源接手](src/pubmed_search/application/workspace_handoff.py) |

### 官方規格和實作案例帶來的設計決定

| 讀過的規格或案例 | 本專案採用的做法 |
| --- | --- |
| Agent Plugins 1.0 定義根目錄 manifest、skills、MCP 設定與客戶端擴充命名空間。技能可攜帶腳本，執行取決於宿主環境。[規格與套件結構](https://agent-plugins.org/) · [客戶端擴充](https://agent-plugins.org/plugin-authors/client-extensions) | 保留一份可攜核心。沒有執行本機腳本能力的客戶端，仍能以 MCP 讀同一頁交接資料。 |
| VS Code 將 plugin hooks 放在 `com.github.copilot/`，提供 plugin 相對路徑與可由使用者啟用的 automation template。工作區 hook 和 plugin hook 可能同時觸發。[VS Code 作者指南](https://code.visualstudio.com/docs/agents/reference/agent-plugin-reference) | Copilot 選為第一個封裝 hook 的宿主。測試同一事件重送與重複載入，並確認使用者安裝目錄可包含空白。 |
| Codex 可用根 manifest 的 `extensions.com.openai` 宣告 hooks；桌面本機腳本須存在於執行環境，且 hook 定義需受信任。[OpenAI 打包說明](https://developers.openai.com/plugins/build/plugins) | Codex 的第一條接手路徑由使用者明確啟動技能。同一案例再測手動安裝且已信任的桌面 hook，記錄兩種模式各省下的步驟。 |
| Anthropic 的 Explanatory Output Style 在 `SessionStart` 呼叫隨包腳本，將少量上下文交還宿主。[Hook manifest](https://github.com/anthropics/claude-plugins-official/blob/main/plugins/explanatory-output-style/hooks/hooks.json) · [腳本](https://github.com/anthropics/claude-plugins-official/blob/main/plugins/explanatory-output-style/hooks-handlers/session-start.sh) | 借用「事件 → 短提示」的結構。有綁定的研究才提示一個可接續動作，全文與歷次查詢留給點讀。Claude Code 原生轉接器排在首輪試用後。 |
| Anthropic 的 Bio Research 依「文獻檢索」與「期刊存取」等工作分配 connector；Data Analyst 同時提供連線資料源與讀取使用者匯出檔的操作方式。[Bio Research connector 對照](https://github.com/anthropics/knowledge-work-plugins/blob/main/bio-research/CONNECTORS.md) · [Data Analyst 使用案例](https://github.com/anthropics/knowledge-work-plugins/blob/main/data/README.md) | Zotero Keeper 是可選的館藏查詢端。按實際權限列可用來源；缺少連線時可讀獲授權的匯出清單，保留待查的 PMID／DOI 和證據層級。 |

### 分輪交付與驗收

以下是擬議增量與試驗目標。第一輪使用分支 launcher；受控測試與人工操作的宿主驗收分開記錄。第 1 輪確立來源與交接格式後，檢索預查和館藏比對可各自試驗。週報的自動投遞另依賴第 5 輪的執行與重試紀錄。

| 輪次 | 交付 | 可決定是否進入下一階段的驗收 |
| --- | --- | --- |
| 1．雙宿主接手 | 兩端明確選取同一 workspace。Copilot 將讀過的 PMID、證據層級及未完成行動存入服務。先走顯式技能，再加一個 Copilot 啟動提示。Codex 用同一服務身分在新對話讀回。 | 在兩個實際宿主互換角色。分別測啟用／停用 hook、未綁定 workspace、不同租戶、v0.9.0。相同身分取回同一 record ID；只讀摘要的紀錄在兩端仍是摘要。恢復交接本身對文獻供應端發出 0 個請求。 |
| 2．檢索策略審閱 | 將既有 MeSH 比較、選定策略與決策理由連起來。提供隨包的離線報表腳本，從匯出的 `plan.json` 與所選差集產生可引用的比較表；保留原式、時間及供應端警告。 | 人工耳蝸固定樣本應重現 12／+10／+190，重排區塊不改結果。超時顯示未知。另以至少三個回顧主題盲留合格 PMID，比較有無預查的找回率、每多找回一篇所需篩選量、API 呼叫及 agent 輸入量。已揭露給 agent 的種子另計。[既有範例](docs/guides/TOOLS_USAGE_GUIDE.zh-TW.md#比較-pubmed-概念組合) |
| 3．Chronicle 審閱與週報 | 將相鄰修訂投影成可離線閱讀的時間表。每一筆保留原文年份、首次觀察修訂、候選分歧理由、相反解讀及待查原文。可選週報從同一份修訂差異挑最多三筆。 | 兩篇舊文因補標首次相連，完整年表保留兩篇與新關係，週報可列為「新辨認的關聯」。相同修訂重跑不重送。領域讀者分別評估辨認歷史分歧與辨認新進展的結果。[歷史案例](docs/reports/chronicle_historical_method_2026-11-20.md) |
| 4．全文與 EBM 證據表 | 為已選篇目產生待查清單。宿主可使用已授權的 Zotero Keeper，以 PMID／DOI 比對館藏並帶回本地定位；離線審閱表可輸出 CSV，記錄實際讀到的摘要、段落、頁碼或表格。 | 用只有摘要、有合法本地全文、相同標題不同 DOI、館藏未連線四種案例驗收。只有實際讀到的段落可登記全文級證據；從表格能回到原始紀錄。偏差風險、GRADE 與適格性由評讀者填寫。 |
| 5．多人服務與排程 | 以服務端已保存的 pipeline 與 scheduler 為基礎；桌面 automation 供人選取追蹤主題。一次排程交由一個執行者，服務端保留工作狀態與可恢復的結果。 | 用 3–5 處部署、每處 100–300 名註冊者作規劃基準，先量實際尖峰併發。測兩個桌面同時要求同一工作、斷線、429、跨租戶與備份還原，報告重複執行、尾端延遲、供應端花費及還原時間。[服務合約](DEPLOYMENT.md) |

第 2 至 4 輪也適合提供一個可選的「第二位評讀者」角色。由宿主提供受限的讀取工具，先只交給它凍結的檢索計畫、年代與來源定位，請它獨立記下可能漏檢的對象或另一種歷史解讀，再與第一位的筆記對照。比較兩份判讀時保留歧見與原文定位。沒有自訂 agent 功能的客戶端可用同一份評讀說明開新對話。能否提升判讀品質須以盲評案例驗證。[VS Code 自訂 agent 與 plugin 結構](https://code.visualstudio.com/docs/agents/reference/agent-plugin-reference)

Chronicle 也可以讓研究者直接對著史料修訂判讀。先從同一份 revision 匯出可搜尋的靜態 HTML，比對兩篇原文年份、段落與不同解讀；之後可在支援的 VS Code Copilot session 試用互動式 Canvas。研究者選取某一筆並提交註解時，透過既有 workspace 服務附上 record ID、來源與人工署名。驗收看另一端的 Codex 能否讀回同一則註解，以及離線閱覽頁是否清楚標示快照版本。[VS Code plugin 視覺介面與限制](https://code.visualstudio.com/docs/agent-customization/agent-plugins)

### 第一個可合併的切片

1. **打包與綁定。** 在既有產生器明列 Copilot 擴充檔，先打進 development plugin。從安裝包外的空目錄啟動。操作者選定服務連線與 workspace ID 後，宿主只保存該連線的選擇；共用研究紀錄保存在已驗證租戶的服務。另保留清除選擇的操作。[打包與安裝位置](scripts/build_agent_plugin.py)
2. **事件與回覆。** 第一個事件只處理 session 開始。已選案時提示 agent 用既有的 `research_workspace(request={"action":"read","workspace_id":"implant-history","limit":1})` 檢查選定工作區（此處以人工耳蝸案例為例）；未選案時安靜返回。資料頁以一筆未完成行動、來源 ID、證據層級及分頁指標供點讀。研究者或 agent 明確選擇才執行預查、開啟來源或寫入決策。
3. **兩端實測。** Copilot 留下 PMID 3878092 的摘要紀錄及「查原文裝置選擇條件」。關閉對話，在 Codex 以相同服務身分接手，再交換兩端重測。比較手動貼交接、顯式技能、顯式技能加 hook 三種條件；記錄宿主版本、模式、首個正確下一步所需時間、工具呼叫、重複提示與輸入量。
4. **採用門檻。** 提議先測五組配對交接。五組均須還原正確紀錄、保留原證據層級且無跨租戶資料。每次開案最多一則提示，提示以 1 KiB UTF-8 為試驗上限，另記宿主可提供的實際 token 數。若加 hook 對接手時間沒有可觀察的改善，先交付顯式技能與腳本，留下實測數據再決定是否預設提示。

### 五輪交付追蹤

本次正式版優先交付第 2 輪。手動與技能交接仍需在兩個真實宿主計時。第 3 與第 4 輪共用研究工作區的證據定位，第 5 輪另驗證多租戶負載。每輪保留宿主版本、輸入、決策紀錄和失敗案例，供團隊決定是否採用。

| 輪次 | 驗收狀態與下一份證據 |
| --- | --- |
| 1．Copilot ↔ Codex | 待真機雙向交接。比較手動、skill、skill 加啟動 hook 三組的時間、提示大小及恢復時的供應端請求數。 |
| 2．MeSH | [四題盲測與離線審閱表](docs/reports/mesh-preflight-2017/README.md) 已交付。下一次用新回顧獨立驗證詞彙修正提示。 |
| 3．Chronicle | 待領域讀者從完整年表與三則週報追查同一組分歧、原始年份、後補關聯及相反解讀。 |
| 4．全文與 EBM | 待驗證只有摘要、本地全文、同名異 DOI 與館藏離線時，兩個宿主都能辨識證據層級及缺件。 |
| 5．多人服務 | 待量測 3–5 處部署、每處 100–300 位註冊者下的實際尖峰併發、工作去重、限流與還原。 |

## Questions for the next evaluation

| Question | Evidence needed |
| --- | --- |
| Do search previews recover eligible studies at an acceptable screening cost? | Freeze eligible reference studies before tuning terms. Compare recovered studies, screening burden and provider calls on multiple review topics. |
| Can Chronicle identify an important historical fork? | Have independent readers mark forks, earlier alternatives and milestones. Evaluate recovered historical links separately from newly published studies. v0.14.0 derives the spine from the full population's citation graph, with roots and as-of views ([first-principles design](docs/design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md), [spike](docs/reports/chronicle_knowledge_flow_spike_2026-12-03.md)); v0.15.0 adds lines from citation communities and a `check` for historical claims. R3 tasks that grade roots, as-of views, lines and debates remain to be evaluated. |
| Can another agent resume a review? | Measure time to recover the chosen search, excluded alternatives, source access and next unfinished reading across two plugin hosts. |
| Can one organizational deployment serve its intended users? | Exercise concurrent tenants, provider outages, restart and backup restoration under a measured workload. Record latency and isolation failures. |

These are evaluation questions. The [methods protocol](docs/publication/evaluation-protocol.md) and [renovation review](docs/reports/renovation_review_2026-11-20.md) record the starting evidence. Earlier phases, proposed extensions, candidate retirements and tool names are preserved in the [roadmap through v0.9.0](docs/archive/research/roadmap-through-v090.md).
