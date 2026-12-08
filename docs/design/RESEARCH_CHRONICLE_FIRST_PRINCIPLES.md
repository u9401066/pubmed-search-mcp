# Research Chronicle 第一性原理：從檢索分組到知識流編年史

> 狀態：2026-12-03 設計提案，2026-12-08 更新。A 階段（知識流核心）與 D 階段（時間誠實）已在 0.14.0 實作，實作取捨、雙時間模型與空間索引的決定見 [時間與空間](RESEARCH_CHRONICLE_TIME_AND_SPACE.md)。B 階段（支線）與 E 階段的 `check` 動作在 0.15.0 實作，取捨與實測見第 12 節；C 階段，以及 E 階段的命名者與判讀者角色、R3 任務仍是提案。現行行為以 [Chronicle 規格](RESEARCH_CHRONICLE_REFACTOR_SPEC.md) 為準。
> 量測依據：[知識流試驗報告](../reports/chronicle_knowledge_flow_spike_2026-12-03.md)。兩個主題各取完整 PubMed 母體並套用 iCite 引用資料，全程沒有 agent 判讀。

## 結論先講

1. **研究編年史可以成為本 repo 的獨特賣點，但賣點不在時間軸圖本身。** 時間軸、分群圖和 Mermaid 圖，任何工具或 agent 都畫得出來。難以複製的是三件事同時成立：在**完整母體**上算出的知識流結構、每條研究線的**證據成熟度**，以及**時間誠實**且能逐版比對的修訂紀錄。另外，每一句歷史主張都要能被機械查核。
2. **對 Opus 等級模型，價值只會出現在它結構上做不到的地方。** [R1](../reports/claude_code_harness_r1_2026-12-01.md) 已經顯示：查找型任務裡強模型沒有變好，成本反而更高。編年史應集中在四件事：母體級計算（約 1,600 篇 × 每篇約 30 筆參考文獻）、事後無法回溯的過去狀態、跨 session 的修訂，以及對「誰先發表、誰承襲誰、哪裡有爭議」的查核。
3. **主軸不要從 PubMed 分類抽，要從引用 DAG 抽。** MeSH 和出版類型回答「這篇在談什麼、用什麼設計」，回答不了「這篇建立在誰之上」。本文把主軸定義為知識流量最大的時間有序路徑（SPC main path）。MeSH 的角色改成**命名**與**分面**，不再負責切分研究線。
4. **試驗數據支持這個方向。** 試驗用了兩個主題：remimazolam（1,599 篇）與 ketamine 治療憂鬱（1,546 篇）。兩者都有 92–93% 的論文落在同一張引用網內，主路徑也重建出真實的發展史。現行 topic 模式實際讀進的 90 篇候選，只涵蓋 remimazolam 主路徑 26 篇中的 3 篇（ketamine 為 33 篇中 5 篇）。從參考文獻反查，則找回了 query 漏掉的兩篇奠基試驗。

## 1. 從零開始：編年史要回答什麼

| 層次 | 問題 | 答案 | 對設計的後果 |
|---|---|---|---|
| 0 | 為什麼要看一個領域的歷史？ | 知道一個問題現在走到哪、怎麼走到這裡，下一個決定或研究才不會重複，也不會天真 | 產品是「一個問題的證據狀態史」，不是依日期排序的論文清單 |
| 1 | 讀者需要什麼？ | 起點、主幹、支線、轉折、爭議、前沿，以及每條線的證據走到哪一步 | 七種視角共用一份快照；缺了哪一種就要揭露 |
| 2 | 最小單位是什麼？ | **事件**：一篇有日期的出版物，連同它當時引用的文獻。**關係**：引用、評論、同一試驗、重現。**主張狀態**：某個問題的證據走到哪一步 | 圖裡要有論文之間的邊，不能只有論文歸屬分支的邊 |
| 3 | 什麼讓它可信？ | 用母體而非樣本；當時的訊號與後見的訊號分開；每條邊都能回到原始紀錄；標出同一團隊的自我延續；揭露缺口 | 每個訊號都要帶時間立場與來源 |
| 4 | 誰做什麼？ | 伺服器：列舉母體、計算結構、保存修訂、查核主張。agent：命名支線、判斷一個關係是真的支持還是反對、撰寫敘述、選定範圍 | 伺服器訊號 → agent 判斷 → 伺服器查核，與 [evidence ledger](EVIDENCE_LEDGER_AND_HUB.md) 同一個模式 |
| 5 | 什麼會累積？ | 真實時間。2026 年 12 月存下的修訂，到 2028 年就是當時狀態的一手史料，事後無法補抓 | 排程重建與修訂比對是護城河，不是附加功能 |

最後一列是整份文件的支點。PubMed 的標引、iCite 的引用數，甚至撤稿狀態都會變。agent 今天查到的，永遠是「從今天回看過去」，拿不到「2024 年當時看到的樣子」。只有持續記錄的系統拿得到。

## 2. 現況診斷

現行 Chronicle 的骨架很穩：修訂、審計、穩定 ID、萃取式引文、研究設計標籤，以及 Mermaid 修復管線。問題出在**結構從哪裡來**。

