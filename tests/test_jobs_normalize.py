"""Unit tests for pipeline.jobs.normalize (HTML to text, seniority, salary parsing)."""
import pytest

from pipeline.jobs.normalize import ParsedSalary, html_to_text, parse_salary, parse_seniority


def test_html_to_text_unescapes_entity_escaped_markup():
    assert html_to_text("&lt;p&gt;Hi&lt;/p&gt;") == "Hi"
    assert html_to_text("&amp;lt;p&amp;gt;Hi&amp;lt;/p&amp;gt;") == "Hi"


def test_html_to_text_keeps_list_breaks():
    markup = "<p>Do:</p><ul><li>Build</li><li><p>Ship</p></li></ul><script>x()</script><style>a{}</style>"
    assert html_to_text(markup) == "Do:\n\n- Build\n- Ship"
    assert html_to_text("One\n\nTwo") == "One\n\nTwo"
    assert html_to_text(None) == ""


@pytest.mark.parametrize("title, level", [
    ("Software Engineering Intern", "intern"),
    ("Product Manager Intern", "intern"),
    ("Jr. Developer", "junior"),
    ("Engineer II", "mid"),
    ("Sr. Software Engineer", "senior"),
    ("Senior Staff Engineer", "staff"),
    ("Principal Product Manager", "principal"),
    ("Engineering Manager", "manager"),
    ("Associate Director, Sales", "director"),
    ("Head of Design", "director"),
    ("Senior Vice President, Finance", "vp"),
    ("Chief Technology Officer", "executive"),
    ("Executive Assistant to the CEO", None),
    ("Chief of Staff", None),
    ("Member of Technical Staff", None),
    ("Account Executive", None),
    ("Internal Auditor", None),
    ("Software Engineer", None),
])
def test_parse_seniority_levels(title, level):
    assert parse_seniority(title) == level


@pytest.mark.parametrize("text, expected", [
    ("$120k - $150k", ParsedSalary(120000, 150000, "USD", "year")),
    ("Salary: 120-150k USD", ParsedSalary(120000, 150000, "USD", "year")),
    ("USD 120-150k", ParsedSalary(120000, 150000, "USD", "year")),
    ("The range is $120,000 to $150,000 per year.", ParsedSalary(120000, 150000, "USD", "year")),
    ("£60,000 – £70,000", ParsedSalary(60000, 70000, "GBP", "year")),
    ("60.000 € - 70.000 €", ParsedSalary(60000, 70000, "EUR", "year")),
    ("$120k-$150k CAD", ParsedSalary(120000, 150000, "CAD", "year")),
    ("Base salary $135,000", ParsedSalary(135000, 135000, "USD", "year")),
])
def test_parse_salary_range_with_k_suffix(text, expected):
    assert parse_salary(text) == expected


def test_parse_salary_hourly_is_annualized():
    assert parse_salary("$50 - $60 per hour") == ParsedSalary(104000, 124800, "USD", "hour")
    assert parse_salary("€4,000/month") == ParsedSalary(48000, 48000, "EUR", "month")
    assert parse_salary("Hourly rate: $25.50") == ParsedSalary(53040, 53040, "USD", "hour")


@pytest.mark.parametrize("text", [
    None,
    "",
    "Competitive salary",
    "120,000 - 150,000",
    "A$120,000 - A$150,000",
    "We raised $50M in funding",
    "$10,000 signing bonus",
    "401k match and a $1,500 stipend",
    "$500 - $900",
    "$900 per week",
    "US: $150,000 - $180,000. Canada: C$130,000 - C$150,000.",
])
def test_parse_salary_returns_none_when_unsure(text):
    assert parse_salary(text) == ParsedSalary()


@pytest.mark.parametrize("text, low, high", [
    ("$120K – $150K • Offers Bonus", 120000, 150000),
    ("$120,000 - $150,000 + bonus", 120000, 150000),
    ("$120,000 - $150,000 plus bonus and equity", 120000, 150000),
    ("$120,000 - $150,000 per year. Annual bonus eligible.", 120000, 150000),
    ("$90,000 - $110,000 per year. We raised $5M", 90000, 110000),
])
def test_salary_range_followed_by_bonus_text_is_kept(text, low, high):
    parsed = parse_salary(text)
    assert (parsed.salary_min, parsed.salary_max) == (low, high)


@pytest.mark.parametrize("text", [
    "$10,000 signing bonus",
    "$5M in funding",
    "Compensation: $10,000 signing bonus",
    "Compensation: $15,000 sign-on bonus",
])
def test_signing_bonus_alone_is_still_not_pay(text):
    assert parse_salary(text) == ParsedSalary()


@pytest.mark.parametrize("text", [
    "$12,000 annual learning stipend",
    "$2,000 monthly housing allowance",
])
def test_perk_with_a_period_is_not_pay(text):
    # A period alone does not make a lone amount a salary: the noun after it says what it is.
    parsed = parse_salary(text)
    assert (parsed.salary_min, parsed.salary_max) == (None, None)


def test_perk_range_does_not_replace_or_blank_the_base_range():
    parsed = parse_salary("Base salary: $150,000 - $180,000. We also offer a $10,000 - $20,000 signing bonus.")
    assert (parsed.salary_min, parsed.salary_max) == (150000, 180000)
    budget = parse_salary("$50,000 - $100,000 marketing budget")
    assert (budget.salary_min, budget.salary_max) == (None, None)
