# 內部事件紀錄：為什麼是 log，不是 message broker

> 狀態：2026-12-08，描述 0.15.0 已實作的行為。程式在 `domain/value_objects/domain_events.py`、`application/event_log.py` 與 `infrastructure/event_log.py`；架構適應度測試在 `tests/test_architecture_layers.py`。
> 相關設計：[Chronicle 第一性原理](RESEARCH_CHRONICLE_FIRST_PRINCIPLES.md)、[Chronicle 的時間與空間](RESEARCH_CHRONICLE_TIME_AND_SPACE.md)、[Evidence ledger](EVIDENCE_LEDGER_AND_HUB.md)。
> 0.16.0 補充：事件紀錄也記錄選用決策模型的每個答案（`decision.model_answered`），見[查詢 broker 與決策點](QUERY_BROKER_AND_DECISIONS.md)。

## 結論先講

1. **需要的不是「傳訊息」，而是「讓事實被之後的人讀到」。** Chronicle 在建構時看到某篇論文已撤稿；evidence ledger 在查核時看到某篇納入研究被撤稿。兩邊都需要對方發現的事實，但它們常常不在同一個行程，甚至不在同一天執行。
2. **本伺服器沒有可以常駐的地方。** 它以多個短命行程執行：每個 MCP host 一個 stdio 行程，一個 agent 團隊可能有好幾個 host，也可能另外跑 HTTP 服務。這些行程共用同一個租戶資料目錄，沒有 daemon。行程內的 publish/subscribe 送不到別的 agent 的行程；外部 broker（Redis、NATS、RabbitMQ）則會讓一個 `pip install` 的工具多出一項維運依賴。
3. **所以做成租戶目錄裡一份只增不改的事件紀錄。** 生產者寫入，消費者在服務請求時依主題或序號拉取。一份 SQLite 檔（`events.sqlite`），WAL 模式，`BEGIN IMMEDIATE` 寫入，讓多個行程可以安全地同時追加。
4. **事件紀錄就是事實的交易時間軸。** 每筆事件都有 `recorded_at`。它補上雙時間模型缺的一塊：一部修訂寫好之後不會被改寫，但它之後才得知的事實可以被讀到，並標明是「修訂之前就知道、它卻漏了」，還是「修訂之後才知道」的後見之明。
5. **架構成熟度要能被測試，而不是只寫在文件裡。** 本版加入架構適應度測試：掃描每個模組的 import，DDD 分層與兩個 bounded context 之間的界線一旦被跨越就失敗。目前有兩個已知例外，清單只能縮小。

## 1. 從零開始：兩個 context 之間要交換什麼？

先列出實際需要跨 context 流動的事實，而不是先選技術：

| 事實 | 誰發現 | 誰需要 | 今天怎麼處理 |
|---|---|---|---|
| 某篇論文已撤稿、部分撤稿或有關切聲明 | Chronicle 建構（PubMed 出版類型查詢）；ledger 的 `check`（PubMed 紀錄） | 另一方：已寫好的 chronicle 修訂，以及納入該論文的 ledger | `record.integrity_observed` |
| 某主題記錄了一部新修訂 | Chronicle 建構 | 之後的排程重建、通知（尚未實作） | `chronicle.revision_recorded` |

這兩件事有共同特徵：

- **是觀察到的事實，不是指令。** 沒有人在等回覆，也不需要「恰好一次」執行某個動作。
- **以後還會再被觀察到。** 撤稿是 PubMed 上的狀態，下一次建構或查核會再看到一次。
- **消費者不在場。** 寫入的那一刻，需要它的那一方多半沒有在執行。

這三點決定了答案：需要的是一份耐久、有序、可以事後查詢的事實紀錄，不需要即時推送，也不需要投遞保證。

## 2. 為什麼不是 broker

