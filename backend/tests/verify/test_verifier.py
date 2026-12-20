"""The verifier (DESIGN §13): Gates A, B and C, and the loop's retry-once-then-hand-off policy."""

from __future__ import annotations

from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from inforce.agent.loop import ANSWERED, HANDED_OFF, AsOfTask, Budget, Run
from inforce.agent.runlog import RunLog
from inforce.agent.tools import HandOff
from inforce.llm.cassette import Mode
from inforce.llm.gateway import Gateway
from inforce.llm.types import Json, QuotaExceeded
from inforce.store.base import MemoryStore
from inforce.tools.read import ReadContext
from inforce.verify.numbers import missing, quantities
from inforce.verify.verifier import AT_ONCE, Label, Source, Verifier, claims, quoted
from tests import real_corpus
from tests.agent.test_loop import ANSWER, _fetch_top, _search, _submit
from tests.llm.fakes import ScriptedAdapter, provider, reply, tool_outputs

AS_OF = date(2024, 6, 3)
D1 = (
    "Each individual, if any, who, directly or indirectly, through any contract, arrangement, "
    "understanding, relationship or otherwise, owns 25 percent or more of the equity interests of "
    "a legal entity customer; and"
)
SOURCE = Source("31 CFR 1010.230(d)(1)", D1)


@cache
def context() -> ReadContext:
    return real_corpus.context()


def verdict(label: str, quote: str = "", reason: str = "r") -> Json:
    return reply(("verdict", {"label": label, "quote": quote, "reason": reason}))


# -- Gate B ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("more than $10,000", {("usd", "10000")}),
        ("$1.5 million", {("usd", "1500000")}),
        ("within fifteen (15) days", {("days", "15")}),
        ("within 30 calendar days", {("days", "30")}),
        ("for five years", {("years", "5")}),
        ("25 percent or more", {("percent", "25")}),
        ("25% or more", {("percent", "25")}),
        ("no later than January 1, 2025", {("date", "2025-01-01")}),
        ("on 2025-03-26", {("date", "2025-03-26")}),
        ("§ 1010.380(a)(1)(ii) and 31 CFR 1010.311", set()),  # references, not quantities
        ("a bank may file", set()),  # "may" is not a month
        ("February 30, 2024", set()),  # not a date
        ("assessed on or after 1/24/2022", {("date", "2022-01-24")}),  # month first
        ("13/1/2022 or 1/2", set()),  # no month 13; no year
    ],
)
def test_quantities_are_normalised(text: str, expected: set[tuple[str, str]]) -> None:
    assert quantities(text) == expected


def test_a_table_amount_without_a_dollar_sign_counts_as_stated() -> None:
    table = "31 U.S.C. 5330(e) Civil Penalty for Failure to Register 5,000 9,250"
    assert missing("The maximum penalty is $9,250.", [table]) == []
    assert missing("The maximum penalty is $9,520.", [table]) == [("usd", "9520")]
    assert missing("It is $1,010.", ["See section 1010.380."]) == [("usd", "1010")]  # no commas


def test_a_date_a_table_heading_prints_as_digits_counts_as_stated() -> None:
    """The § 1010.821 tables head their last column "... on or after 1/24/2022"; Gate B rejected a
    correct "on or after January 24, 2022" (pair-penalty-nonwillful-2023; 2026-12-20)."""
    heading = "Maximum penalty amounts for penalties assessed on or after 1/24/2022 10,000 14,489"
    assert missing("$14,489 for penalties assessed on or after January 24, 2022.", [heading]) == []
    assert missing("On or after January 25, 2022.", [heading]) == [("date", "2022-01-25")]


def test_gate_b_finds_what_no_source_states() -> None:
    sources = ["more than $10,000 ... within fifteen (15) days ... five years"]
    assert missing("Over $10,000 within 15 days, kept for 5 years.", sources) == []
    assert missing("Over $15,000 within 15 days.", sources) == [("usd", "15000")]
    assert missing("Within 30 days.", sources) == [("days", "30")]


# -- claims ---------------------------------------------------------------------------------------