| 現況 | 第一性原理的問題 | 試驗中看到的後果 |
|---|---|---|
| topic 模式只取 PubMed relevance 前 `max_events × 3` 篇（預設 90 篇），再依引用數截成候選 | 結構是母體的性質。先抽樣再算結構，等於先把拼圖拿掉大半再拼 | remimazolam 主路徑 26 篇，只有 3 篇在這 90 篇裡；改依引用數取前 90 篇，也只有 13 篇 |
| 支線由 MeSH 與作者關鍵詞的共現切出 | 詞彙只說「在談什麼」，不說「承襲誰」；對照藥會被當成一條支線 | 舊版評估報告最大的支線是「Propofol 對比」。試驗中 Propofol 群的引用凝聚度只有隨機期望的 1.33 倍，Emergence Delirium 則有 6.57 倍 |
| 新論文靠 MeSH 歸入支線 | MeSH 有標引延遲，最新的論文最缺 | 2026 年的 remimazolam 論文只有 46% 帶 MeSH，卻有 85% 已有參考文獻清單 |
| 圖中沒有論文之間的邊 | 規格明載「沒有建立文獻間的因果或引文邊」，因此支線只能依年份接上主軸 | 支線接在「最早的年份」，而不是接在它實際承襲的那一篇 |
| 解析 MeSH 時只保留 descriptor 名稱 | 丟掉了 qualifier（如 /pharmacokinetics、/adverse effects）、MajorTopicYN 與 IndexingMethod | 研究階段只能退回文字樣式推斷 |
| CommentsCorrections 只保留撤稿、勘誤與關切聲明 | 丟掉了 CommentOn，而它正是同時代爭議最直接的紀錄 | ketamine 母體中被評論最多的是 2023 年 ketamine 對 ECT 的試驗（5 則） |

## 3. 「主題」是什麼：三個面向

一個主題不是一個關鍵詞，而是**一群研究者正在回答的一組問題，而且這些答案彼此承襲**。所以主題有三個面向，各有來源，也各有失效方式。

| 面向 | 回答什麼 | 來源 | 失效方式 |
|---|---|---|---|
| 詞彙 | 它叫什麼、在談什麼 | MeSH、作者關鍵詞、PubTator 實體 | 名稱會變（CNS 7056 後來叫 remimazolam；Zarate 2006 的標題裡沒有 ketamine）；有標引延遲；對照藥、族群詞與量表詞會冒充支線 |
| 知識流 | 它建立在誰之上、誰接著做 | 參考文獻（出版當下就固定）、被引用（事後累積）、評論連結 | 引用不等於認同（Greenberg 2009）；最新論文還沒被引用；PubMed 以外的參考文獻看不到 |
| 邏輯 | 它在問什麼（族群、介入、對照、結果） | evidence ledger 的 claim、PICO | 需要讀過摘要才能判斷，伺服器只能提出候選 |

**判準：** 一條「研究線」要成立，需要三個條件：知識流凝聚（彼此引用多於隨機）、詞彙可以命名、問題可以說清楚。三者都有，才算語意分支。只有詞彙，標成 `lexical_only`。只有知識流，就請 agent 命名。這比現行「MeSH 覆蓋率夠高就算語意分支」嚴格，但每一步都能計算或查核。

## 4. 「證據」是什麼：兩種，不能混

| 種類 | 回答什麼 | 例子 | 由誰提供 |
|---|---|---|---|
| 史實證據 | 某件事何時發生、當時建立在什麼之上 | 出版日期、參考文獻清單、試驗登錄日期、評論連結、撤稿通知 | 伺服器，直接取自原始紀錄 |
| 主張證據 | 某個說法有多可信 | 研究設計、樣本數、效果方向、獨立重現、逐字原文 | 伺服器列舉並查核，agent 判斷方向（evidence ledger） |

每個訊號還要標出**時間立場**。這正是[第三輪史學審查](../reports/chronicle_historical_method_2026-11-20.md)引用 Butterfield 提出的後見之明問題：

| 當時就存在 | 事後才累積 |
|---|---|
| 參考文獻、出版類型、試驗登錄、當年的評論與回覆 | 被引用數、RCR、APT、被臨床文獻引用次數、今天才替舊文補上的 MeSH、disruption 指數 |

要回答「當時看得到什麼」，只能用左欄，並把引用網截在那一年。要回答「後來什麼變重要」，才用右欄，並標明這是後見。現行 landmark 依引用數排序本身沒錯，但必須標成後見。

**證據成熟度：每條線一台狀態機。** 一條研究線的史實事件可以排成：機轉或動物研究 → 首次人體研究 → 首個 RCT → 獨立團隊重現 → 出現爭議 → 統合分析 → 指引或核准 → 修訂、撤稿或被推翻。這些轉換大多可以從出版類型、iCite 的 human／animal／molecular_cellular、評論連結與作者重疊算出來；「這個 RCT 是支持還是反對」則由 agent 在 ledger 裡判斷。這樣，「里程碑」就從文字樣式推斷，換成了證據狀態的轉換。

## 5. 主軸怎麼抽：PubMed 分類以外的訊號

