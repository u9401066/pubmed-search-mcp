# Chronicle 知識流試驗：完整母體的引用結構能否撐起主軸與支線

2026-12-03。這份報告回答一個問題：不靠 agent、不讀摘要，只用 PubMed 與 iCite 的公開紀錄，能否從一個主題的完整母體算出可信的主軸、根源、支線與爭議？設計提案見[第一性原理設計](../design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md)，現行行為見 [Chronicle 規格](../design/RESEARCH_CHRONICLE_REFACTOR_SPEC.md)。

## 結果摘要

- 兩個主題分別有 93.4% 與 91.9% 的論文落在母體內的引用網裡，最大連通元件涵蓋 93.3% 與 91.5%。結構夠密，可以直接計算。
- SPC 主路徑重建了 remimazolam 從 2007 年發現、羊實驗、Phase I 到 Phase III，再到全身麻醉、加護與敗血症的開發史，也抓到 2020–2021 年一串討論再度鎮靜的讀者來信。
- 現行 topic 模式的候選池（PubMed relevance 前 90 篇）只涵蓋主路徑 26 篇中的 3 篇（ketamine 為 33 篇中 5 篇）。
- 母體外最常被引用的兩篇，正是 query 漏掉的 ketamine 奠基試驗：Zarate 2006 被 35% 的母體引用，Berman 2000 被 33% 引用。
- 直接引用社群各得到 8 條可用 MeSH 命名的研究線。對照藥 propofol 的引用凝聚度只有隨機期望的 1.33 倍，Emergence Delirium 為 6.57 倍。
- 2026 年的論文只有 46%（remimazolam）與 63%（ketamine）帶 MeSH，卻有 85% 與 76% 已有參考文獻清單。
- 主路徑的節點有一半以上是回顧、信件或社論；ketamine 的兩條主路徑都穿過一篇 PubMed 目前標為撤稿的研究。

## 設定

| 項目 | remimazolam | ketamine 治療憂鬱 |
|---|---|---|
| PubMed query | `remimazolam` | `ketamine[ti] AND (depression[ti] OR depressive[ti])` |
| ESearch 母體 | 1,609 | 1,553 |
| iCite 有回傳的紀錄 | 1,599 | 1,546 |
| efetch 取得的紀錄 | 1,607 | 1,548 |
| 模擬現行候選池 | relevance 排序前 90 篇 | 同左 |

- 資料於 2026-12-03 抓取。PubMed 與 iCite 都會更新，重跑時數字會變動。
- ESearch 一次取回全部 PMID（retmax 10,000）。iCite `/api/pubs` 每次送 200 個 PMID（送 400 個時回 HTTP 413），欄位為 `references`、`cited_by`、`year`、`citation_count`、`human`、`animal`、`molecular_cellular`、`apt`。efetch 以 XML 每次取 200 篇，保留 MeSH descriptor、qualifier、MajorTopicYN、`IndexingMethod`、出版類型與作者關鍵詞；信件、評論與社論另外取得 CommentsCorrections。
- 依 [scripts/README](../../scripts/README.md) 的規定，一次性的檢查腳本放在 repo 外。以下寫明演算法，供重做時使用。
- 兩個主題的 query 型態不同：remimazolam 用藥名，PubMed 會對應到 supplementary concept；ketamine 用標題限定以縮小母體，這也讓根源檢查有東西可找。

## 方法