def test_an_answer_splits_into_claims_without_breaking_abbreviations() -> None:
    answer = (
        "A U.S. bank must file within 15 days. It keeps a copy for five years (see 31 C.F.R. "
        "1010.306). The threshold is $10,000."
    )
    assert claims(answer) == [
        "A U.S. bank must file within 15 days.",
        "It keeps a copy for five years (see 31 C.F.R. 1010.306).",
        "The threshold is $10,000.",
    ]
    assert claims("One claim without a full stop") == ["One claim without a full stop"]


def test_a_bare_yes_or_no_is_part_of_the_claim_that_follows() -> None:
    assert claims("Yes. FinCEN may disclose it to a Federal agency. No other use.") == [
        "Yes. FinCEN may disclose it to a Federal agency.", "No other use.",
    ]  # fmt: skip
    assert claims("No, it does not.") == ["No, it does not."]


def test_a_sentence_that_only_cites_is_not_a_claim() -> None:
    # It states nothing a clause could support: Gate C labelled one UNSUPPORTED and rejected a
    # correct answer (boi-disclosure-limits, 2026-12-08).
    answer = ("Disclosure is limited to § 1010.955. (See § 1010.955(b)(5)(i) and (ii).) "
              "See 31 CFR 1010.230(b). It also applies under paragraph (d)(1).")  # fmt: skip
    assert claims(answer) == ["Disclosure is limited to § 1010.955.",
                              "It also applies under paragraph (d)(1)."]  # fmt: skip


def test_a_numbered_list_is_one_claim_per_item_without_its_number() -> None:
    # The lead-in "requires covered financial institutions to: 1." was a claim of its own, and
    # Gate C rejected it as incomplete (handoff-ambiguous-2016-rule, 2026-12-09).
    answer = ("The rule requires covered financial institutions to:\n"
              "1. Establish written procedures.\n2) Identify each beneficial owner.\n\n"
              "These apply from May 11, 2018.")  # fmt: skip
    assert claims(answer) == [
        "The rule requires covered financial institutions to: Establish written procedures.",
        "Identify each beneficial owner.",
        "These apply from May 11, 2018.",
    ]
    inline = "It requires: 1. A record. 2. A copy kept for five years."
    assert claims(inline) == ["It requires: A record.", "A copy kept for five years."]


def test_bullets_and_wrapped_lines() -> None:
    answer = "- First item\n* Second item, wrapped\n  over two lines.\n(a) Third.\nThe end."
    assert claims(answer) == ["First item", "Second item, wrapped over two lines.", "Third.",
                              "The end."]  # fmt: skip
    assert claims("The threshold is $10,000. It applies in 2018. Next.") == [
        "The threshold is $10,000.", "It applies in 2018.", "Next."]  # fmt: skip


@pytest.mark.parametrize(
    ("quote", "found"),
    [
        ("owns 25\u202fpercent or more", True),  # odd spaces
        ("a legal\u2011entity customer", True),  # a hyphen where the text has a space
        ("Each individual, if any; owns 25 percent or more", True),  # pieces of one text
        ("Each individual, if any ... a legal entity customer", True),
        ("Each individual, if any; owns 10 percent or more", False),  # one piece is not there
        ("owns", False),  # too short to prove anything
        ("percent; or", False),  # no piece is long enough
        ("Each individual, if any. A legal entity customer", True),  # two sentences, joined
        ("Each individual, if any\nowns 25 percent or more", True),  # two lines
        ("Each individual, if any. Owns 10 percent or more", False),
    ],
)
def test_a_quote_may_run_through_pieces_of_the_text(quote: str, found: bool) -> None:
    assert quoted(quote, [D1]) is found


def test_an_answer_may_restate_the_questions_date() -> None:
    sources = [SOURCE]
    claim = "As of June 3, 2024, an owner of 25 percent or more is a beneficial owner."
    assert Verifier(None).check_claim(claim, sources).missing == ["date:2024-06-03"]
    assert Verifier(None).check_claim(claim, sources, as_of=AS_OF).missing == []
    other = "As of June 4, 2024, an owner of 25 percent or more is a beneficial owner."
    assert Verifier(None).check_claim(other, sources, as_of=AS_OF).missing == ["date:2024-06-04"]