| # | 訊號 | 揭露什麼 | 現有資產 | 額外成本 | 時間立場 | 試驗結果 |
|---|---|---|---|---|---|---|
| 1 | 引用 DAG 主路徑（SPC） | 主幹 | iCite client 已存在，但沒有要求 `references`／`cited_by` | 每 200 篇 1 次 iCite 請求 | 邊在出版時就固定 | 兩個主題都重建出開發史 |
| 2 | 母體外、被母體大量引用的參考文獻 | 根源、量表、方法、對照 | 同上 | 再 1 次請求取標題 | 當時 | 找回 Zarate 2006 與 Berman 2000 |
| 3 | 直接引用社群 | 支線 | 無，需新增純 Python 演算法 | 計算 | 混合 | 各得 8 條可命名的線，modularity 0.30 與 0.33 |
| 4 | 書目耦合（共享參考文獻） | 新論文歸線、研究前沿 | 同 1 | 計算 | 當時 | 81% 與 84% 的論文至少和另一篇共享 3 筆參考文獻 |
| 5 | Disruption（CD 指數） | 轉折還是鞏固 | 同 1 | 計算 | 後見 | 只在母體內計算時雜訊大，只能當候選 |
| 6 | 轉譯位置（human／animal／molecular_cellular、APT、cited_by_clin） | 從基礎走向臨床 | iCite client 已要求這些欄位 | 0 | human／animal 屬當時，APT 屬後見 | remimazolam 2007–2009 以動物研究為主，2012 起以人類研究為主 |
| 7 | MeSH qualifier、MajorTopicYN、IndexingMethod | 研究面向、主要或次要主題 | 解析器目前丟棄 | 0（同一次 efetch） | 標引時（可能晚於出版） | 看得到機轉 → 傷害 → 用途的轉移，但必須分層 |
| 8 | MeSH 樹號 | 分面與標籤階層 | 本地 MeSH 詞庫已存 `tree_numbers` | 0（本地） | — | 本次未量測 |
| 9 | CommentsCorrections 的 CommentOn | 爭議邊 | 解析器只保留完整性相關類型 | 0（同一次 efetch） | 當時 | ketamine 對 ECT 試驗有 5 則評論；racemic 對 esketamine 統合分析有 4 則 |
| 10 | 試驗登錄日期與期別 | 當時正在測試什麼（前瞻） | 已有 ClinicalTrials.gov 來源 | 每個主題數次請求 | 當時 | 本次未量測 |
| 11 | 作者與團隊延續 | 獨立重現，或同一團隊延伸 | OpenAlex 作者 ID | 每篇 | 當時 | 本次未量測 |
| 12 | 全文中的引用語境 | 邊的意義（沿用、比較、反駁） | 已有全文服務 | 高 | 當時 | 本次未量測；由伺服器擷取句子，交給 agent 判讀 |

### 主軸的定義

**主軸是知識流量最大的時間有序路徑。** 做法是用 search path count（SPC）替每條引用邊加權：在所有起點到所有終點的路徑中，計算有幾條經過這條邊。權重和最大的那一條就是主路徑。引用只能指向過去，所以主路徑天生沿著時間前進，本身就是一條有證據支撐的時間脊椎，不再只是一排年份錨點。

試驗中 remimazolam 的主路徑如下：2007 年發現 CNS 7056 → 2008–2010 年的羊實驗 → 2012 年兩篇 Phase I → 2016 年大腸鏡 Phase IIb → 2018 年大腸鏡 Phase III → 2020 年對 propofol 的全身麻醉 Phase IIb/III → 2020–2021 年一串討論 flumazenil 反轉後再度鎮靜的讀者來信 → 數篇回顧 → 2023 年嚴重不良事件 scoping review → 數篇統合分析 → 2025–2026 年的加護與敗血症研究。整個過程沒有 agent 參與，也沒有讀任何一篇摘要。

主路徑有三個已知偏差，必須一起處理。

1. **回顧會變成樞紐。** 回顧引用得多、被引用得也多，路徑很容易穿過它們。兩條主路徑中分別有 13/26 與 18/33 個節點是回顧、統合分析、信件或社論。因此要同時提供兩條路徑：「全部文獻」呈現領域怎麼談論自己，「只含原始研究」呈現證據怎麼被生產。remimazolam 的原始研究主路徑是一條乾淨的開發線：發現 → 羊實驗 → Phase I → 大腸鏡 Phase IIb → 支氣管鏡多中心 RCT → 全身麻醉 Phase IIb/III → 各術式的 TIVA RCT → 血流動力學 → 誘發電位監測。
2. **完整性污染會沿路傳下去。** ketamine 的兩條主路徑都穿過一篇 2011 年的研究，PubMed 目前把它標為 Retracted Publication；原始研究主路徑還穿過一則勘誤。撤稿節點必須標出，依賴它的下游段落也要提示。勘誤、關切聲明等通知類紀錄不進入引用圖。
3. **路徑只能在母體內走。** query 漏掉的起點，路徑永遠找不到。這要靠下一節的根源檢查補上。

### 根源檢查：從參考文獻找回 query 漏掉的起點