| 步驟 | 做法 |
|---|---|
| 引用網 | 邊的方向是「被引用的參考文獻 → 引用者」，即知識流方向，兩端都必須在母體內 |
| DAG | 刪除逆時邊（被引用者年份晚於引用者），剩下的環以排序後的 DFS 移除回邊（remimazolam 移除 1 條，ketamine 0 條） |
| SPC 主路徑 | N⁻(u) 為所有起點到 u 的路徑數，N⁺(v) 為 v 到所有終點的路徑數，邊 (u, v) 的權重為 N⁻(u)·N⁺(v)。全域主路徑是正規化權重和最大的起點到終點路徑。key-route：取權重最高的 10 條邊，向兩端貪婪延伸 |
| 原始研究主路徑 | 排除出版類型含 Review、Systematic Review、Meta-Analysis、Letter、Comment、Editorial，或標題含 review／meta-analysis 的紀錄後重算 |
| 根源 | 被母體引用、但本身不在母體內的 PMID，依引用它的母體論文數排序 |
| 社群 | 無向的直接引用圖，用 Louvain（networkx 3.7，seed 7，resolution 1.0）。命名用 MeSH 主要主題（descriptor 或 qualifier 標為 MajorTopicYN=Y，排除族群、研究設計等通用詞，以及含主題字的詞）的群內比例 ÷ 全體比例。接點是群成員最常引用、且位於群外的主路徑節點 |
| 凝聚度 lift | 某個 MeSH 主要主題群內的引用邊數，除以 configuration model 的期望值（Σdeg² / 4E） |
| Disruption | 只用母體內邊計算的 CD 指數（Funk & Owen-Smith 2017），只算母體內被引用 10 次以上的論文 |
| 書目耦合 | 兩篇論文共享 3 筆以上參考文獻（包含母體外的參考文獻） |
| 截止年 | 只保留截止年以前的論文與它們之間的邊，再重算主路徑 |

## 1. 母體內的引用網夠密

| 指標 | remimazolam | ketamine |
|---|---:|---:|
| 母體內引用邊 | 16,745 | 13,432 |
| 至少引用一篇母體論文的比例 | 90.4% | 85.0% |
| 至少被一篇母體論文引用的比例 | 66.9% | 72.4% |
| 落在引用網內的比例 | 93.4% | 91.9% |
| 最大連通元件 | 93.3% | 91.5% |
| 參考文獻中指向母體內的比例 | 40.5% | 21.5% |
| 有 iCite 參考文獻資料 | 92.3% | 90.0% |
| 至少與另一篇共享 3 筆參考文獻 | 81.1% | 83.9% |

## 2. 主路徑重建了開發史

remimazolam（26 個節點；key-route 共 29 個節點）：