def test_a_cited_clause_is_checked_with_its_lead_in_and_subparagraphs() -> None:
    """(d)(1) says "owns 25 percent or more"; only the lead-in of (d) says that this makes a
    beneficial owner. The verifier sees both, as the agent did."""
    adapter = ScriptedAdapter(
        [verdict("SUPPORTED", "beneficial owner means each of the following")]
    )
    clause_id = _clause_id("31 CFR 1010.230(d)(1)", AS_OF)
    report = Verifier(Gateway(provider(), {}, adapter=adapter)).check(
        "A beneficial owner owns 25 percent or more.", [clause_id], context().at(AS_OF), AS_OF
    )
    assert report.ok
    text = adapter.sent[0]["messages"][1]["content"]
    assert "(within 31 CFR 1010.230(d): Beneficial owner." in text
    assert "owns 25 percent or more" in text


def test_a_quote_may_run_from_a_lead_in_into_its_items() -> None:
    """The model reads (c)(1)(ii) "Any entity that is:" with items (A) to (C), and quotes them as
    one passage; the citations between the items in its prompt are not part of the quote."""
    as_of = date(2025, 6, 2)
    quote = (
        "Any entity that is: A corporation, limited liability company, or other entity; "
        "Formed under the law of a foreign country; and Registered to do business"
    )
    adapter = ScriptedAdapter([verdict("SUPPORTED", quote)])
    clause_id = _clause_id("31 CFR 1010.380(c)(1)(ii)", as_of)
    report = Verifier(Gateway(provider(), {}, adapter=adapter)).check(
        "A reporting company is a corporation formed under the law of a foreign country.",
        [clause_id], context().at(as_of), as_of,
    )  # fmt: skip
    [claim] = report.claims
    assert (claim.label, claim.quote_failed) == (Label.SUPPORTED, False)


# -- Gate C ---------------------------------------------------------------------------------------


def verifier(*steps: Any) -> Verifier:
    return Verifier(Gateway(provider(), {}, adapter=ScriptedAdapter(list(steps))))


def test_a_quote_may_join_sentences_of_two_cited_clauses() -> None:
    # The model labelled the claim SUPPORTED with a quote of § 1010.380(d)(4)(i) then (d)(4)(ii),
    # and the check, made one clause at a time, overruled it (pair-boi-us-person-exemption).
    first = Source(
        "31 CFR 1010.380(d)(4)(i)",
        "Reporting companies are exempt from the requirement to report the information of any "
        "United States persons.",
    )
    second = Source(
        "31 CFR 1010.380(d)(4)(ii)",
        "United States persons are exempt from the requirement to provide the information.",
    )
    quote = ("Reporting companies are exempt from the requirement to report the information of any "
             "United States persons. United States persons are exempt from the requirement to "
             "provide the information.")  # fmt: skip
    joined = verifier(verdict("SUPPORTED", quote))
    check = joined.check_claim("Both are exempt.", [first, second])
    assert (check.label, check.quote_failed) == (Label.SUPPORTED, False)
    made_up = verifier(verdict("SUPPORTED", quote.replace("provide", "keep")))
    check = made_up.check_claim("Both are exempt.", [first, second])
    assert (check.label, check.quote_failed) == (Label.UNSUPPORTED, True)


def test_gate_c_asks_once_more_when_a_reply_holds_no_verdict() -> None:
    # A reply cut off while reasoning counted as UNSUPPORTED, and a correct answer was handed off
    # as VERIFIER_REJECTED (boi-large-operating-company, 2026-12-10).
    adapter = ScriptedAdapter([reply(text=""), verdict("SUPPORTED", "owns 25 percent or more")])
    check = Verifier(Gateway(provider(), {}, adapter=adapter)).check_claim(
        "An owner of 25 percent or more is a beneficial owner.", [SOURCE]
    )
    assert (check.label, check.ok) == (Label.SUPPORTED, True)
    first, second = (body["messages"][-1]["content"] for body in adapter.sent)
    assert second == f"{first}\n\n{AT_ONCE}"  # the first request is as it always was
    answered = ScriptedAdapter([verdict("UNSUPPORTED", "")])
    Verifier(Gateway(provider(), {}, adapter=answered)).check_claim("It is blue.", [SOURCE])
    assert len(answered.sent) == 1  # a verdict, whatever it says, is never asked for again


