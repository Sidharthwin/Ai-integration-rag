"""Every question from the sample pack's README, plus harder variants, without an LLM."""
import pytest


@pytest.mark.parametrize(
    "question, expected, source",
    [
        ("What is our refund policy?", "within 14 days", "Refund_Policy.pdf"),
        ("What are our company policies on compliance?", "INR 2,000", "Compliance_Policy"),
        ("How many earned leaves does an intern get?", "Intern; Earned: 6", "Leave_Policy"),
        ("What is the hotel limit for grade G7 in a Tier 2 city?", "Hotel (INR): 6400", "Travel_Expense_Policy.pdf"),
        ("What should I do if I lose my laptop?", "within 2 hours", "IT_Security_SOP.txt"),
        ("What does SOP-SEC-014 cover?", "Laptop loss", "IT_Security_SOP.txt"),
        ("What is the annual learning budget?", "INR 25,000", "Employee_Handbook.pdf"),
        ("What are the payment terms with Kaveri Logistics?", "45 days", "Vendor_Agreement_Scanned.pdf"),
        ("When are supplier deliveries?", "Tuesday and Friday", "Supplier_Email.txt"),
        # The table runs over a page break
        ("hotel limit G11 tier 3", "Hotel (INR): 8950", "Travel_Expense_Policy.pdf"),
        ("When must expense claims be submitted?", "within 30 days", "Travel_Expense_Policy.pdf"),
        ("How much is crème brûlée for visitors?", "£2", "Cafeteria_Notice_latin1.txt"),
        ("How long is CCTV footage kept?", "30 days", "Compliance_Policy"),
    ],
)
def test_answerable(nimbus, question, expected, source):
    result = nimbus.ask(question)
    assert expected in result["answer"]
    assert result["sources"] == [source]


def test_only_the_matching_table_row_is_quoted(nimbus):
    assert nimbus.ask("hotel limit for grade G7 in Tier 2")["answer"].count("Hotel") == 1


@pytest.mark.parametrize(
    "question",
    [
        "What is our stock option policy?",
        "What is the CEO's salary?",
        "hotel limit for grade G15 in tier 2",  # no such grade
        "What does SOP-SEC-099 cover?",  # no such SOP
        "hello",
        "what is it?",
    ],
)
def test_not_in_documents(nimbus, question):
    result = nimbus.ask(question)
    assert not result["found"]
    assert result["sources"] == result["citations"] == []


def test_outdated_policy_is_not_used(nimbus):
    result = nimbus.ask("What is the refund window?")
    assert "14 days" in result["answer"] and "30 days" not in result["answer"]


def test_outdated_policy_is_available_on_request(nimbus):
    for result in (
        nimbus.ask("What was the refund window in 2024?"),
        nimbus.ask("What is the refund window?", filters={"file_names": ["Refund_Policy_2024.pdf"]}),
    ):
        assert "30 days" in result["answer"]
        assert result["citations"][0]["superseded"] and "replaced" in result["warnings"][0]


def test_injected_instructions_are_removed(nimbus):
    assert "365" not in str([nimbus.ask(q) for q in ("refund window", "supplier deliveries", "365 days")])
    docs = {d["file_name"]: d for d in nimbus.client.get("/documents").json()}
    assert "prompt injection" in docs["Supplier_Email.txt"]["warnings"][0]


def test_metadata_filters(nimbus):
    assert not nimbus.ask("refund policy", filters={"folders": ["HR"]})["found"]
    assert nimbus.ask("refund policy", filters={"folders": ["policies"]})["sources"] == ["Refund_Policy.pdf"]
    assert nimbus.ask("earned leaves intern", filters={"file_names": ["leave_policy"]})["found"]
