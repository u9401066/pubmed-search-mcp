# 查詢 broker 與決策點：讓伺服器的選擇看得見、改得動

> 狀態：2026-12-09，描述 0.16.0 已實作的行為，以及 0.17.0 加入的多決策者組合（§4a）。程式在 `application/unified/decisions.py`、`application/decision_model.py`、`application/deciders/`、`infrastructure/decision_model.py`、`application/search/library_search.py` 與 `application/pipeline/executor.py`。
> 量測：[決策模型差異檢測報告](../reports/decision_model_difference_2026-12-09.md)、[本機決策者與 R3 實測報告](../reports/local_deciders_and_r3_2026-12-09.md)。相關設計：[內部事件紀錄](INTERNAL_EVENT_LOG.md)、[Evidence ledger](EVIDENCE_LEDGER_AND_HUB.md)、[Unified search 架構](../architecture/UNIFIED_SEARCH_ARCHITECTURE.zh-TW.md)。

## 結論先講

1. **broker 的骨架早就有了，缺的是決策的出口。** `unified_search` 已經是請求 → 計畫 → 有型別的來源 port → 各來源 adapter → 合併、去重、融合的中介者。缺的是：決策散在程式各處、外部看不到也改不了；pipeline 另有一個 broker；內部資料不是來源。
2. **所以不加新模組，而是把現有的計畫變成唯一的決策載體。** 每個選擇都是計畫裡的一列 `PlanDecision`：值、由誰決定、理由、改變它的參數。`dry_run=true` 回傳建議計畫，agent 改一個參數再呼叫一次。沒有新增工具（仍為 46 個）。
3. **判斷可以外部化，不變式不行。** 來源、年份、放寬、排序、權重是判斷，可以交給 agent 或模型。輸入驗證、配額、授權、識別碼合併規則與輸出上限是不變式，留在程式裡。
4. **小型決策模型接在明確的決策點上，預設關閉，而且要先量測。** `DecisionModelPort` 有兩個決策點：篩選排序與未標引論文的研究設計。HTTP adapter 呼叫本機的 laya-serve。量測結果決定預設值：研究設計的 zero-shot 答案在它會介入的論文上準確率太低，所以改為需明確啟用，門檻 0.9。
5. **兩條搜尋路徑合流，內部資料成為來源。** pipeline 的搜尋步驟改呼叫 `unified_search` 的同一組來源 runner；租戶登錄的全文以 `library` 來源參與同一套路由與合併。

## 1. 從零開始：一次檢索裡有哪些選擇？

| 選擇 | 0.15.0 的位置 | 誰最有資訊做這個決定 |
|---|---|---|
| 查哪些來源 | registry 的分派設定 | agent（知道 protocol 列了哪些資料庫） |
| 年份範圍 | 查詢文字解析 | agent |
| 要不要語意擴充、deep search | `planning.py` | agent（知道要精確還是要廣） |
| 要不要放寬檢索 | `tiering.py` | agent（系統性回顧不放寬） |
| 排序方式 | `DispatchStrategy` 依意圖決定 | agent |
| 融合權重 | 寫死的 `DEFAULT_CHANNEL_WEIGHTS` | 之後由資料決定 |
| 篩選時先看哪些紀錄 | 插入順序 | 小型模型可以大量初判 |
| 未標引論文的研究設計 | 標題、摘要的文字樣式 | 小型模型可以補，但要先量測 |

前六項的共同點：伺服器有合理的預設，但研究問題的脈絡在 agent 那邊。後兩項的共同點：每次呼叫要判斷的量很大、輸出有型別、而且 repo 本身會產生標籤（ledger 的判定、PubMed 的出版類型）。

## 2. 決策點契約

`UnifiedSearchPlan.decisions` 是一個 `PlanDecision` 的序列：

| 欄位 | 意義 |
|---|---|
| `point` | `sources`、`year_range`、`semantic_enhancement`、`deep_search`、`broadening`、`mesh_correction`、`ranking`、`channel_weights` |
| `value` | 這次採用的值 |
| `decided_by` | `default`（伺服器）、`agent`（呼叫參數）、`config`（部署設定）、`model`（決策模型） |
| `basis` | 理由，例如「profile 'moderate'」或「options no_relax」 |
| `override` | 改變它的參數，例如 `options="no_relax"`、`sources="auto,-semantic_scholar"` |

規則：

- **每個決策都有出處。** 從查詢文字讀出的年份算伺服器的決定（`default`），因為 agent 沒有明確給 `filters`。
- **同一張表出現在三個地方。** `dry_run` 的回應、search-run journal 與 research artifact 的查詢策略，讓之後的讀者知道哪些選擇是誰做的。
- **往返只用既有參數。** 沒有新的計畫格式、沒有「套用計畫」的工具。agent 讀 `override`，在下一次呼叫帶上。這讓不想做決策的人完全不用碰它：預設仍是一次呼叫。