def test_gate_c_labels_with_a_quote_that_must_be_in_the_text() -> None:
    supported = verifier(verdict("SUPPORTED", "owns 25 percent or more of the equity interests"))
    check = supported.check_claim("An owner of 25 percent or more is a beneficial owner.", [SOURCE])
    assert (check.label, check.quote_failed, check.ok) == (Label.SUPPORTED, False, True)
    faked = verifier(verdict("SUPPORTED", "owns 10 percent or more of the equity interests"))
    check = faked.check_claim("An owner of 25 percent or more is a beneficial owner.", [SOURCE])
    assert (check.label, check.quote_failed, check.ok) == (Label.UNSUPPORTED, True, False)
    silent = verifier(reply(text="Looks fine to me."), reply(text="Still fine."))
    check = silent.check_claim("An owner of 25 percent or more is a beneficial owner.", [SOURCE])
    assert (check.label, check.reason) == (Label.UNSUPPORTED, "the verifier gave no verdict")
    contradicted = verifier(verdict("CONTRADICTED", "owns 25 percent or more"))
    check = contradicted.check_claim("An owner of 10 percent is a beneficial owner.", [SOURCE])
    assert check.label == Label.CONTRADICTED
    assert check.missing == ["percent:10"]  # Gate B agrees, without a model
    assert not check.ok


def test_the_verifier_sees_only_the_claim_and_the_cited_text() -> None:
    adapter = ScriptedAdapter([verdict("SUPPORTED", "owns 25 percent or more")])
    Verifier(Gateway(provider(), {}, adapter=adapter)).check_claim("A claim.", [SOURCE])
    [body] = adapter.sent
    system, user = body["messages"]
    assert system["role"] == "system"
    assert user["content"] == f"Claim: A claim.\n\nRegulation text:\n[{SOURCE.citation}]\n{D1}"
    assert [t["function"]["name"] for t in body["tools"]] == ["verdict"]
    assert body["model"] == "test-model"  # the small route of the configured provider


# -- Gate A and a whole answer --------------------------------------------------------------------


def _clause_id(citation: str, as_of: date) -> str:
    ctx = context().at(as_of)
    section, _, rest = citation.removeprefix("31 CFR ").partition("(")
    path = "/".join(p.rstrip(")") for p in ("(" + rest).split("(")[1:])
    version = ctx.corpus.version_at(section, as_of, ctx.known_at)
    assert version is not None
    by_id = {c.id: c for c in ctx.corpus.clauses}
    return next(i for i in version.clause_ids if by_id[i].path == path)


def test_gate_a_rejects_a_clause_not_in_force_on_as_of() -> None:
    old = _clause_id("31 CFR 1010.380(a)(1)(iii)", date(2024, 6, 3))  # replaced on 2025-03-26
    deterministic = Verifier(None)
    reader = context().at(date(2025, 6, 2))
    report = deterministic.check("Existing companies file by January 1, 2025.", [old], reader,
                                 date(2025, 6, 2))  # fmt: skip
    assert report.stale == ["31 CFR 1010.380(a)(1)(iii)"]
    assert not report.ok
    assert report.failures()[0].startswith("STALE_CITATION")
    fine = deterministic.check("Existing companies file by January 1, 2025.", [old], context()
                               .at(AS_OF), AS_OF)  # fmt: skip
    assert fine.ok
    assert [c.checked_by_model for c in fine.claims] == [False]


# -- the policy in the loop -----------------------------------------------------------------------


def wrong(body: Json) -> Json:
    clause = tool_outputs(body)[-1]["data"]
    cited = [{"clause_id": clause["clause_id"], "quote": "owns 25 percent or more"}]
    return reply(
        (
            "submit_answer",
            {"answer": "An owner of 20 percent or more qualifies.", "citations": cited},
        )
    )