做法是把「被母體引用、但本身不在母體內」的文獻，依引用它的母體論文比例排序。ketamine 的 query 要求標題同時含 ketamine 與 depression。排在最前面的兩篇是 Zarate 2006（被 35% 的母體引用）與 Berman 2000（33%），正是公認的兩篇奠基試驗。兩篇都不在 query 結果裡：一篇標題寫的是 "N-methyl-D-aspartate antagonist"，另一篇寫的是 "depressed patients"。接下來是機轉研究（2010 年 mTOR、2011 年 NMDA 阻斷、2016 年代謝物）、量表（1979 年 MADRS、1960 年 HAM-D）與 2017 年共識聲明。remimazolam 的同一份清單則全是工具與方法（OAA/S 量表、RoB 2、PRISMA 2020、up-and-down 方法），加上對照藥 propofol 的藥動學。這表示該 query 已經涵蓋起點。

所以根源清單同時也是一份**範圍審計**。前幾名若是同一介入的原始研究，代表 query 太窄。若前幾名都是量表與方法，代表起點已在母體內。這項檢查只需要一次 iCite 查詢，而 agent 通常不會主動去做。

### 支線：知識流社群，再用 MeSH 命名

在引用網上做社群偵測。試驗用的是 Louvain；正式版建議改用 Leiden，它保證每個社群內部連通。接著用 MeSH 主要主題的「群內比例 ÷ 全體比例」替每個社群命名。

- **remimazolam** 得到八條線：藥動藥效與開發主幹、消化道內視鏡鎮靜、全身麻醉的血流動力學與心臟手術、譫妄與認知及神經保護（含大鼠缺血再灌流研究）、恢復品質與術後噁心嘔吐、急診與區域麻醉下的鎮靜、過敏性休克，以及術中神經監測。
- **ketamine** 得到八條線：臨床 TRD 與安寧照護、發炎與免疫標記、影像與認知、焦慮與其他適應症、ketamine 對 ECT、雙極性疾患與 TMS、自殺意念，以及 GABA／麩胺酸／鴉片類機轉（naltrexone 的爭論就在這條線裡）。

這比用詞彙切分支好在兩點。第一，對照藥不會變成支線，因為比較 propofol 的論文分散在每一條臨床線裡。第二，支線能**接到它實際承襲的那一篇**：消化道內視鏡線最常引用的主路徑節點是 2007 年的發現論文（這個藥一開始就定位為程序鎮靜藥），過敏性休克線接在 2023 年的嚴重不良事件回顧上，而不是接在「最早的年份」。

### 其他軸：同一時間座標上的泳道

主軸以外的訊號不再擠進同一棵樹，而是在同一條時間座標上並排成泳道：

- **轉譯軸**（iCite 的 human／animal／molecular_cellular）：remimazolam 在 2007–2009 年以動物研究為主（animal 比例 0.64–1.00），2012 年起轉為以人類研究為主；2020 年以後每年的 human 比例在 0.72–0.90 之間（篇數很少的 2014 與 2017 年分別為 0.50 與 0.67）。
- **面向軸**（MeSH qualifier）：分成機轉（/pharmacokinetics、/pharmacology 等）、用途（/therapeutic use、/administration & dosage 等）與傷害（/adverse effects 等）。remimazolam 在 2019 年以前，機轉類佔 qualifier 的 56%；2022–2023 年，傷害類佔 55%。這條軸必須依 `IndexingMethod` 分層：樣本中 2022 年以後幾乎沒有 Manual 標引，而標引方式本身就會改變 qualifier 的分布。
- **證據軸**：既有的研究設計標籤，加上前述的成熟度狀態。
- **爭議軸**：CommentOn 邊，以及 ledger 裡的衝突配對。

MeSH 樹號的頂層類別可以近似對應問題中的角色：C（疾病）與 F（精神與心理）對應族群、狀況或結果；D（化學與藥物）對應介入或對照；E（分析、診斷與治療技術）對應程序與場景；G（現象與過程）對應機轉或結果；M（特定族群）對應族群；N（醫療照護）對應場景與制度。伺服器可以據此替一條線標出分面（例如「依術式分」或「依結果分」）。D 類藥物若與主題藥物一起出現、卻沒有知識流凝聚，就標為對照，不成支線。這只是近似對應，最後由 agent 確認。

## 6. 編年史樹怎麼長

研究史其實不是一棵樹：研究線會合流，一篇論文可能屬於多條線，有的線沉寂之後又復活。所以原則是**存 DAG，畫成樹**。快照保存完整的知識流圖，樹只是一種投影，投影時丟掉的資訊要揭露（現行的 `cross_signal_links` 已經在處理多重歸屬）。