## 3. 決策模型介面

```text
application/decision_model.py      DecisionModelPort, DecisionQuestion, DecisionAnswer, ask_decision_model
infrastructure/decision_model.py   LayaDecisionModel (HTTP), decision_model_from_settings
```

- **在行程外，不在行程內。** 每個 MCP host 開一個短命的 stdio 行程；每個行程各載入一顆約 800 MB 的模型不合理，也會把 torch 帶進 `uvx` 安裝。adapter 以 HTTP 呼叫本機的 laya-serve，同一台機器的所有行程共用一顆模型。
- **預設關閉。** 沒有設定 `PUBMED_DECISION_MODEL_URL` 時使用 `NullDecisionModel`，所有呼叫端的行為和沒有模型時逐位元相同。
- **預設只連本機。** 題目與摘要會送給模型；非 loopback 位址必須明確設定 `PUBMED_DECISION_MODEL_ALLOW_REMOTE=true`。
- **失敗就棄權。** 逾時、錯誤、回傳筆數不符，都當作沒有答案，呼叫端照常完成。每個請求送 16 筆（CPU 上每筆約 0.5 秒），逾時預設 30 秒；後段請求失敗時保留已取得的答案，其餘下次再問。
- **每個答案都記錄。** 寫入租戶事件紀錄（`decision.model_answered`）：決策點、PMID、輸入的 sha256、答案、機率、模型與版本。同一輸入、同一模型版本只記一次，下次直接重用。這同時滿足可重現（系統性回顧要能重播）與之後校準的需要。

兩個決策點：

| 決策點 | 用在哪裡 | 模型能做的事 | 模型不能做的事 |
|---|---|---|---|
| `screening_priority` | `evidence_ledger` 的 `next_batch` | 只排序：可能納入的先發給 agent，附 `model_priority.score`（排序分數，不是納入機率） | 排除任何紀錄；每筆仍要 agent 判定 |
| `study_design` | 研究編年史 | 只補 PubMed 未標引、文字樣式也判斷不了的論文，標 `[model]` | 覆蓋 PubMed 標引或文字樣式的判斷 |

## 4. 量測決定預設值

在接上模型之前先量測差異，結果在[檢測報告](../reports/decision_model_difference_2026-12-09.md)。對設計的影響：

- **研究設計：預設不啟用，門檻 0.9。** 模型只會介入文字樣式棄權的論文；在這個子集上，zero-shot 答案整體只有 27% 正確，只採用 ≥ 0.9 的答案時是 63%。最常見的錯誤是把敘述性回顧判成系統性回顧，會誤抬證據等級。介面保留，讓經過微調或校準的模型可以接上並用同一套方法重新量測。
- **篩選排序：有效，但沒有贏過便宜的作法。** 七個 CLEF TAR 回顧上，WSS@95 由不排序的 −0.002 升到 0.339；只用回顧標題做 BM25 是 0.332，用 agent 已做的判定即時重訓分類器是 0.673。所以模型仍預設關閉，文件不建議為了排序而部署它；`screening_priority` 是設定 URL 後唯一預設啟用的決策點。重播 ledger 的批次流程後，評分視窗改為 `max(64, 4 × 每批筆數)`；分數平均 0.62、納入比例 2.5%，所以回傳欄位叫 `score`，不叫機率。
- **最大的效益在不需要外部模型的地方。** 從 ledger 自己的判定學習，是下一個要做的決策來源。

這條規則也適用之後的決策點：先有量測、贏過不用模型的作法，才在文件中建議開啟。

## 4a. 多個決策者怎麼組合（0.17.0）

一個決策點可以有好幾個決策者：PubMed 標引、文字規則、本機學習模型、外接的決策模型，最後是 agent。它們怎麼組合，是一條**政策**，寫成資料放在 `application/deciders/policies.py`，回應、事件紀錄與這份文件都引用同一個名稱與版本。目前設定實際啟用哪些決策者，可以讀唯讀資源 `pubmed://decisions/policies`（不增加工具）。

| 決策點 | 組合方式 | 決策者（依序） | 為什麼這樣組合 |
|---|---|---|---|
| `screening_priority`（`screening-priority/2`） | `prior_then_learned` | 先驗：BM25 對 ledger 問題、選用的決策模型（以名次平均融合）；學習器：以 ledger 已有判定重訓的 TF-IDF 邏輯迴歸 | 學習器需要至少一筆納入和一筆排除才能訓練，先驗補上冷啟動；有了判定後學習器單獨排序，因為再和先驗融合反而變差（WSS@95 0.627 對 0.647）。學習器接手後不再詢問外部模型 |
| `study_design`（`study-design-learned/2`） | `cascade` | PubMed 標引 → 文字樣式 `[heuristic]` → 本機分類器 `[learned]` → 選用的決策模型 `[model]` → 未知 | 每一步只處理前面都判斷不了的論文；標籤說明出處。本機分類器用同一母體已標引論文的出版類型當標籤，只在最高類別領先次一類別 ≥ 0.3 時填入 |

