"""Write docs/providers/EXTERNAL_SERVICES.md and its Traditional Chinese edition from the service catalog.

    uv run python scripts/build_external_services.py           write both pages
    uv run python scripts/build_external_services.py --check   fail when a page is not what the code says

The facts come from ``infrastructure/sources/service_catalog.py`` and from the
clients, registries and settings that ``service_status.py`` reads. The texts
around them are here, one set per language. No request is sent.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pubmed_search.infrastructure.sources.service_catalog import (
    EXTERNAL_SERVICES,
    ROLES,
    STEP_SWITCHES,
    ExternalService,
)
from pubmed_search.infrastructure.sources.service_status import (
    fulltext_route,
    off_by_default,
    on_by_default,
    other_seconds,
    seconds_between_requests,
    step_switches,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pubmed_search.infrastructure.sources.service_status import Identifier, RouteStep

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "docs" / "providers"
SOURCE = "src/pubmed_search/infrastructure/sources/service_catalog.py"
BY_KEY = {service.key: service for service in EXTERNAL_SERVICES}

PAGES = {"en": FOLDER / "EXTERNAL_SERVICES.md", "zh": FOLDER / "EXTERNAL_SERVICES.zh-TW.md"}

#: The column names of each table.
HEADS = {
    "en": {
        "search": ("Service", "Used for", "What it does", "What it needs"),
        "fulltext": ("Order", "Who is asked", "PMCID", "PMID", "DOI", "What it gives"),
        "maintainer": ("Key", "Hosts", "Settings", "Pace", "Search key", "Weekly check", "Module"),
    },
    "zh": {
        "search": ("服務", "用途", "做什麼", "需要什麼"),
        "fulltext": ("順序", "詢問對象", "PMCID", "PMID", "DOI", "提供什麼"),
        "maintainer": ("鍵", "主機", "設定", "請求頻率", "檢索鍵", "每週檢查", "模組"),
    },
}

TEXTS = {
    "en": {
        "title": "External Services",
        "other": "[繁體中文](EXTERNAL_SERVICES.zh-TW.md)",
        "intro": "Every service that PubMed Search can contact, on the internet or at an address you set: {count} entries, "
        "{ready} of which work without any setting. This page is written by `scripts/build_external_services.py` from the code; do not edit "
        "it by hand. `pubmed-search sources` prints the same list and says what is on, off or lacks a setting on your "
        "own machine. An image address that you give to `prepare_figure_search` is read as well.",
        "search_title": "Search and data services",
        "search_intro": "Asked when you search, look something up, follow citations or want figures. Settings are "
        "names of environment variables.",
        "nothing": "nothing",
        "optional": "nothing; optional: {names}",
        "needs": "{names}",
        "contract": "a contract, and {names}",
        "or": " or ",
        "fulltext_title": "Reading full text: who is asked, in which order",
        "fulltext_intro": "`get_fulltext` and `pubmed-search fulltext` go down this list. The next one is asked as "
        "soon as the one before fails, has no text or is slow, so a later one can start before an earlier one has "
        "answered; a copy from PubMed Central with sections and tables is preferred to any PDF. A text that you "
        "registered yourself is served before anybody is asked. The three columns say who is asked when you start "
        "from that kind of number. PubMed and Crossref are asked beside the list, to make sure that the DOI and the "
        "PMID belong to one article.",
        "article_ids": "finds the other numbers of the article",
        "yes": "yes",
        "no": "-",
        "once": "once the {wanted} is known",
        "together": "Step {number} asks these at the same time, and {others} again, for links to a copy.",
        "own": "only a DOI of its own",
        "once_own": "once a DOI of its own is known",
        "only_with": " Only with {needs}.",
        "step_off": " `{name}=false` leaves this step out.",
        "last": "reads the best links that the step before found",
        "extended": " With `extended_sources=true` the last two steps are also done when a text was found already.",
        "maintainer_title": "For maintainers",
        "maintainer_intro": "Pace is what the client keeps between two requests, read from its own constant; "
        "requests that keep another pace are named. `pubmed`, `ncbi_citation_matcher`, `ncbi_citation_exporter`, "
        "`ncbi_pmc` and `ncbi_extended` share one budget; other clients count for themselves, so on one host the paces add up. "
        "Weekly check is the live test that `.github/workflows/provider-contracts.yml` runs; services without one "
        "need a contract or have an address that only the operator knows, and one that needs a contact address is "
        "skipped until the repository has the Actions variable `NCBI_EMAIL`. "
        "`PUBMED_SEARCH_DISABLED_SOURCES` takes the search keys: `unified_search` then leaves these sources out. The "
        "shell commands, full text and other lookups still ask the service.",
        "varies": "varies",
        "switch_on": "{name} (on)",
        "switch_off": "{name} (off)",
        "required": "{names} (required)",
        "pace_none": "none fixed",
        "pace_many": "{number} a second",
        "pace_few": "one in {number} s",
        "pace_key": "; {pace} with a key",
        "pace_other": "; {covers}: {pace}",
        "check_needs": "{check} (needs {names})",
        "none": "-",
        "more": "[Source contracts](../architecture/SOURCE_CONTRACTS.md) explains rights, provenance and what to "
        "promise a reader. To add a service, follow "
        "[Adding a source connector](../development/DEVELOPER_GUIDE.md#adding-a-source-connector).",
    },
    "zh": {
        "title": "外部服務清單",
        "other": "[English](EXTERNAL_SERVICES.md)",
        "intro": "PubMed Search 可能連線的所有服務，包括網路上的服務與您自行設定的位址：共 {count} 項，其中 {ready} 項不需任何設定即可使用。本頁由 "
        "`scripts/build_external_services.py` 依程式碼產生，請勿手動修改。`pubmed-search sources` 會列出同一份清單，"
        "並說明在您的電腦上哪些已啟用、未啟用或缺少設定。"
        "您交給 `prepare_figure_search` 的圖片網址也會被讀取。",
        "search_title": "檢索與資料服務",
        "search_intro": "在您檢索、查詢資料、追蹤引用或需要圖片時使用。設定欄列的是環境變數名稱。",
        "nothing": "不需設定",
        "optional": "不需設定；可選：{names}",
        "needs": "{names}",
        "contract": "合約，以及 {names}",
        "or": " 或 ",
        "fulltext_title": "讀取全文：依序詢問哪些服務",
        "fulltext_intro": "`get_fulltext` 與 `pubmed-search fulltext` 依此清單由上而下進行。前一項失敗、沒有全文或太慢時，"
        "就開始問下一項，因此後面的服務可能在前面的服務回覆之前就開始。PubMed Central 有章節與表格的版本優先於任何 PDF。"
        "您自行登錄的全文會最先使用，不會詢問任何服務。中間三欄表示從該種編號開始時會問誰。此外會另外查詢 PubMed 與 Crossref，"
        "確認 DOI 與 PMID 屬於同一篇文章。",
        "article_ids": "找出文章的其他編號",
        "yes": "是",
        "no": "-",
        "once": "得知 {wanted} 後",
        "together": "步驟 {number} 會同時詢問這些服務，並再次詢問 {others}，以取得文章副本的連結。",
        "own": "僅限它自己的 DOI",
        "once_own": "得知它自己的 DOI 後",
        "only_with": "需設定 {needs}。",
        "step_off": "設定 `{name}=false` 會略過這一步。",
        "last": "讀取前一步找到的最佳連結",
        "extended": "設定 `extended_sources=true` 時，即使已取得全文，也會執行最後兩步。",
        "maintainer_title": "維護者資訊",
        "maintainer_intro": "請求頻率讀自各 client 自己的常數；採用其他頻率的請求會另外列出。`pubmed`、`ncbi_citation_matcher`、"
        "`ncbi_citation_exporter`、`ncbi_pmc` 與 `ncbi_extended` 共用同一額度；其他 client 各自計算，因此同一主機的頻率會累加。每週檢查是 "
        "`.github/workflows/provider-contracts.yml` 執行的 live test；沒有檢查的服務需要合約，或位址只有維運者知道；"
        "需要聯絡信箱的檢查，在 repository 設定 Actions variable `NCBI_EMAIL` 之前會略過。"
        "`PUBMED_SEARCH_DISABLED_SOURCES` 使用檢索鍵：`unified_search` 會略過這些來源，但 shell 指令、全文與其他查詢"
        "仍會詢問該服務。",
        "varies": "不固定",
        "switch_on": "{name}（預設開啟）",
        "switch_off": "{name}（預設關閉）",
        "required": "{names}（必要）",
        "pace_none": "無固定間隔",
        "pace_many": "每秒 {number} 次",
        "pace_few": "每 {number} 秒 1 次",
        "pace_key": "；有金鑰時{pace}",
        "pace_other": "；{covers}：{pace}",
        "check_needs": "{check}（需要 {names}）",
        "none": "-",
        "more": "[資料來源契約](../architecture/SOURCE_CONTRACTS.md)說明權利、來源與可以向讀者承諾的內容。新增服務請依"
        "[開發者指南](../development/DEVELOPER_GUIDE.zh-TW.md#新增-source-connector)進行。",
    },
}


def _table(head: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> list[str]:
    return [
        "| " + " | ".join(head) + " |",
        "| " + " | ".join("---" for _ in head) + " |",
        *("| " + " | ".join(row) + " |" for row in rows),
    ]


class Page:
    """One language edition."""

    def __init__(self, language: str) -> None:
        self.language = language
        self.second = language == "zh"

    def _say(self, text: str, /, **values: object) -> str:
        return TEXTS[self.language][text].format(**values)

    def _name(self, service: ExternalService) -> str:
        label = self._label(service)
        return f"[{label}]({service.api_docs})" if service.api_docs else label

    def _label(self, service: ExternalService) -> str:
        return (self.second and service.label_zh) or service.label

    def _any_of(self, names: tuple[str, ...]) -> str:
        return self._say("or").join(f"`{name}`" for name in names)

    def _needs(self, service: ExternalService) -> str:
        required = [f"`{name}`" for name in off_by_default(service)]
        required += [self._any_of(credential.names) for credential in service.credentials if credential.required]
        if required:
            return self._say("contract" if service.licensed else "needs", names=", ".join(required))
        optional = [self._any_of(credential.names) for credential in service.credentials]
        return self._say("optional", names=", ".join(optional)) if optional else self._say("nothing")

    def _pace(self, service: ExternalService) -> str:
        def words(seconds: float | None) -> str:
            if not seconds:
                return self._say("pace_none")
            if seconds > 1:
                return self._say("pace_few", number=f"{seconds:g}")
            return self._say("pace_many", number=f"{1 / seconds:.2g}")

        plain, faster = seconds_between_requests(service), seconds_between_requests(service, with_key=True)
        text = words(plain) + (self._say("pace_key", pace=words(faster)) if faster != plain else "")
        for other in service.other_paces:
            covers = other.covers_zh if self.second else other.covers
            text += self._say("pace_other", covers=covers, pace=words(other_seconds(other.constant)))
        return text

    def _settings(self, service: ExternalService) -> str:
        off = off_by_default(service)
        switches = [
            self._say("switch_off" if name in off else "switch_on", name=f"`{name}`")
            for name in (*service.switches, *step_switches(service))
        ]
        credentials = [
            self._say("required", names=self._any_of(credential.names))
            if credential.required
            else self._any_of(credential.names)
            for credential in service.credentials
        ]
        return ", ".join([*switches, *credentials]) or self._say("none")

    def _does(self, service: ExternalService) -> str:
        return service.does_zh if self.second else service.does

    def search(self) -> list[str]:
        shown = [service for service in EXTERNAL_SERVICES if set(service.roles) - {"fulltext", "institutional"}]
        rows = [
            (
                self._name(service),
                ("、" if self.second else ", ").join(ROLES[role][self.second] for role in service.roles),
                self._does(service),
                self._needs(service),
            )
            for service in shown
        ]
        return [
            "## " + self._say("search_title"),
            "",
            self._say("search_intro"),
            "",
            *_table(HEADS[self.language]["search"], rows),
        ]

    def _check(self, service: ExternalService) -> str:
        name = service.live_check.partition("::")[2]
        if not name:
            return self._say("none")
        needs = [self._any_of(credential.names) for credential in service.credentials if credential.required]
        return self._say("check_needs", check=f"`{name}`", names=", ".join(needs)) if needs else f"`{name}`"

    def _asked(self, step: RouteStep, start: Identifier) -> str:
        if step.own_dois:
            return self._say("own" if start == "doi" else "once_own")
        if start in step.asked_with:
            return self._say("yes")
        if step.key == "article_ids":
            return self._say("no")
        return self._say("once", wanted=" / ".join(name.upper() for name in step.asked_with))

    def fulltext(self) -> list[str]:
        rows: list[tuple[str, ...]] = []
        number, asked, again = 0, set[str](), list[str]()
        together = 0
        previous: RouteStep | None = None
        for step in fulltext_route():
            if not (step.together and previous and previous.together):
                number += 1
            previous = step
            together = number if step.together else together
            services = [BY_KEY[key] for key in step.services]
            if step.together:
                again += [self._label(service) for service in services if service.key in asked]
                services = [service for service in services if service.key not in asked]
            for service in services:
                gives = self._does(service)
                if step.key == "article_ids":
                    gives = self._say("article_ids")
                elif step.key == "pdf_retrieval_fallback" and service.key in asked:
                    gives = self._say("last")
                elif not on_by_default(service):
                    gives += self._say("only_with", needs=self._needs(service))
                if step.key in STEP_SWITCHES:
                    gives += self._say("step_off", name=STEP_SWITCHES[step.key])
                numbers = [self._asked(step, start) for start in ("pmcid", "pmid", "doi")]
                rows.append((str(number), self._name(service), *numbers, gives))
            asked |= set(step.services)
        repeated = ("、" if self.second else ", ").join(dict.fromkeys(again))
        return [
            "## " + self._say("fulltext_title"),
            "",
            self._say("fulltext_intro"),
            "",
            *_table(HEADS[self.language]["fulltext"], rows),
            "",
            self._say("together", number=together, others=repeated) + self._say("extended"),
        ]

    def maintainers(self) -> list[str]:
        def code(names: tuple[str, ...], empty: str) -> str:
            return ", ".join(f"`{name}`" for name in names) or self._say(empty)

        rows = [
            (
                f"`{service.key}`",
                code(service.hosts, "varies"),
                self._settings(service),
                self._pace(service),
                code(service.search_keys, "none"),
                self._check(service),
                code(service.modules, "none"),
            )
            for service in EXTERNAL_SERVICES
        ]
        head = HEADS[self.language]["maintainer"]
        return ["## " + self._say("maintainer_title"), "", self._say("maintainer_intro"), "", *_table(head, rows)]

    def render(self) -> str:
        ready = sum(map(on_by_default, EXTERNAL_SERVICES))
        lines = [
            f"<!-- Generated from {SOURCE} by scripts/build_external_services.py -->",
            "",
            "# " + self._say("title"),
            "",
            self._say("other"),
            "",
            self._say("intro", count=len(EXTERNAL_SERVICES), ready=ready),
            "",
            *self.search(),
            "",
            *self.fulltext(),
            "",
            *self.maintainers(),
            "",
            self._say("more"),
            "",
        ]
        return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="compare only, and fail when a page is out of date")
    check = parser.parse_args().check
    stale = []
    for language, path in PAGES.items():
        text = Page(language).render()
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            continue
        stale.append(str(path.relative_to(ROOT)))
        if not check:
            path.write_text(text, encoding="utf-8", newline="\n")
    if check and stale:
        print(
            f"Out of date: {', '.join(stale)}. Run: uv run python scripts/build_external_services.py", file=sys.stderr
        )
        return 1
    print("External service pages: " + ("up to date" if not stale else f"wrote {', '.join(stale)}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