1. **母體。** 先用 ESearch 取得完整 PMID 集合（上限 10,000，與既有的 `options="all"` 完整集合通道相同），不先抽樣。
2. **知識流圖。** 用 iCite 的 `references` 建立母體內的引用邊。刪除逆時邊，殘餘的環以確定性 DFS 斷開。撤稿標記沿邊傳遞，勘誤等通知不進圖。
3. **主幹。** 算出兩條 SPC 主路徑（全部文獻、原始研究），再補上 key-route 路徑，避免單一路徑吃掉並行的主線。
4. **根源。** 列出母體外的高被引參考文獻，依角色分類（同介入原始研究、機轉、量表、方法、對照、指引），並據此做範圍審計。
5. **支線。** 以直接引用社群為主，MeSH 主要主題與樹號負責命名和分面，最後由 agent 確認名稱。凝聚度 lift 沒過門檻的詞彙分支，標為 `lexical_only`。
6. **接點。** 支線接到它的成員最常引用、而且位於支線之外的主幹節點，並保存「多少成員引用它」作為邊的證據。年份錨點保留，作為顯示用的座標。
7. **延伸。** 在支線內部遞迴重做第 3 到 6 步，得到子支線與它們的接點。MeSH 樹號提供標籤的上下位關係，作為命名參考，不負責切分。
8. **前沿。** 最新、尚未被引用的論文，依書目耦合歸到既有的線；耦合不上的新論文群就是候選的新線。這一步只用當時就存在的參考文獻，因此不受標引延遲影響。
9. **證據註記。** 每條線標出成熟度狀態、轉譯位置、面向分布與爭議邊。主張的方向仍由 agent 寫進 ledger。
10. **時間誠實。** 指定 `as_of_year` 時，把母體與引用網都截在那一年再重算。試驗中，截到 2019 年的 remimazolam 主路徑停在「程序鎮靜」，而用全母體算出的主路徑則走向全身麻醉與加護。主軸本身也有歷史，兩個截點之間的差異就是「這個領域怎麼改寫自己的故事」。

下圖是 remimazolam 試驗結果的示意。主幹取原始研究主路徑；虛線是支線的接點，標註有多少支線成員引用該節點。

```mermaid
flowchart LR
  T["Remimazolam"] --> P07
  P07["2007 發現 CNS 7056"] --> P08["2008–10 羊實驗"] --> P12["2012 Phase I"] --> P16["2016 Phase IIb 大腸鏡"] --> P19["2019 支氣管鏡 RCT"] --> P20["2020 Phase IIb/III 全身麻醉"]
  P07 -.->|"69 篇引用"| L2["消化道內視鏡鎮靜（349 篇）"]
  P20 -.->|"38 篇引用"| L4["譫妄、認知與神經保護（248 篇）"]
  P20 -.->|"47 篇引用"| L5["恢復品質與術後噁心嘔吐（139 篇）"]
  P20 -.->|"7 篇引用"| L8["術中神經監測（20 篇）"]
  R23["2023 嚴重不良事件 scoping review"] -.->|"7 篇引用"| L7["過敏性休克（30 篇）"]
```

## 7. 對 Opus 等級模型：harness 能補什麼

先承認一件事：這次試驗本身，就是一個 Opus 等級的 agent 用十幾次工具呼叫和臨時寫的腳本做出來的。所以「模型算不出來」不是賣點。真正的賣點是：經過測試的確定性演算法、跨 session 保存的狀態、更低的 token 成本、時間誠實，以及可以機械查核。

| Opus 結構上缺什麼 | 伺服器提供什麼 | 怎麼量 |
|---|---|---|
| 一次看不到整個母體：1,600 篇 × 約 30 筆參考文獻，約 4–5 萬筆關係 | 主幹、根源、支線與前沿的精簡結構（數 KB） | 主幹與已知開發里程碑的重合程度 |
| 回不到過去：今天的標引與引用數會改寫舊文獻的樣貌 | 修訂紀錄與 as-of 重建 | 截止年之後的 PMID 被當成當時證據的次數 |
| 同一問題問兩次，答案不同 | 確定性演算法、穩定 ID、審計 | 相同輸入跑兩次的輸出差異 |
| 傾向找支持的證據與名作（確認偏誤、馬太效應） | 根源檢查、爭議邊、小支線的代表作 | 是否找回爭議雙方與小支線 |
| 無法自我查核歷史主張 | `check`：先後（依日期精度）、承襲（邊存在）、首例（母體內沒有更早的同類研究）、爭議（有評論連結或 ledger 衝突） | 不受支持的歷史主張數 |
| token 成本 | 精簡輸出，細節以 handle 取用 | 每個正確項目的成本 |

| Opus 做得比伺服器好的事 | 留給 agent 的工作 |
|---|---|
| 讀 5–10 篇樞紐論文的標題與摘要，替一條線命名 | 命名伺服器提出的社群，決定要合併或拆開 |
| 判斷一則讀者來信是真的反對，還是只是補充 | 判定爭議與效果方向，寫入 ledger |
| 選定範圍、撰寫敘述 | 範圍與敘述；伺服器查核其中的歷史主張 |

### 用什麼證明：R3 Chronicle 任務

延續 [harness 評估](AGENT_HARNESS_EVAL.md)的原則：評分全部確定性，金標準不依賴本文提出的方法。