所有政策共同遵守：

- **只排序或補空白，不排除，也不覆蓋標引。** 每筆紀錄仍要 agent 判定。
- **確定性的判定不是決策點。** `check`、引文驗證、去重身分規則不交給任何模型。
- **可重播。** 每次排序或填補都寫成 `decision.policy_applied` 事件：政策版本、實際作答的決策者、判定數、結果的 sha256（排序另存前 50 筆）。外部模型的每個答案仍另記 `decision.model_answered`。
- **誰排前面看實測。** 本機決策者預設開啟是因為量測贏過不排序與單一模型（[報告](../reports/local_deciders_and_r3_2026-12-09.md)）；外部模型仍預設關閉。

本機決策者為什麼可以在行程內：TF-IDF 與邏輯迴歸只用標準函式庫，沒有下載、沒有服務。以 CLEF TAR 真實摘要量測，4,000 筆已判定時每批約 1.5 秒；要重算文字特徵的批次約 2.5 秒。行程只保留最近一次的文字特徵，所以重算發生在行程的第一批、輪到另一個 ledger、紀錄增加之後，以及佇列很長時每前進約 1,000 筆；最後要用到的紀錄排在 9,000 筆之後時則每批都重算。別的 agent 租用中的紀錄也算在特徵內，所以多人同時篩選不必重算。這些計算在背景執行緒，但純 Python 會占住直譯器鎖：排序進行的這幾秒，同一行程的其他請求仍會前進，只是事件迴圈每一輪多等約 5 毫秒。擬合收斂到唯一最佳解；分數取到小數第 6 位，同分依佇列順序，所以同樣的 ledger 狀態在不同平台與 Python 版本得到同樣的順序。這和 §3「模型在行程外」不衝突：那條規則針對的是需要數百 MB 權重的模型。

## 5. 一份來源目錄

**pipeline 合流。** pipeline 的 `search` 步驟改呼叫 `build_default_search_functions` 給 normal planner 的同一組 runner。同一個搜尋送到各來源的請求相同，回傳同一種 `SourceAdapterResult`；PRISMA-S 紀錄取自結果的 provenance，所以不變（有回歸測試）。runner 只轉送有設定的篩選條件。規劃仍然刻意分開：儲存的搜尋必須只執行它宣告的步驟，不繼承 normal 的放寬與 enrichment。

**內部資料成為來源。** `library` 是租戶以 `register_fulltext` 登錄的全文。組合根依租戶綁定（`UnifiedSourceBroker(internal_search_functions=...)`），所以它和外部 API 走同一套路由、PMID／DOI 合併與融合。

| 性質 | 規則 | 理由 |
|---|---|---|
| 本機 | 不連網、不耗配額 | 讀的是租戶自己的檔案 |
| 需指名 | 不在任何自動分派設定裡 | 一般搜尋的來源組合不該取決於租戶登錄了什麼 |
| 關鍵字 | 每個詞都要出現在標題、摘要或內文；標題權重最高 | 沒有索引服務；布林與欄位標籤不適用 |
| 年份 | 不套用，回應會說明 | 登錄的紀錄沒有出版年，靜默丟棄比說明更糟 |
| pipeline | 不接受 | 儲存的系統性檢索必須可重現，租戶的收藏不是可重現的資料庫 |

## 6. 判斷有沒有疊床架屋

設計討論時定下的四個標準，以及這一版的結果：

| 標準 | 結果 |
|---|---|
| 取代還是並列？ | 寫死的排序選擇與融合權重改由決策表揭露；pipeline 的第二個 broker 改走正規 runner（舊路徑只留給沒注入 runner 的嵌入者） |
| 不想做決策的人能不能完全不碰？ | 能。預設一次呼叫；`dry_run` 是選用的；模型預設關閉 |
| 錯誤的決策會被擋住嗎？ | 來源與選項仍經過 registry 與輸入驗證；模型只能排序或在高信心時補「未知」 |
| 能量測嗎？ | 決策模型已量測；`dry_run` 往返的效益（agent 修改的計畫是否優於預設）留給 harness 評估 |

## 7. 還沒做的

- 用 harness 量測「agent 修改過的計畫」與「預設計畫」在召回率、精確度與成本上的差異。
- 依事件紀錄累積的結果調整融合權重與放寬策略（目前只記錄，不學習）。
- ~~研究設計模型的微調~~：0.17.0 改以本機分類器實作（§4a），同主題訓練時填補約 30%、準確率 96%；外接模型的微調仍未做。
- 篩選的學習器目前每次 `next_batch` 都從頭重訓；ledger 很大時可改為增量更新或快取 TF-IDF。
- 研究工作區、ledger 與編年史成為 `library` 以外的內部來源。