| 年 | PMID | PubMed 出版類型 | 標題（截短） |
|---|---|---|---|
| 2007 | 17585216 | — | CNS 7056: a novel ultra-short-acting Benzodiazepine. |
| 2008 | 18552878 | — | A dose escalation study in sheep of the effects of the benzodiazepine CN… |
| 2009 | 19797247 | — | Comparison of the sedative properties of CNS 7056, midazolam, and propof… |
| 2010 | 20926479 | — | Pharmacokinetics and pharmacodynamics of the short-acting sedative CNS 7… |
| 2012 | 22190555 | Clinical Trial, Phase I, Randomized Controlled Trial | A placebo- and midazolam-controlled phase I single ascending-dose study… |
| 2012 | 22253270 | Clinical Trial, Phase I, Randomized Controlled Trial | A placebo- and midazolam-controlled phase I single ascending-dose study… |
| 2013 | 23653886 | — | Anesthetic drug development: Novel drugs and new approaches. |
| 2016 | 26363333 | Clinical Trial, Phase II, Randomized Controlled Trial | A phase IIb study comparing the safety and efficacy of remimazolam and m… |
| 2018 | 29723512 | Clinical Trial, Phase II, Randomized Controlled Trial | A phase III study evaluating the efficacy and safety of remimazolam (CNS… |
| 2020 | 32417976 | Clinical Trial, Phase II, Clinical Trial, Phase III, Randomized Controlled Trial | Efficacy and safety of remimazolam versus propofol for general anesthesi… |
| 2020 | 33048211 | Letter | How to administer remimazolam for anesthesia induction. |
| 2021 | 33687549 | Letter | Re-sleeping after reversal of remimazolam by flumazenil. |
| 2021 | 33751202 | Letter, Comment | What are mechanisms of re-sedation caused by remimazolam? |
| 2021 | 33822281 | Letter, Comment | A mechanism of re-sedation caused by remimazolam. |
| 2021 | 34354587 | Review | Remimazolam: Non-Clinical and Clinical Profile of a New Sedative/Anesthe… |
| 2022 | 35139608 | Review | Remimazolam: pharmacological characteristics and clinical applications i… |
| 2022 | 36128061 | Case Reports | Remimazolam in a Pediatric Patient With a Suspected Family History of Ma… |
| 2022 | 36411859 | Review | Remimazolam: An Updated Review of a New Sedative and Anaesthetic. |
| 2023 | 37727906 | — | Remimazolam and serious adverse events: A scoping review. |
| 2023 | 38068368 | Review | Comparison of Remimazolam-Flumazenil versus Propofol for Recovery from G… |
| 2024 | 39069837 | Meta-Analysis | Remimazolam vs. propofol for general anaesthesia in elderly patients: a… |
| 2025 | 39844353 | Randomized Controlled Trial | Effect of remimazolam on intraoperative hemodynamic stability in patient… |
| 2025 | 40114405 | Editorial | Remimazolam - expectations and concerns. |
| 2025 | 40874412 | Meta-Analysis, Systematic Review | Remimazolam vs propofol for postoperative delirium in adults undergoing… |
| 2026 | 41578403 | Review | Safety and efficacy of remimazolam in critical illness. |
| 2026 | 42460071 | — | Remimazolam-based anesthesia in sepsis patients: a retrospective cohort… |

表中省略了 Journal Article、Comparative Study、Multicenter Study 與經費類型。PMID 29723512 的標題寫的是 Phase III，PubMed 卻標成 Clinical Trial, Phase II。若要用出版類型當作評估的金標準，必須先經過人工核對。

ketamine（33 個節點；key-route 共 41 個節點）：

| 年 | PMID | PubMed 出版類型 | 標題（截短） |
|---|---|---|---|
| 2008 | 18197514 | Case Reports, Letter | Ketamine followed by memantine for the treatment of major depression. |
| 2010 | 19288975 | Randomized Controlled Trial | Riluzole for relapse prevention following intravenous ketamine in treatm… |
| 2010 | 19897179 | Clinical Trial, Phase I | Safety and efficacy of repeated-dose intravenous ketamine for treatment-… |
| 2011 | 21557878 | Clinical Trial, Retracted Publication | A preliminary naturalistic study of low-dose ketamine for depression and… |
| 2012 | 22297150 | Randomized Controlled Trial | Replication of ketamine's antidepressant efficacy in bipolar depression:… |
| 2012 | 22705040 | Systematic Review | Ketamine for depression: where do we go from here? |
| 2013 | 23982301 | Randomized Controlled Trial | Antidepressant efficacy of ketamine in treatment-resistant major depress… |
| 2013 | 23982324 | Editorial, Comment | Ketamine for treatment-resistant depression: ready or not for clinical u… |
| 2014 | 24821196 | Randomized Controlled Trial | A randomized controlled trial of intranasal ketamine in major depressive… |
| 2015 | 25010396 | Meta-Analysis, Systematic Review | A systematic review and meta-analysis of randomized, double-blind, place… |
| 2016 | 26478208 | Randomized Controlled Trial | Single i.v. ketamine augmentation of newly initiated escitalopram for ma… |
| 2016 | 26867988 | Meta-Analysis | Single-dose infusion ketamine and non-ketamine N-methyl-d-aspartate rece… |
| 2017 | 28448702 | Review | Ketamine for Depression, 1: Clinical Summary of Issues Related to Effica… |
| 2017 | 28570803 | Review | Ketamine for Depression, 2: Diagnostic and Contextual Indications. |
| 2017 | 28682536 | Review | Ketamine for Depression, 3: Does Chirality Matter? |
| 2017 | 28749092 | Review | Ketamine for Depression, 4: In What Dose, at What Rate, by What Route, f… |
| 2018 | 29660637 | Randomized Controlled Trial | Does oral administration of ketamine accelerate response to treatment in… |
| 2019 | 31695324 | Review | Ketamine and depression: a narrative review. |
| 2021 | 33022440 | Meta-Analysis, Systematic Review | Comparative efficacy of racemic ketamine and esketamine for depression:… |
| 2021 | 33726522 | Review | Synthesizing the Evidence for Ketamine and Esketamine in Treatment-Resis… |
| 2021 | 34855455 | Letter, Comment | Ketamine and Esketamine for Treatment-Resistant Depression: Response to… |
| 2021 | 33929660 | Systematic Review | Strategies to Prolong Ketamine's Efficacy in Adults with Treatment-Resis… |
| 2021 | 34715598 | — | The potential pro-cognitive effects with intravenous subanesthetic ketam… |
| 2023 | 36336068 | Review | The therapeutic role of ketamine and esketamine in treating psychopathol… |
| 2023 | 37111325 | Review | Effect of Ketamine on Sleep in Treatment-Resistant Depression: A Systema… |
| 2024 | 38199421 | Observational Study | Hypersomnia as a predictor of response to intravenous ketamine/intranasa… |
| 2024 | 38302067 | — | Treatment-resistant depression patients with baseline suicidal ideation… |
| 2024 | 38479192 | Clinical Trial | Change in neurocognitive functioning in patients with treatment-resistan… |
| 2024 | 39173027 | Editorial | Ketamine and Esketamine for Depression in Daily Practice: Opportunities… |
| 2025 | 40767785 | Observational Study | Long-Term Outcomes in Patients With Treatment-Refractory Depression Rece… |
| 2025 | 41244961 | — | Intravenous ketamine versus esketamine for depression: a systematic revi… |
| 2026 | 42186575 | — | Early suicidal ideation change and suicidality-associated emergency depa… |
| 2026 | 42517206 | — | Hepatic Safety of Ketamine and Esketamine for Treatment-Resistant Depres… |

ketamine 主路徑的起點是 2008 年，因為真正的奠基試驗不在這個 query 的母體裡（見第 4 節）。

## 3. 先抽樣會丟掉主幹

| 候選池 | remimazolam 主路徑（26） | ketamine 主路徑（33） | remimazolam key-route（29） | ketamine key-route（41） |
|---|---:|---:|---:|---:|
| 依 relevance 取前 90 篇（現行 topic 模式的候選池） | 3 | 5 | 6 | 5 |
| 依引用數取前 30 篇 | 9 | 9 | — | — |
| 依引用數取前 90 篇 | 13 | 14 | 17 | 18 |
| 依引用數取前 200 篇 | 18 | 16 | — | — |

relevance 前 90 篇內部仍有引用邊（remimazolam 316 條、ketamine 105 條），但主幹已經不在裡面。改用引用數排序也只救回一半左右，而且會系統性地偏向舊論文與回顧。

## 4. 根源檢查：從參考文獻找回 query 漏掉的起點

ketamine 母體外最常被引用的文獻：

| 引用它的母體論文 | 年 | PMID | 標題（截短） | 角色 |
|---:|---|---|---|---|
| 538（35%） | 2006 | 16894061 | A randomized trial of an N-methyl-D-aspartate antagonist in treatment-resistant major depr… | 奠基試驗 |
| 514（33%） | 2000 | 10686270 | Antidepressant effects of ketamine in depressed patients. | 奠基試驗 |
| 258（17%） | 1979 | 444788 | A new depression scale designed to be sensitive to change. | 量表（MADRS） |
| 256（17%） | 2010 | 20724638 | mTOR-dependent synapse formation underlies the rapid antidepressant effects of NMDA antago… | 機轉 |
| 211（14%） | 2010 | 20679587 | A randomized add-on trial of an N-methyl-D-aspartate antagonist in treatment-resistant bip… | 原始研究（雙極） |
| 175（11%） | 2011 | 21677641 | NMDA receptor blockade at rest triggers rapid behavioural antidepressant responses. | 機轉 |
| 173（11%） | 2016 | 27144355 | NMDAR inhibition-independent antidepressant actions of ketamine metabolites. | 機轉 |
| 162（10%） | 2018 | 28969441 | The Effect of a Single Dose of Intravenous Ketamine on Suicidal Ideation: A Systematic Rev… | 統合 |
| 152（10%） | 2006 | 17074942 | Acute and longer-term outcomes in depressed outpatients requiring one or several treatment… | 對照背景（STAR*D） |
| 148（10%） | 2017 | 28249076 | A Consensus Statement on the Use of Ketamine in the Treatment of Mood Disorders. | 共識 |
| 143（9%） | 1960 | 14399272 | A rating scale for depression. | 量表（HAM-D） |
| 140（9%） | 2018 | 29532791 | Mechanisms of ketamine action as an antidepressant. | 機轉 |

角色欄是本報告作者讀標題後標記的，不是程式輸出。前兩名的標題分別寫 "N-methyl-D-aspartate antagonist" 與 "depressed patients"，所以標題限定的 query 抓不到。

remimazolam 的同一份清單：propofol 藥動學回顧（2018，72 篇母體論文引用，5%）、OAA/S 量表（1990，71 篇）、RoB 2（51 篇）、PRISMA 2020（48 篇）、up-and-down 方法（2007，46 篇）、消化道內視鏡鎮靜指引（2018，42 篇）、PADIS 指引（2018，41 篇）、術中低血壓系統性回顧（2018，38 篇）。全是量表、方法、對照與指引，沒有缺漏的同藥原始研究。這表示藥名 query 已經涵蓋起點。

## 5. 知識流社群可以命名

remimazolam 共 10 個社群（modularity 0.30），前 8 個涵蓋 93% 的母體。ketamine 共 14 個社群（modularity 0.33），前 8 個涵蓋 79%。名稱取自 lift 最高的 MeSH 主要主題，經本報告作者歸納。

| 線 | remimazolam（篇數，lift 最高的 MeSH，接點） | ketamine（篇數，lift 最高的 MeSH） |
|---|---|---|
| 1 | 藥動藥效與開發主幹（397；Models, Biological；主路徑 16 個節點在此群） | 臨床 TRD、安寧與仿單外使用（261；Hospice Care、Off-Label Use） |
| 2 | 消化道內視鏡鎮靜（349；Colonoscopy、Gastroscopy；接 2007 發現論文，69 篇引用） | 發炎與免疫標記（255；Cytokines、Lipopolysaccharides） |
| 3 | 全身麻醉血流動力學與心臟手術（253；Hypertension、Cardiac Surgical Procedures） | 影像與認知（178；Magnetic Resonance Imaging、Connectome） |
| 4 | 譫妄、認知與神經保護（248；Cognitive Dysfunction、Pyroptosis；接 2020 全身麻醉試驗，38 篇） | 焦慮與其他適應症、反應預測（158；Borderline Personality Disorder、Anxiety Disorders） |
| 5 | 恢復品質與術後噁心嘔吐（139；Antiemetics、PONV；接 2020 試驗，47 篇） | ketamine 對 ECT（113；Electroconvulsive Therapy） |
| 6 | 急診與區域麻醉下的鎮靜（46；Emergency Service, Hospital、Anesthesia, Spinal） | 雙極性疾患與 TMS（103；Transcranial Magnetic Stimulation、Bipolar Disorder） |
| 7 | 過敏性休克（30；Anaphylaxis；接 2023 嚴重不良事件回顧，7 篇） | 自殺意念（90；Suicide Prevention、Suicidal Ideation） |
| 8 | 術中神經監測（20；Intraoperative Neurophysiological Monitoring；接 2020 試驗，7 篇） | GABA／麩胺酸／鴉片類機轉與實務（68；gamma-Aminobutyric Acid、Naltrexone） |

## 6. 詞彙群的引用凝聚度：對照與研究線分得開

| remimazolam 的 MeSH 主要主題 | 篇數 | lift | ketamine 的 MeSH 主要主題 | 篇數 | lift |
|---|---:|---:|---|---:|---:|
| Propofol | 295 | 1.33 | Antidepressive Agents | 412 | 1.02 |
| Anesthesia, General | 96 | 1.47 | Bipolar Disorder | 131 | 1.67 |
| Midazolam | 69 | 1.50 | Excitatory Amino Acid Antagonists | 121 | 1.08 |
| Procedural Sedation | 65 | 1.87 | Electroconvulsive Therapy | 85 | 6.48 |
| Anesthesia | 51 | 1.13 | Suicidal Ideation | 50 | 2.76 |
| Hypotension | 47 | 2.16 | Anesthetics, Dissociative | 46 | 3.78 |
| Emergence Delirium | 45 | 6.57 | Analgesics | 32 | 1.72 |
| Endoscopy, Gastrointestinal | 44 | 3.58 | Brain | 29 | 3.36 |

藥物類別與對照藥（Propofol、Midazolam、Antidepressive Agents、Excitatory Amino Acid Antagonists）的 lift 接近 1，表示這些詞散布在各條線裡。具體的臨床問題（Emergence Delirium、Electroconvulsive Therapy、Endoscopy, Gastrointestinal）lift 高，表示它們本身就是一群互相引用的研究。

## 7. 最新的論文缺 MeSH，不缺參考文獻

| 期間 | remimazolam 篇數 | 有 MeSH | 有參考文獻 | 有關鍵詞 | ketamine 篇數 | 有 MeSH | 有參考文獻 | 有關鍵詞 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ≤2021 | 133 | 77% | 95% | 52% | 760 | 83% | 91% | 50% |
| 2022–2023 | 320 | 65% | 94% | 69% | 284 | 72% | 94% | 68% |
| 2024–2025 | 709 | 64% | 95% | 78% | 329 | 70% | 92% | 73% |
| 2026 | 437 | 46% | 85% | 80% | 173 | 63% | 76% | 75% |

ketamine 紀錄上的 `IndexingMethod`：2021 年以前以 Manual 為主（414 篇，另有 Automated 121、Curated 97、無 MeSH 128）；2022 年起幾乎沒有 Manual，而是 Automated 與 Curated 各佔一部分。標引方式的改變會影響 qualifier 與主要主題的分布，跨年比較時必須分層。

## 8. 轉譯軸與面向軸

remimazolam 的 iCite 轉譯位置：2007–2009 年 animal 比例為 0.64–1.00；2012 年 human 比例為 0.87；2020 年以後每年 human 比例在 0.72–0.90 之間。2014 年（3 篇）與 2017 年（5 篇）分別為 0.50 與 0.67。APT 在最近幾年下降（2026 年為 0.15），這反映的是引用還沒累積，不是轉譯潛力降低，屬於後見訊號。

remimazolam 的 MeSH qualifier（機轉：pharmacokinetics、pharmacology、chemistry、metabolism、chemical synthesis、physiology、drug effects；用途：therapeutic use、administration & dosage、methods；傷害：adverse effects、toxicity、poisoning、complications）：

| 期間 | 機轉 | 用途 | 傷害 | 最大類別 |
|---|---:|---:|---:|---|
| ≤2019 | 156 | 88 | 34 | 機轉 56% |
| 2020–2021 | 77 | 108 | 72 | 用途 42% |
| 2022–2023 | 79 | 88 | 207 | 傷害 55% |
| 2024–2026 | 1,081 | 2,185 | 913 | 用途 52% |

2022–2023 年傷害類的高峰尚未依 `IndexingMethod` 分層，本報告不把它當成結論。

## 9. 評論連結就是爭議邊

| 項目 | remimazolam | ketamine |
|---|---:|---:|
| 信件、評論與社論 | 185 | 181 |
| 帶 PMID 的 CommentOn 連結 | 55 | 82 |
| 指向母體內論文的連結 | 53 | 57 |

被評論最多的母體論文：remimazolam 是 2012 年 Phase I 試驗（PMID 22253270，4 則）；ketamine 依序是 2023 年 ketamine 對 ECT 試驗（PMID 37224232，5 則）、2021 年 racemic 對 esketamine 統合分析（PMID 33022440，4 則）、2023 年重複輸注治療難治型雙極性憂鬱的真實世界療效研究（PMID 36516343，3 則）。這些都是當年就有、帶日期、可回到 PubMed 紀錄的爭議證據，不需要讀全文就能取得。

## 10. 截止年的主路徑：主軸本身也有歷史

| 截止 | 母體 | 主路徑節點 | 主路徑的終點 |
|---|---:|---:|---|
| remimazolam ≤2019 | 45 | 11 | 2018 年「Drug selection for ambulatory procedural sedation」、2019 年「Procedural sedation in ambulatory anaesthesia: what's new?」 |
| remimazolam 全部 | 1,599 | 26 | 2025–2026 年的加護與敗血症研究 |
| ketamine ≤2014 | 155 | 11 | 2014 年鼻內給藥 RCT、一則對 2014 年統合分析的評論、單極與雙極的療效比較 |
| ketamine 全部 | 1,546 | 33 | 2025–2026 年的自殺相關急診利用與肝臟安全性研究 |

2019 年時 remimazolam 還是一個程序鎮靜藥，全身麻醉線尚未出現。用全母體回看，主軸卻從開發一路走向全身麻醉與加護。只有在當年就保存的快照，或依截止年重算的結果，才看得到前者。

## 11. 主路徑的偏差

- **回顧樞紐。** 全文獻主路徑中，remimazolam 有 13/26、ketamine 有 18/33 個節點是回顧、統合分析、信件或社論。只用原始研究重算時，母體分別剩 1,139 與 1,012 篇，主路徑分別有 20 與 25 個節點。remimazolam 的原始研究主路徑為：2007 發現 → 2008–2010 羊實驗 → 2012 兩篇 Phase I → 2013 麻醉藥開發綜述（PMID 23653886，沒有標為回顧，所以沒被排除）→ 2016 大腸鏡 Phase IIb（26363333）→ 2019 支氣管鏡多中心 RCT（30292760）→ 2020 全身麻醉 Phase IIb/III（32417976）→ 2021–2026 各術式的 TIVA RCT、血流動力學與誘發電位研究。
- **撤稿與通知。** PMID 21557878（2011）在兩條 ketamine 主路徑上都出現。2026-12-03 抓取時，它的 PubMed 出版類型包含 Retracted Publication。原始研究主路徑還包含一則勘誤（PMID 38004498，Published Erratum）。
- **Disruption 只能當候選。** 母體內 CD 最高的是 remimazolam 2020 年針對 ASA III 高風險病人的多中心全身麻醉 RCT（PMID 32303884，+0.71），以及 ketamine 2013 年肌肉注射病例報告（PMID 23825857，+0.88）。病例報告排第一，說明只用母體內邊計算時雜訊很大。

## 效度威脅

- 只測了兩個主題，都是臨床用藥。方法學、公衛政策這類引用結構較鬆散的領域沒有測。
- query 決定母體，ketamine 刻意用標題限定。用寬鬆的 query 時，根源檢查的結果會不同。
- iCite 只涵蓋 PubMed，非 PubMed 的參考文獻（書籍、會議論文）看不到。最新的 PMID 還沒被收錄（remimazolam 1,609 篇中缺 10 篇）。
- 引用不等於認同。社群與主路徑都不判斷內容。
- 年份只精確到年，同年論文之間的先後沒有被驗證。
- Louvain 有隨機性，這裡固定了 seed；正式實作應改用 Leiden，並測試不同 seed 下的穩定度。
- 社群名稱與根源角色由本報告作者讀標題歸納，屬於人工判讀，不是程式輸出。
- 這份試驗是一個 Opus 等級的 agent 用十幾次工具呼叫做出來的。它證明的是可行性與資訊量，不是「agent 做不到」。agent 能否在一般任務中主動做出這些，要看 [設計文件](../design/RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md#用什麼證明r3-chronicle-任務)的 R3 任務。

## 下一步

依設計文件的分期，先做階段 A：在 application 層實作確定性的 DAG、SPC 主路徑、根源與耦合歸線，用本報告的兩個主題凍結 iCite fixture 作為回歸測試。