def fixed(body: Json) -> Json:
    rejection = tool_outputs(body)[-1]["error"]
    assert "The verifier rejected the answer" in rejection
    assert "percent:20" in rejection
    clause_turn = [m for m in body["messages"] if m["role"] == "tool"][-2]
    return _submit({"messages": [clause_turn]})


def again(body: Json) -> Json:
    clause_turn = [m for m in body["messages"] if m["role"] == "tool"][-2]
    return wrong({"messages": [clause_turn]})


def run(steps: list[Any], store: MemoryStore | None = None, **kwargs: Any) -> Any:
    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter(steps))
    task = AsOfTask("What ownership share makes a beneficial owner?", AS_OF, AS_OF)
    log = RunLog(store or MemoryStore(), "r")
    return Run(gateway, context(), task, Budget(steps=10), log=log,
               verifier=Verifier(gateway), **kwargs).run()  # fmt: skip


def test_a_rejected_answer_goes_back_once_and_a_fixed_one_passes() -> None:
    supported = verdict("SUPPORTED", "owns 25 percent or more of the equity interests")
    result = run([_search, _fetch_top, wrong, verdict("CONTRADICTED", "owns 25 percent or more"),
                  fixed, supported])  # fmt: skip
    assert (result.status, result.answer, result.rejections) == (ANSWERED, ANSWER, 1)
    assert result.verification["ok"] is True
    assert [c["route"] for c in result.calls] == ["planner", "planner", "planner", "small",
                                                  "planner", "small"]  # fmt: skip


def test_a_second_rejection_hands_off_to_a_person() -> None:
    contradicted = verdict("CONTRADICTED", "owns 25 percent or more")
    result = run([_search, _fetch_top, wrong, contradicted, again, contradicted])
    assert (result.status, result.hand_off) == (HANDED_OFF, HandOff.VERIFIER_REJECTED)
    assert "percent:20" in result.explanation
    assert result.rejections == 2
    assert result.verification["ok"] is False


def test_a_verifier_quota_hands_off_like_any_quota() -> None:
    result = run([_search, _fetch_top, _submit, QuotaExceeded("rate limited")])
    assert (result.status, result.hand_off) == (HANDED_OFF, HandOff.PROVIDER_QUOTA)
    assert result.explanation.startswith("verifier:")


def test_a_crash_after_verification_resumes_without_calling_again(tmp_path: Path) -> None:
    supported = verdict("SUPPORTED", "owns 25 percent or more of the equity interests")
    steps: list[Any] = [
        _search,
        _fetch_top,
        wrong,
        verdict("CONTRADICTED", "owns 25 percent or more"),
        fixed,
        supported,
    ]
    task = AsOfTask("What ownership share makes a beneficial owner?", AS_OF, AS_OF)
    recorder = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.RECORD,
                       adapter=ScriptedAdapter(list(steps)))  # fmt: skip
    expected = Run(recorder, context(), task, Budget(steps=10), log=RunLog(MemoryStore(), "r"),
                   verifier=Verifier(recorder)).run()  # fmt: skip

    class Crash(BaseException):
        pass

    seen: list[str] = []

    def crash(name: str) -> None:
        seen.append(name)
        if seen.count("tool_results") == 3:
            raise Crash  # step 3's rejection is logged; the run dies before the next model call

    store = MemoryStore()
    replay = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY,
                     adapter=ScriptedAdapter([]))  # fmt: skip
    with pytest.raises(Crash):
        Run(replay, context(), task, Budget(steps=10), log=RunLog(store, "r"),
            verifier=Verifier(replay), checkpoint=crash).run()  # fmt: skip
    again_gateway = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY,
                            adapter=ScriptedAdapter([]))  # fmt: skip
    resumed = Run(again_gateway, context(), task, Budget(steps=10), log=RunLog(store, "r"),
                  verifier=Verifier(again_gateway)).run()  # fmt: skip
    assert (resumed.status, resumed.answer, resumed.rejections) == (
        expected.status, expected.answer, expected.rejections,
    )  # fmt: skip
    assert resumed.totals["calls"] == expected.totals["calls"] == 6
    # Only the two calls after the crash were made (the fixed answer and its verification).
    assert [e.route for e in again_gateway.ledger.entries] == ["planner", "small"]