| 選項 | 能否跨行程 | 消費者不在時 | 維運成本 | 結論 |
|---|---|---|---|---|
| 行程內 pub/sub（event bus） | 否 | 事件遺失 | 無 | 送不到另一個 agent 的行程 |
| 外部 broker（Redis Streams、NATS、RabbitMQ） | 是 | 視設定保留 | 需要常駐服務、連線設定、安全邊界 | 對一個以 `uvx` 啟動的工具過重；多數使用者沒有 broker |
| 讓 context 直接讀對方的資料表 | 是 | 可讀 | 無 | 破壞 bounded context：一方的 schema 變動會讓另一方壞掉 |
| **租戶目錄裡的只增事件紀錄** | 是（共用檔案） | 不遺失，之後拉取 | 一個 SQLite 檔 | **採用** |

broker 解決的是「把訊息即時交給正在等的消費者」。這裡沒有正在等的消費者，所以 broker 的核心價值用不上，成本卻全部要付。若日後真的出現常駐消費者（第 7 節），它也只要從這份紀錄依序號讀取；紀錄本身可以原樣接到任何 broker 前面。

## 3. 契約

| 面向 | 規則 |
|---|---|
| 排序 | 每個租戶一條序列（SQLite `AUTOINCREMENT`，號碼不重用）。`recorded_at` 是交易時間。 |
| 冪等 | 每種事件有 `dedupe_key`。鍵已存在時 `INSERT OR IGNORE`，所以保留的是**第一次**觀察，重試是安全的。撤稿的鍵是 `pmid + status`：同一篇論文先有關切聲明、後來撤稿，是兩個事實。 |
| 投遞 | 只有拉取。消費者依 `subjects`（例如 `pmid:123`）、`types` 或 `after` 序號讀取。沒有在執行的消費者不會漏掉任何事。 |
| 耐久 | 在生產者提交自己的狀態**之後**才寫入。兩者之間當機會遺失事件；因為目前的事實都會被下一次建構或查核重新觀察，遺失的代價是延遲，不是錯誤。 |
| 失敗 | `record_events` 從不讓生產者失敗：寫不進去就記一則警告，回傳空清單。消費者讀不到時回報「無法讀取」（`None`），不回報「沒有發現」。 |
| 格式 | `pubmed-search-event/v1`：`sequence`、`recorded_at`、`type`、`subject`、`producer`、`data`。事件名用過去式，描述已發生的事。 |
| 讀取 | 讀取不會建立檔案；沒有事件的租戶回傳空清單。查詢是一條靜態 SQL，以 `json_each` 展開可選的篩選條件。 |

不保證的事情也要寫清楚：沒有跨行程的即時通知；沒有與生產者狀態的原子性（第 7 節的 outbox）；沒有保留期限或壓縮，事件會一直累積（目前每次建構只寫數筆）。

## 4. 生產者與消費者

```mermaid
flowchart LR
  Build[Chronicle build] -->|revision_recorded, integrity_observed| Log[(events.sqlite)]
  Check[Ledger check] -->|integrity_observed| Log
  Log -->|integrity_learned_elsewhere| Load[Chronicle load: summary and structure]
  Log -->|integrity_events| Summary[Ledger summary]
```

- **Chronicle 建構**寫入一筆 `chronicle.revision_recorded`，以及結構中每篇撤稿論文的 `record.integrity_observed`（附 chronicle ID、修訂號、是否在主路徑上）。
- **Ledger `check`** 對狀態值得注意的 integrity flag（撤稿、部分撤稿、關切聲明）寫入 `record.integrity_observed`（附 ledger ID）。
- **Chronicle `load`**（摘要與 `output="structure"`）列出「這部修訂之外得知的 integrity」：事件紀錄中關於本修訂條目或結構論文的事實，排除修訂自己的結構已標出的撤稿。每筆標上 `when`：`before` 表示系統早就知道、這部修訂卻沒有反映；`after` 是相對於這部修訂的後見之明。修訂本身從不改寫。
- **Ledger `summary`** 增加 `integrity_events`：關於納入研究、而 ledger 儲存的中繼資料沒有顯示的事實。ledger 自己的 `check` 也會出現在這裡，因為 `check` 不改寫已儲存的中繼資料。

兩個 context 都只依賴 application 層的 `EventLog` port，彼此完全不 import。具體的 SQLite 實作由 presentation 層組裝時注入；沒有注入時消費者回報「無法得知」，而不是「沒有發現」。

## 5. 和雙時間模型的關係

