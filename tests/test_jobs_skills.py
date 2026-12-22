import time

from pipeline.jobs.skills import extract_skills


def test_extracts_canonical_names_from_aliases():
    text = "We run k8s on Amazon Web Services with Postgres and golang. More K8s."
    assert extract_skills(text) == ["AWS", "Go", "Kubernetes", "PostgreSQL"]


def test_cpp_csharp_dotnet_nodejs():
    text = "Stack: C++, C#, .NET, Node.js."
    assert extract_skills(text) == [".NET", "C#", "C++", "Node.js"]
    assert extract_skills("We build on ASP.NET and NodeJS") == [".NET", "Node.js"]
    assert extract_skills("Email jobs@example.net") == []


def test_short_names_need_context():
    assert extract_skills("Python, Go, R, and SQL") == ["Go", "Python", "R", "SQL"]
    assert extract_skills("Experience with Go.") == ["Go"]
    assert extract_skills("Hiring a Go developer") == ["Go"]
    for text in (
        "Go ahead and apply",
        "You will go, then report",
        "Our go-to-market and R&D teams",
        "Jane R. Smith leads C-level reviews",
        "Make the Go/No-Go call",
    ):
        assert extract_skills(text) == [], text


def test_extra_skill_is_matched_as_phrase():
    text = "Deep knowledge of Epic\nClarity and k8s required"
    assert extract_skills(text, extra=["Epic Clarity"]) == ["Epic Clarity", "Kubernetes"]
    assert extract_skills(text, extra=["k8s", "  "]) == ["Kubernetes"]
    assert extract_skills("Clarity on an epic scale", extra=["Epic Clarity"]) == []


def test_no_partial_word_matches():
    text = "Javanese rustic scalable gitter; you excel and the rest is safe."
    assert extract_skills(text) == []
    assert extract_skills("") == []


def test_extract_skills_is_linear_on_repeated_short_names():
    text = "R " * 100_000
    started = time.perf_counter()
    assert extract_skills(text) == []
    assert time.perf_counter() - started < 2
    # A list item far into the text is still seen, and nothing past the scan limit is.
    assert extract_skills("x " * 40_000 + "Python, R, SQL") == ["Python", "R", "SQL"]
    assert extract_skills("x " * 50_000 + "Python") == []
    # The edge of the look-back window must not read as the start of the text.
    assert extract_skills("you will" + " " * 80 + "Go, then report") == []


def test_boilerplate_about_hiring_is_not_a_skill():
    # Nearly every posting mentions the employer's own hiring or recruiting process.
    assert extract_skills("Our recruiting team will contact you. We are hiring!") == []
    assert extract_skills("5 years in talent acquisition") == ["Talent Acquisition"]
