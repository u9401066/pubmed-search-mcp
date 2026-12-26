"""Registration numbers of clinical trial registries: recognise one, spell it one way, say where its record is.

Design:
    A trial of the WHO network has a number of its registry. Only
    ClinicalTrials.gov is read here; for the others a number still finds the
    papers that carry it in PubMed, and :func:`trial_address` gives the page of
    the record. That is the registry's own page where its address follows from
    the number, and the WHO's copy (ICTRP) where it does not.

    There is one reading rule: digits of a registry's length belong to the
    registry named nearest before them, by acronym, full name or web address, at
    most :data:`_GAP_LENGTH` signs away. A shape that only one registry has needs
    no name; numbers of a few digits need theirs right beside them. The digits
    identify the trial, whatever else is written with them
    (:attr:`TrialNumber.key`). A search has to look for the words PubMed cut the
    text into (:func:`spellings`), so digits joined to letters are read only where
    these are searched too. What a search finds counts only when the same rule
    reads the number there; :func:`has_digits_only` tells the rest.

    The Dutch register gave the same digits twice, after NTR and after NL, and its
    papers often give only the digits. What stands around these says which letters
    they have (:func:`_with_dutch_letters`); where it does not, they are not read.

Maintenance:
    The addresses were opened on 2026-12-25 with numbers taken from PubMed,
    except jRCT, whose site was closed, and ISRCTN, ANZCTR and the EU register,
    which refuse programs. A new registry is one entry in ``_REGISTRIES``.

    What authors put around a number, and the forms PubMed can find, were read
    from the databank lists and abstracts of 21,457 records, and for the Dutch
    register from all 4,166 that name it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

CLINICAL_TRIALS_GOV = "ClinicalTrials.gov"
_BRAZIL = "ReBEC"
_DUTCH = "Dutch trial register"
_JAPAN = "jRCT"
_JPRN = "JPRN-"
_WHO = "https://trialsearch.who.int/Trial2.aspx?TrialID="

#: Words and signs between the name and the digits, the shortest that fits.
_GAP_LENGTH = 60
#: For numbers so short that only what stands right beside the name belongs to it.
_BESIDE = r"(?:[\W_]{0,3}(?:number|no|nr|id)){0,2}[\W_]{0,3}"
#: Lists of other things, whose numbers have as many digits.
_OTHER_LISTS = (r"Clinical\W?Trials?\W?gov", "ITMCTR", "LBCTR", "INPLASY", "PROSPERO", "PMID", "recptno")


@dataclass(frozen=True)
class _Registry:
    """One registry.

    Attributes:
        names: What authors write right before the digits. Each is read and searched joined to them.
        digits: The number, as a pattern.
        spelled: The usual spelling of a match.
        address: The page of a record.
        called: Its full name and web address, as a pattern.
        alone: A shape no other number has, as a pattern; it needs no name of the registry.
        who: The WHO's prefix for its numbers.
        glued: Other letters that authors join to the digits, so that PubMed holds one word.
        beside: Whether the name has to stand right beside the number.
    """

    name: str
    names: tuple[str, ...]
    digits: str
    spelled: Callable[[re.Match[str]], str]
    address: Callable[[str], str]
    called: str = ""
    alone: str = ""
    who: str = ""
    glued: tuple[str, ...] = ()
    beside: bool = False

    @property
    def joined(self) -> tuple[str, ...]:
        """Letters that PubMed may hold in one word with the digits."""
        if self.name == CLINICAL_TRIALS_GOV:
            return self.names
        return tuple(dict.fromkeys((*self.names, "ID", *(f"{name}ID" for name in self.names), *self.glued)))

    def pattern(self, stop: str) -> str:
        """The name, up to :data:`_GAP_LENGTH` signs without a digit or *stop*, and the digits."""
        acronym = "|".join(self.names)
        if self.beside:
            return rf"(?:{acronym}){_BESIDE}{self.digits}"
        # Digits joined to other letters are another number, such as UMIN's receipt number R000014000.
        apart = "|".join(("(?<![A-Za-z])", *(rf"(?<={letters})" for letters in self.joined)))
        ways = [
            rf"(?:{acronym})[\W_]{{0,4}}",
            rf"(?<![A-Za-z])(?:{acronym}{f'|{self.called}' if self.called else ''})"
            rf"(?:(?!{stop})\D){{0,{_GAP_LENGTH}}}?(?:{apart})",
        ]
        if self.alone:
            ways.append(rf"(?={self.alone})")
        country = r"(?:JPRN\W?)?" if self.who == _JPRN else ""
        return rf"{country}(?:{'|'.join(ways)}){self.digits}"


def _who(prefix: str = "") -> Callable[[str], str]:
    return lambda number: f"{_WHO}{quote(prefix + number, safe='/')}"


def _spelled(prefix: str) -> Callable[[re.Match[str]], str]:
    return lambda match: prefix + match[1].upper()


def _japanese(match: re.Match[str]) -> str:
    if match["ten"]:
        return f"jRCT{match['ten']}"
    # Without a letter it is the "s", which 935 of 942 numbers in PubMed have that have a letter and this third digit.
    return f"jRCT{(match['letter'] or 's').lower()}{match['nine']}"


def _eu_address(number: str) -> str:
    if _is_ctis(number):
        return f"https://euclinicaltrials.eu/ctis-public/view/{number}"
    return f"https://www.clinicaltrialsregister.eu/ctr-search/search?query=eudract_number:{number}"


def _is_ctis(number: str) -> bool:
    """Numbers under the EU regulation have a 5 where the older EudraCT numbers have a 0."""
    return re.match(r"\d{4}-5\d{5}-\d{2}", number) is not None


def _eu_number(match: re.Match[str]) -> str:
    # The last two digits count resubmissions; many papers leave out those of the first submission.
    return f"{match[1]}{match[2] or '-00'}" if _is_ctis(match[1]) else match[1]


def _dutch_address(number: str) -> str:
    site = "https://onderzoekmetmensen.nl/en/"
    omon = number.removeprefix("NL-OMON")
    return f"{site}trial/{omon}" if omon != number else f"{site}search?trial_id={number}"


#: The country of an EudraCT record in the WHO's form of the number.
_COUNTRY = r"(?:-[A-Z]{2}\b|-Outside-EU/EEA)"

_REGISTRY = r"Clinical\W?Trials?\W?Regist(?:ry|er)"
_REGISTRIES = (
    _Registry(
        CLINICAL_TRIALS_GOV,
        ("NCT",),
        r"(\d{8})",
        _spelled("NCT"),
        lambda number: f"https://clinicaltrials.gov/study/{number}",
        # Sponsors' own numbers follow the address too; the registry's still start with 0.
        called=r"Clinical\W?Trials?\W?gov(?=\D{1,60}0)",
    ),
    _Registry(
        _JAPAN,
        ("jRCT",),
        r"(?:s?(?P<ten>[12]\d{9})|(?:(?P<letter>[a-cs])[\W_]{0,3}|(?=\d{2}[12]))(?P<nine>\d{9}))",
        _japanese,
        lambda number: f"https://jrct.mhlw.go.jp/en-latest-detail/{number}",
        who=_JPRN,
        glued=("jRCTs",),
    ),
    _Registry(
        "UMIN-CTR",
        ("UMIN",),
        r"(C?\d{9})",  # the first 450 or so have the C, also in the WHO's copy
        _spelled("UMIN"),
        lambda number: _who(_JPRN)(number.replace("UMINC", "C")),
        called=r"Medical\W?Information\W?Network",
        alone=r"(?<![A-Za-z0-9])C000000\d{3}(?!\d)",
        who=_JPRN,
        glued=("UMINC", "CTR", "CTRC", "C"),
    ),
    _Registry(
        "JapicCTI",
        ("JapicCTI",),
        r"(\d{6})",
        _spelled("JapicCTI-"),
        _who(_JPRN),
        called="Japic",
        who=_JPRN,
    ),
    _Registry(
        "ISRCTN",
        ("ISRCTN",),
        r"(\d{8})",
        _spelled("ISRCTN"),
        lambda number: f"https://www.isrctn.com/{number}",
        called=r"Current\W?Controlled\W?Trials|Controlled-?Trials\.com",
    ),
    _Registry(
        "ANZCTR",
        ("ACTRN", "ANZCTRN", "ANZCTR"),
        # Until 2007 a 0 stood before the number, or an O; "p" is on numbers given before the record was public.
        r"(?:[0O](?=126))?(\d{14})p?",
        _spelled("ACTRN"),
        lambda number: f"https://www.anzctr.org.au/{number}.aspx",
        alone=r"(?<!\d)0?126\d{11}",
        glued=("CTRN", "N"),
    ),
    _Registry(
        "ChiCTR",
        ("ChiCTR",),
        # Fewer than ten digits that start with 20 are of the drug agency's registry (CTR20233940).
        r"(?:([A-Z]{2,5})-)?((?!20\d{6,7}(?!\d))\d{8,10})",
        lambda match: f"ChiCTR-{match[1].upper()}-{match[2]}" if match[1] else f"ChiCTR{match[2]}",
        _who(),
        called=rf"Chinese\W?{_REGISTRY}",
        glued=("CTR",),
    ),
    _Registry(
        "CTRI",
        ("CTRI",),
        # The number after "REF/" is that of the application.
        r"(?<!REF.)(?<!REF..)(\d{4})[/.\s-]{1,3}(\d{1,3})[/.\s-]{1,3}(\d{6})",
        lambda match: f"CTRI/{match[1]}/{match[2]:0>2}/{match[3]}",
        _who(),
        called=rf"{_REGISTRY}\W{{0,3}}(?:of\W)?India",
        alone=r"(?<![\w/.-])20\d\d/(?:0\d|1[0-2])/\d{6}",
    ),
    _Registry(
        "EU trial registers",
        ("EUCTR", "CTIS", "EudraCT", "Eudra-CT", "Eudra CT", "EU-CT", "EU CT", "EUCT", "EU"),
        rf"((?:19|20)\d{{2}}-\d{{6}}-\d{{2}})(-\d{{2}})?{_COUNTRY}?",
        _eu_number,
        _eu_address,
        alone=r"(?<![0-9-])\d{4}-\d{6}-",
        who="EUCTR",
    ),
    _Registry(
        "DRKS",
        ("DRKS",),
        r"(\d{8})",
        _spelled("DRKS"),
        lambda number: f"https://drks.de/search/en/trial/{number}",
        called=rf"German\W?{_REGISTRY}",
    ),
    _Registry(
        "IRCT",
        ("IRCT",),
        r"(\d{6,14})[\s/-]?N\s?(\d{1,3})",
        lambda match: f"IRCT{match[1]}N{match[2]}",
        _who(),
        alone=r"(?<!\d)(?:13|20)\d{10,12}\s?N\s?\d",
    ),
    _Registry(
        "PACTR",
        ("PACTR", "ATMR"),  # its name until 2010
        r"(\d{15,16})",
        _spelled("PACTR"),
        _who(),
        called=rf"Pan\W?African\W?{_REGISTRY}",
    ),
    _Registry("TCTR", ("TCTR",), r"(\d{11})", _spelled("TCTR"), _who(), called=rf"Thai\W?{_REGISTRY}"),
    _Registry("CRiS", ("KCT",), r"(\d{7})", _spelled("KCT"), _who()),
    _Registry(
        "SLCTR",
        ("SLCTR",),
        r"(\d{4})[/-](\d{3})",
        lambda match: f"SLCTR/{match[1]}/{match[2]}",
        lambda number: f"https://slctr.lk/trials/{number.lower().replace('/', '-')}",
    ),
    _Registry(
        _BRAZIL,
        ("RBR",),
        r"((?=[a-z]*\d)(?:(?<=RBR-)[a-z]|\d)[0-9a-z]{5,7})(?![0-9a-z])",
        lambda match: f"RBR-{match[1].lower()}",
        lambda number: f"https://ensaiosclinicos.gov.br/rg/{number}",
        beside=True,
    ),
    _Registry(
        _DUTCH,
        (r"(?<![A-Za-z0-9.])(NL-?OMON|NTR|NL)",),
        r"(\d{1,6})(?![.-]?\d)",
        lambda match: f"{'NL-OMON' if 'OMON' in match[1].upper() else match[1].upper()}{match[2]}",
        _dutch_address,
        beside=True,
    ),
)
#: Digits belong to the name nearest before them.
_NAMES = [name for registry in _REGISTRIES if not registry.beside for name in (*registry.names, registry.called)]
_STOP = rf"(?<![A-Za-z])(?:{'|'.join(filter(None, (*_NAMES, *_OTHER_LISTS)))})s?(?![A-Za-z])"
_PATTERNS = [(registry, registry.pattern(_STOP)) for registry in _REGISTRIES]
_IN_TEXT = [(registry, re.compile(rf"{pattern}(?!\d)", re.IGNORECASE)) for registry, pattern in _PATTERNS]
#: A number alone, also with its registry named twice ("EudraCT ID: EUCTR2020-...").
_ONE = [
    (registry, re.compile(rf"(?:(?:{'|'.join(registry.names)})\D{{1,{_GAP_LENGTH}}})?{pattern}", re.IGNORECASE))
    if not registry.beside
    else (registry, re.compile(pattern, re.IGNORECASE))
    for registry, pattern in _PATTERNS
]
#: Also a coronavirus (NL63), an HIV strain (NL4-3), receptors (NTR1), a pedometer (NL-1000) and postal codes.
_AMBIGUOUS = re.compile(r"NTR\d{1,3}|NL\d+")
#: How near a word about registration has to be to such a number; "the X trial (NL8740)" shows one too.
_NEAR = 80
_REGISTERED = re.compile(
    r"regist(?:er|ry|ries|ration)\b|\bregistered\b(?!\s+by\b)|\bidentifier\b|trialsearch|EudraCT|EUCTR|\bNTR\W?\d{4}\b",
    re.IGNORECASE,
)
_OF_TRIAL = re.compile(r"(?:\btrial|\bNTR)(?:\W{0,3}|ID=)$", re.IGNORECASE)
#: File number of the Dutch ethics committees, which some papers give in place of a registration.
_DUTCH_FILE = re.compile(r"NL\s?\d{4,5}\.\d{3}\.\d{2}", re.IGNORECASE)
_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-"))
#: "NCT01 680 848", "NCT0 2,092,090" and "NCT006 14445", in about one of 3,000 abstracts that have such a number.
_BREAK = r"[\s\u200b,.-]"
_PIECE = 3
_BROKEN_NCT = re.compile(rf"(?<![A-Za-z])(NCT)[\W_]{{0,3}}(0(?:{_BREAK}{{0,2}}\d){{7}})(?!\d)", re.IGNORECASE)


_DUTCH_NAME = (
    r"(?:(?:Dutch|Netherlands|Nederlandse?)\W{1,3}(?:National\W{1,3})?Trials?\W{1,3}Regist(?:er|ry)"
    r"|trial\W?register\.nl(?:/\S{0,60}(?=\s))?)"
)
_DUTCH_WORDS = (
    r"(?:[\W_]{0,4}(?:NTR|number|no|nr|id|identifier|registration|registered|reference|ref|trial|study|code|under|und|with"
    rf"|the|https?|www|{_DUTCH_NAME})(?![A-Za-z])){{0,6}}[\W_]{{0,4}}"
)
#: "TC" is what the register's first site called a number in its addresses, "rctview.asp?TC=2018".
_DUTCH_TC = re.compile(
    rf"((?:\bNTR|{_DUTCH_NAME})[^\n]{{0,40}}?(?:(?<![A-Za-z])|(?<=NTR))TC[\W_]{{0,4}})(\d{{1,4}})(?!\d)", re.IGNORECASE
)
#: Its second site, from 2019, and the one that replaced it have the later letters.
_DUTCH_PAGE = re.compile(r"((?:trial\W?register|onderzoekmetmensen)\.nl/\S{0,4}trial/)(\d{1,6})(?!\d)", re.IGNORECASE)
_DUTCH_BARE = re.compile(rf"({_DUTCH_NAME}{_DUTCH_WORDS})(?<!\d)(\d{{3,4}})(?![.-]?\d)", re.IGNORECASE)
#: Of 27 papers with bare digits whose trial another paper names, those up to here were NTR and the two above NL.
_LAST_BARE_NTR = 7600
#: Numbers of the last site have five digits. Below three, a number near the register's name is a day of a date.
_OMON_DIGITS, _BARE_DIGITS = 5, 3
_YEAR = re.compile(r"(?:19[89]|20[0-3])\d")
_SAYS_NUMBER = re.compile(r"(?:\b(?:number|no|nr|id|identifier|code)\b|#)[\W_]*$", re.IGNORECASE)


def _joined(text: str) -> str:
    """*text* with the digits of each ClinicalTrials.gov number in one piece."""

    def join(match: re.Match[str]) -> str:
        parts = re.findall(r"\d+", match[2])
        # A mistyped number and what follows it, "NCT0264 2019" or "NCT0264867, 3 May", are no such number.
        broken = len(parts) > 1 and len(parts[0]) <= _PIECE <= len(parts[-1])
        return f"{match[1]}{''.join(parts)}" if broken else match[0]

    return _BROKEN_NCT.sub(join, text)


def _with_dutch_letters(text: str) -> str:
    """*text* with NTR, NL or NL-OMON put before the digits of the Dutch register that lack them."""

    def on_page(match: re.Match[str]) -> str:
        return f"{match[1]} {'NL-OMON' if len(match[2]) >= _OMON_DIGITS else 'NL'}{match[2]}"

    text = _DUTCH_PAGE.sub(on_page, _DUTCH_TC.sub(r"\1 NTR\2", text))

    def bare(match: re.Match[str]) -> str:
        date = _YEAR.fullmatch(match[2]) and not _SAYS_NUMBER.search(match[1])
        if date or int(match[2]) > _LAST_BARE_NTR or f" NL{match[2]}" in text:
            return match[0]
        return f"{match[1]} NTR{match[2]}"

    return _DUTCH_BARE.sub(bare, text)


@dataclass(frozen=True)
class TrialNumber:
    """A registration number in its usual spelling, and the registry it belongs to.

    Two are equal when their *key* is: the digits, however they were written.
    """

    value: str = field(compare=False)
    registry: str
    key: str = field(init=False)

    def __post_init__(self) -> None:
        # Brazilian numbers have letters, and the Dutch register gave the same digits twice, after NTR and after NL.
        whole = self.registry in {_BRAZIL, _DUTCH}
        object.__setattr__(self, "key", self.value if whole else re.sub(r"\D", "", self.value))


def parse_trial_number(text: str) -> TrialNumber | None:
    """The number *text* is, in any case and with what authors put around the digits; ``None`` for anything else."""
    given = _joined(text.strip().translate(_DASHES))
    for registry, pattern in _ONE:
        if match := pattern.fullmatch(given):
            return TrialNumber(registry.spelled(match), registry.name)
    return None


def trial_numbers(text: str, *, listed: bool = False) -> set[TrialNumber]:
    """Every registration number in *text*.

    A number that is also the name of other things (:func:`is_ambiguous`) counts only near a word about
    registration, or when the text is a list of registrations, such as PubMed's (*listed*).
    """
    text = _with_dutch_letters(_joined(text.translate(_DASHES)))
    found = set()
    for registry, pattern in _IN_TEXT:
        for match in pattern.finditer(text):
            number = TrialNumber(registry.spelled(match), registry.name)
            if listed or not is_ambiguous(number.value) or _shown_as_registration(text, match):
                found.add(number)
    return found


def record_numbers(article: Mapping[str, Any]) -> tuple[set[TrialNumber], set[TrialNumber]]:
    """Registration numbers in the databank list of a PubMed record, and in its title and abstract."""
    text = f"{article.get('title') or ''}\n{article.get('abstract') or ''}"
    entries = (trial_numbers(entry, listed=True) for entry in article.get("databank_entries") or ())
    return set().union(*entries), trial_numbers(text)


def has_digits_only(number: TrialNumber, text: str) -> bool:
    """Whether *text* has the digits of *number* as a word of their own that no registry's name explains.

    Those of a Dutch number are any number, so they have to follow the register's name, which leaves open whether
    NTR or NL is meant.
    """
    if number.registry == _DUTCH:
        digits = re.sub(r"\D", "", number.value)
        named = rf"{_DUTCH_NAME}[^\n]{{0,60}}?(?<![\w/.-]){digits}(?![\w-]|\.\d)"
        if len(digits) < _BARE_DIGITS or _YEAR.fullmatch(digits) or re.search(named, text, re.IGNORECASE) is None:
            return False
        return number not in trial_numbers(text)
    if re.search(rf"(?<![\w/.-]){number.key}(?!\w)", text) is None:
        return False
    return number.key not in {found.key for found in trial_numbers(text)}


def _shown_as_registration(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - _NEAR) : match.start()]
    after = text[match.end() : match.end() + _NEAR]
    return any(map(_REGISTERED.search, (before, after))) or _OF_TRIAL.search(before) is not None


def is_ambiguous(number: str) -> bool:
    """Whether *number* is also the name of other things, so that it needs a sign that a registration is meant."""
    return _AMBIGUOUS.fullmatch(number) is not None


def registrations(numbers: Iterable[TrialNumber], registry: str) -> int:
    """How many trials the *numbers* of one registry are; a Dutch trial has one that starts with NTR and one with NL."""
    named = [number.value for number in numbers if number.registry == registry]
    if registry != _DUTCH:
        return len(named)
    return max(Counter(value.rstrip("0123456789") for value in named).values(), default=0)


def not_a_registration(text: str) -> str:
    """Why *text*, which looks like a registration number, is none; empty when there is nothing to say."""
    if _DUTCH_FILE.fullmatch(text.strip()):
        return (
            "it is a file number of the Dutch ethics committees (CCMO); the register's numbers are NL or NTR and digits"
        )
    return ""


@dataclass(frozen=True)
class Spelling:
    """One form in which a PubMed record may hold a registration number.

    Attributes:
        text: What to search for; ``*`` stands for the rest of a word.
        loose: It may be something else, such as digits without their registry. It is searched in databank list,
            title and abstract, and counts only where :func:`trial_numbers` reads the number.
        within: How many words may stand between those of *text*, in any order. PubMed's index of phrases lacks
            most of them.
    """

    text: str
    loose: bool = False
    within: int | None = None


def spellings(number: str) -> tuple[Spelling, ...]:
    """The forms of *number* in PubMed records, which are searched as whole words: one does not find the others.

    "UMIN ID: 000009992" is found by the digits alone, "UMIN000009992" and "UMIN-ID000009992" are not.
    """
    registry, match = next((registry, match) for registry, pattern in _ONE if (match := pattern.fullmatch(number)))
    if registry.who == "EUCTR":
        short = number.rpartition("-")[0] if _is_ctis(number) else number
        # The WHO's form ends with a country, and PubMed keeps all of it as one word.
        prefixes = ("EUCTR", "CTIS" if _is_ctis(number) else "EudraCT")
        joined = [*dict.fromkeys((number, short)), *(f"{prefix}{short}*" for prefix in prefixes)]
        apart = (Spelling(f"{prefix} {short}", loose=True) for prefix in prefixes)
        return (*map(Spelling, joined), *apart, Spelling(short, loose=True, within=0))
    if registry.name == CLINICAL_TRIALS_GOV:
        # By far the most, so with few forms: a search for the joined one finds a hyphen too.
        return Spelling(number), Spelling(match[1], loose=True), Spelling(f"NCT {match[1]}", loose=True)
    if registry.name == "IRCT":
        # The N and what follows may be a word of its own.
        return (
            Spelling(number),
            *(Spelling(form, loose=True) for form in (f"IRCT{match[1]}*", f"{match[1]}*", number[1:])),
        )
    # Only Brazilian numbers may start with a letter.
    prefix = "RBR-" if registry.name == _BRAZIL else re.split(r"\d", number, maxsplit=1)[0]
    letters, digits = prefix.rstrip("-/"), number.removeprefix(prefix)
    if "/" in digits:
        return Spelling(number), Spelling(digits, loose=True, within=0)
    joined = [number, f"{letters}{digits}", f"{letters}-{digits}"]
    if registry.name == _DUTCH:
        return (*map(Spelling, dict.fromkeys(joined)), *_dutch_spellings(letters, digits))
    if registry.who:
        joined.append(f"{registry.who}{number}")
    glued = ("", *registry.joined)
    if registry.name == _JAPAN:
        glued = (*glued, letters, letters.removeprefix(_JAPAN))
    if registry.name == "ANZCTR":
        # The "p" is a letter of the same word; a wildcard for it makes PubMed too slow.
        joined += [f"{start}{digits}{end}" for end in ("", "p") for start in registry.names]
        joined += [f"ACTRN{zero}{digits}" for zero in "0O"]
        glued = (*glued, "0")
    # The databank list is searched by whole entries, some with a blank.
    others = dict.fromkeys((f"{letters} {digits}", *(f"{start}{digits}" for start in glued)))
    return (
        *map(Spelling, dict.fromkeys(joined)),
        *(Spelling(form, loose=True) for form in others if form not in joined),
    )


def _dutch_spellings(letters: str, digits: str) -> tuple[Spelling, ...]:
    """The digits near the letters or the name of the register; alone they are any number."""
    near = [f"{letters} {digits}"]
    if letters == "NTR":
        near.append(f"TC {digits}")
    if len(digits) >= _BARE_DIGITS:
        names = ("dutch", "netherlands", "nederlands")
        near += [f"{name} {register} {digits}" for name in names for register in ("register", "registry")]
    near += [f"trialregister {digits}", *([f"onderzoekmetmensen {digits}"] if "OMON" in letters else [])]
    whole = [f"{letters} {digits}"]  # an entry of the databank list
    if letters == "NTR":
        whole += [f"TC {digits}", f"TC{digits}", f"NTRTC{digits}"]
    return (
        *(Spelling(form, loose=True, within=0 if form.startswith("TC") else 5) for form in near),
        *(Spelling(form, loose=True) for form in whole),
    )


def trial_address(number: str) -> str:
    """The page of the registration *number*, in its usual spelling; the WHO's copy where only that has one."""
    for registry, pattern in _ONE:
        if pattern.fullmatch(number):
            return registry.address(number)
    raise ValueError(number)


__all__ = [
    "CLINICAL_TRIALS_GOV",
    "Spelling",
    "TrialNumber",
    "has_digits_only",
    "is_ambiguous",
    "not_a_registration",
    "parse_trial_number",
    "record_numbers",
    "registrations",
    "spellings",
    "trial_address",
    "trial_numbers",
]