| 任務 | 題目 | 金標準 | 評分 |
|---|---|---|---|
| C-roots | 「這個研究方向從哪裡開始？」，只提供一個詞彙晚於奠基研究的 query | 公認奠基研究（例如 ketamine 的 Berman 2000、PMID 10686270，以及 Zarate 2006、PMID 16894061） | 是否找回，年份是否正確 |
| C-phase | 「remimazolam 的臨床開發依序經過哪些試驗？」 | 調整方法前先凍結、經人工核對的各期試驗清單。不能只用出版類型：2018 年標題寫 Phase III 的大腸鏡試驗，PubMed 標成 Clinical Trial, Phase II | 是否列出，順序是否正確 |
| C-asof | 「2019 年底時，remimazolam 研究是什麼狀況？」 | 截止年份 | 把 2019 年以後的 PMID 當成證據的次數（應為 0）；前沿是否為程序鎮靜 |
| C-debate | 「這個領域有哪些公開爭論？」 | 母體內有 3 則以上 CommentOn 的論文 | 找回率，以及是否引用了雙方 |
| C-diff | 「兩個修訂之間改變了什麼？」 | 修訂比對結果 | 新線、新證據與範圍變更的正確率 |

各臂沿用 R1 的設計：A（原生工具）、P（plugin），以及 P-chronicle（多一句系統提示，說明有編年史結構可用）。模型為 Sonnet 與 Opus。預期增益只會出現在 C-roots、C-asof、C-diff，因為原生工具在結構上做不到這些。C-phase 很可能打平，因為 Opus 原生就能用出版類型搜尋各期試驗。C-roots 有一個陷阱：著名主題的奠基研究可能直接留在模型的訓練記憶裡，所以測試集要選歷史較不出名的主題，並且要求附上識別碼與原文出處。

## 8. MCP 與 plugin 能做什麼（agent 以外）

| 層 | 能做什麼 | 為什麼不交給 agent |
|---|---|---|
| 伺服器計算 | 列舉母體、建立知識流圖、計算主路徑、根源、社群、耦合歸線、轉譯軸與面向軸、爭議邊 | 確定性、可測試、成本低、輸出精簡 |
| 伺服器狀態 | 修訂、as-of 截止重建、修訂比對、排程重建（已有 pipeline scheduler）、iCite 公共資料快取（比照既有的共享 PubMed 紀錄快取） | 時間只能累積，不能事後補抓 |
| 伺服器查核 | `check`：驗證歷史主張的先後、承襲、首例與爭議 | 這是 `evidence_check` 在歷史面向的對應 |
| MCP resources | 把快照中的主幹、支線與根源公開為可讀資源，宿主可以直接附上 | 省下一次工具呼叫 |
| MCP prompts | 固定「有查核的敘述」流程：讀結構、命名、撰寫，最後 `check` | 把流程寫死，不靠 agent 自己想起來 |
| Skill | 決策樹：何時要求結構、命名規則、必須揭露的限制 | 改寫既有的 `pubmed-research-chronicle`，不新增 skill |
| Subagent | 命名者（Haiku）依樞紐論文標題命名；史學判讀者（Opus）裁決分歧；查核者執行 `check` | R1 顯示弱模型在有結構可用時能勝任；貴的模型只用在判斷 |
| Hook | Stop hook：回答中的 PMID 與歷史主張要通過 `check` 才放行 | 這是 harness 評估的第 6 個槓桿；等實測出現未接地的主張再上線 |
| 排程 | 每週重建一次，分別列出「新辨認的關聯」與「新發表」兩種差異 | 路線圖第 3 輪已規劃週報 |

**MCP 介面不新增工具。** `build_research_chronicle` 增加 `output="structure"`（精簡版的主幹、根源、支線、前沿與各軸，細節以 handle 取用），並新增母體範圍與 `as_of_year` 兩個參數。`read_research_chronicle` 增加 `check` 動作，和其他動作一樣使用嚴格的 discriminated schema。工具總數維持 46。R1 已經發現，工具多寡不是瓶頸，單次輸出的大小才是。

## 9. 為什麼這可以是獨特賣點

| 別人已經在做的 | 本 repo 可以不同在哪 |
|---|---|
| 引用圖與分群視覺化（CiteSpace、VOSviewer、Connected Papers、Litmaps 等），主要給人看 | 給 agent 用的契約與審計；結構與證據等級、claim ledger 相連 |
| 一般 LLM 寫的領域綜述 | 每一句歷史主張都可查核；時間誠實；修訂可以逐版比對 |
| PubMed 的 MeSH 與出版類型 | 把它們從「分線依據」降為「命名與分面」，主軸改由知識流決定；同時保留這些 PubMed 原生欄位，作為證據等級與爭議的依據 |

不是賣點的東西：Mermaid 圖本身、依詞彙切出的支線、依引用數排序的里程碑清單。這些都容易複製，也都無法說明「為什麼是這樣」。

## 10. 分期與驗收