[時間與空間](RESEARCH_CHRONICLE_TIME_AND_SPACE.md)區分了有效時間（論文何時發表）與交易時間（本伺服器何時記錄）。修訂的 `updated_at` 是**結論**的交易時間；事件紀錄的 `recorded_at` 是**事實**的交易時間。兩者分開之後，可以誠實回答三個不同的問題：

| 問題 | 讀什麼 |
|---|---|
| 2026-06-30 那天，這部編年史怎麼說？ | `load` 加 `recorded_on`，讀當時的修訂 |
| 那時候系統是否已經知道某篇撤稿？ | 該事實的 `recorded_at` 是否早於修訂的 `updated_at`（`when="before"`） |
| 這部修訂之後又得知了什麼？ | `when="after"` 的事實；它們是後見，不能拿來說修訂當時錯了 |

## 6. 架構適應度測試

DDD 分層原本只寫在 AGENTS.md，靠人工審查維持。本版把它寫成測試（Ford、Parsons 與 Kua 所說的 fitness function）：以 AST 掃描每個模組的絕對與相對 import，包括只在型別註記中使用的 import，因為以具體 adapter 標註的 port 仍然讓兩層耦合。

| 規則 | 理由 |
|---|---|
| `domain` 不 import 其他層 | 領域模型不依賴任何技術 |
| `application` 不 import `infrastructure` 與 `presentation` | adapter 實作 application 的 port，方向不能顛倒 |
| `infrastructure` 不 import `presentation` | 組裝只發生在最外層 |
| `shared` 不 import 任何層 | 共用工具不能把層綁在一起 |
| `application.chronicle` 與 `application.evidence_ledger` 互不 import | 兩個 context 只透過事件紀錄交換事實 |

已知例外只有兩個，都是型別註記：`TimelineBuilder` 與 reference verification 以具體的 `LiteratureSearcher` 標註，而不是 port。例外清單是棘輪：修好的例外若還留在清單上，另一個測試會失敗，要求把它刪掉；新的跨層 import 則直接失敗。

## 7. 延後的事

| 項目 | 為什麼延後 | 重新考慮的條件 |
|---|---|---|
| MCP resource 訂閱與通知 | 需要 host 長時間保持連線；stdio host 多半不支援 | 主要 host 支援 `resources/subscribe`，且使用者要求即時提醒 |
| 排程重建消費者 | 需要常駐的排程器讀取 `revision_recorded` 與撤稿事實 | pipeline scheduler 能在租戶內常駐執行 |
| Transactional outbox（事件與生產者狀態同一交易） | Chronicle 修訂存在 JSON 檔，ledger 在另一個 SQLite 檔；目前的事實都會再被觀察到，遺失只造成延遲 | 出現無法重新觀察的事件，例如人工裁決 |
| 保留期限與壓縮 | 每次建構只寫數筆事件 | 單一租戶的事件數影響讀取延遲 |
| 更多事件種類（全文登錄、pipeline 執行、ledger 裁決） | 還沒有消費者需要 | 某個 context 需要另一個 context 的事實才能回答使用者 |
| 兩個型別例外改用 port | 改動 `TimelineBuilder` 與 reference verification 的建構子，超出本版範圍 | 下一次修改這兩個模組時一併處理 |

## 參考文獻

- Evans E. *Domain-Driven Design: Tackling Complexity in the Heart of Software*. Addison-Wesley; 2003.（bounded context）
- Vernon V. *Implementing Domain-Driven Design*. Addison-Wesley; 2013.（domain events）
- Kreps J. The log: what every software engineer should know about real-time data's unifying abstraction. LinkedIn Engineering; 2013.
- Kleppmann M. *Designing Data-Intensive Applications*. O'Reilly; 2017.（log-based messaging、冪等與 exactly-once 的取捨）
- Richardson C. *Microservices Patterns*. Manning; 2018.（transactional outbox）
- Ford N, Parsons R, Kua P. *Building Evolutionary Architectures*. O'Reilly; 2017.（architectural fitness functions）
- Snodgrass RT. *Developing Time-Oriented Database Applications in SQL*. Morgan Kaufmann; 1999.（交易時間）