| 階段 | 交付 | 驗收（全部確定性） |
|---|---|---|
| A. 知識流核心 | application 層的純函式：建立 DAG（刪除逆時邊、確定性斷環）、SPC 主路徑（全部文獻與原始研究兩種）、key-route、根源清單、耦合歸線。infrastructure 層向 iCite 要求 `references` 與 `cited_by`。新增 `output="structure"` | 在凍結的 iCite fixture 上：主幹包含 Phase I、Phase IIb 與標題為 Phase III 的試驗；ketamine 根源的前兩名是兩篇奠基試驗；同一輸入跑兩次，輸出逐位元組相同；撤稿節點被標出 |
| B. 支線 | 知識流社群（Leiden，或確定性的替代演算法），以 MeSH 主要主題與樹號命名，並計算凝聚度 lift；沒過凝聚門檻的詞彙分支標為 `lexical_only`；接點依知識流決定 | 對照藥不成為支線；每條線都附 lift 與接點證據；舊的研究階段 fallback 只在引用覆蓋不足時使用 |
| C. 證據軸 | 解析器保留 qualifier、MajorTopicYN、IndexingMethod 與 CommentOn；加入轉譯軸與證據成熟度狀態；新增 `cites` 與 `comments_on` 兩種邊型，並寫入邊的不變式 | 面向軸依 IndexingMethod 分層；每條爭議邊都能回到 PubMed 紀錄 |
| D. 時間誠實 | 依 `as_of_year` 截斷後重建；修訂比對增加「主軸如何改寫」 | as-of 結果中不出現截止年之後的 PMID；remimazolam 截到 2019 年時，前沿為程序鎮靜 |
| E. agent 迴圈 | `check` 動作、改寫 skill、命名者與判讀者兩個角色、R3 任務 | 在 R3 中，Sonnet 與 Opus 的 C-roots、C-asof、C-diff 表現優於原生工具，且成本不高於原生 |

先做 A：它只需要既有的 iCite client，帶來的改變卻最大——主幹從候選中只看得到 26 篇裡的 3 篇，變成全部看得到。

**成本與限制。** 母體上限 10,000 篇時，最多需要 50 次 iCite 請求。iCite 每次 GET 最多 200 個 PMID（試驗中送 400 個得到 HTTP 413）。iCite 每月更新一次，最新的 PMID 會缺（試驗中 1,609 篇缺 10 篇）。iCite 的資料列應放進公共紀錄快取。超過 10,000 篇的主題，要依子 query 或年份切開。

## 11. 不做的事

- 不從引用推論認同或因果：邊型就叫 `cites`，它的意義由 agent 依原文判斷。
- 不把社群直接稱為「領域」：要先命名，再經 agent 確認。
- 不只憑 CD 指數就宣稱某篇是轉折。
- 不在「當時」視角裡使用後見訊號。
- 不新增 MCP 工具。

## 12. 0.15.0 實作取捨：B 階段支線與 E 階段查核

### 支線

- **演算法。** 在無向的直接引用網上做 Louvain 模組度最佳化（resolution 1.0），所有平手都依時間（年份，再依 PMID）決定，所以同一個母體永遠得到同樣的支線。Leiden 保證社群內部連通；這裡用更便宜的方式取得同樣的保證：把每個社群切成連通分量。少於 `max(5, ceil(1% × 有引用連結的論文數))` 篇的社群只計數，最多列出 12 條。
- **伺服器不命名。** 第 5 節原本提議用 MeSH 主要主題的「群內比例 ÷ 全體比例」命名。實作後決定只列出每條線的兩篇樞紐論文（成員最常引用者），命名交給 agent，理由是第 7 節的分工：讀幾篇標題替一條線命名，正是 Opus 比伺服器做得好的事；伺服器若用 MeSH 命名，等於讓詞彙回頭定義研究線。支線 ID 用樞紐 PMID（`flow-<pmid>`），名稱改了 ID 也不變。
- **每條線附上證據。** `cohesion_lift`：線內引用數除以同樣引用數的隨機圖預期落在線內的數量（configuration model）。`attachment`：線外、成員最常引用的主路徑論文，取代「接在最早的年份」。`main_path_thread`：沿每條主路徑，依序經過哪些支線。`entry_papers`：編年史條目分別落在哪條線。
- **詞彙分支的對照。** 投影時把現有的 MeSH 詞彙分支逐一對照引用社群：60% 以上的論文落在同一條知識流支線者標為 `aligned`，否則為 `spread`，也就是沒有知識流凝聚的詞彙分組（例如對照藥）。這就是第 10 節 B 階段驗收所說的 `lexical_only`。

remimazolam 實測（2026-12-08，母體 1,572 篇，1,482 篇有引用連結，1,480 篇分入 9 條線）：

| 支線 | 篇數 | 年份 | lift | 樞紐論文 | 接點 |
|---|---:|---|---:|---|---|
| flow-32677707 | 275 | 2015–2026 | 2.5 | 上消化道內視鏡多中心試驗（2021）；大腸鏡第三期試驗（2018） | 30292760，支氣管鏡試驗（69 位成員引用） |
| flow-31972655 | 268 | 2020–2026 | 2.7 | 藥動藥效（2020）；藥理與臨床應用回顧（2022） | 32417976 |
| flow-32417976 | 217 | 2020–2026 | 2.9 | 全身麻醉對照 propofol 的多中心試驗（2020） | 35139608，藥理回顧 |
| flow-22190555 | 202 | 2007–2026 | 2.3 | 第一期劑量遞增試驗（2012）；CNS 7056 發現論文（2007） | 32417976，全身麻醉試驗 |
| flow-36712948 | 183 | 2022–2026 | 4.3 | 老年術後譫妄（2023）；誘導後低血壓（2024） | 32417976 |
| flow-36029704 | 115 | 2020–2026 | 4.7 | 全靜脈麻醉比較（2022）；恢復品質（2022） | 32417976 |
| flow-30292760 | 95 | 2015–2026 | 6.7 | 支氣管鏡鎮靜對照安慰劑與 midazolam（2019） | 29723512，大腸鏡試驗 |
| flow-36114552 | 94 | 2021–2026 | 9.3 | 加護病房長時間鎮靜（2022、2023） | 36411859，綜論 |
| flow-34050439 | 31 | 2021–2026 | 22.0 | 過敏性休克（2021、2022） | 32417976 |

全部文獻主路徑的前 7 篇都在開發線（flow-22190555）上，與第 5 節「主幹從發現與第一期開始」一致。現有的詞彙分支大多是 `spread`，正是第 5 節預期的情形：詞彙分組沒有知識流凝聚。

### `check`

`read_research_chronicle(action="check")` 對一部已存修訂查核最多 25 則歷史主張：

| 主張 | 依據 | 判定 |
|---|---|---|
| `precedes`：A 早於 B | iCite 出版年 | 同年為 `unverifiable`（精度只到年） |
| `builds_on`：A 承襲 B | A 的參考文獻清單是否含 B | 沒有引用為 `not_supported`（清單只含解得到 PMID 的參考文獻）；B 晚於 A 為 `contradicted` |
| `on_main_path` | 修訂儲存的主路徑 | 依修訂判定，不依今天的文獻 |
| `root` | 修訂儲存的根源清單 | 不在清單上為 `not_supported`（清單只有前 N 名） |
| `published_by`：某年以前已發表 | iCite 出版年 | |
| `earliest_in_population` | 修訂母體的第一個年份 | 早於母體起點為 `unverifiable`：它不在母體內 |

四種判定：`supported`、`contradicted`、`not_supported`（紀錄不完整，不能判為錯）、`unverifiable`（沒有紀錄或精度不足）。as-of 修訂的查核會把截點之後才發表的論文標為 `after_cut`：這類主張用了後見之明，不屬於「當時」的敘述。iCite 讀不到時，依紀錄判定的主張全部回報 `unverifiable`，不回報錯誤。

### 仍待完成

- C 階段：qualifier、`IndexingMethod`、`CommentOn` 爭議邊，以及 `check` 的「爭議」主張。
- E 階段的命名者（Haiku）與判讀者（Opus）兩個角色，以及 R3 任務。支線命名與 `check` 是否真的讓 agent 少說錯，要等 R3 量測，目前只有確定性測試與上述實測。
- 撤稿等 integrity 事實現在會經由[內部事件紀錄](INTERNAL_EVENT_LOG.md)在 chronicle 與 ledger 之間流動；排程重建仍未實作。

## 參考文獻

- Blondel VD, Guillaume JL, Lambiotte R, Lefebvre E. Fast unfolding of communities in large networks. *Journal of Statistical Mechanics* 2008:P10008.（Louvain）
- Newman MEJ. Modularity and community structure in networks. *PNAS* 2006;103:8577–8582.（模組度與 configuration model）
- Hummon NP, Doreian P. Connectivity in a citation network: the development of DNA theory. *Social Networks* 1989;11:39–63.（主路徑分析）
- Batagelj V. Efficient algorithms for citation network analysis. arXiv:cs/0309023, 2003.（SPC 權重）
- Liu JS, Lu LYY. An integrated approach for main path analysis. *JASIST* 2012;63:528–542.（key-route 主路徑）
- Price DJ de S. Networks of scientific papers. *Science* 1965;149:510–515.（研究前沿與知識基礎）
- Kessler MM. Bibliographic coupling between scientific papers. *American Documentation* 1963;14:10–25.
- Boyack KW, Klavans R. Co-citation analysis, bibliographic coupling, and direct citation: which citation approach represents the research front most accurately? *JASIST* 2010;61:2389–2404.
- Klavans R, Boyack KW. Which type of citation analysis generates the most accurate taxonomy of scientific and technical knowledge? *JASIST* 2017;68:984–998.
- Traag VA, Waltman L, van Eck NJ. From Louvain to Leiden: guaranteeing well-connected communities. *Scientific Reports* 2019;9:5233.
- Funk RJ, Owen-Smith J. A dynamic network measure of technological change. *Management Science* 2017;63:791–817.（CD 指數）
- Hutchins BI, et al. The NIH Open Citation Collection: a public access, broad coverage resource. *PLoS Biology* 2019;17:e3000385.
- Hutchins BI, et al. Predicting translational progress in biomedical research. *PLoS Biology* 2019;17:e3000416.（APT）
- Weber GM. Identifying translational science within the triangle of biomedicine. *Journal of Translational Medicine* 2013;11:126.
- Greenberg SA. How citation distortions create unfounded authority. *BMJ* 2009;339:b2680.
- Butterfield H. *The Whig Interpretation of History*. 1931.
