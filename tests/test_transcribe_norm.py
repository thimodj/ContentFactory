from factory.media.transcribe import Word, _norm, glossary_prompt, script_match_ratio


def test_numbers_and_ordinals_match_spoken_form():
    assert _norm("December 13th at 2 a.m., 20 minutes") == _norm("December thirteenth at two a.m. twenty minutes")
    assert _norm("3200 Phaethon") == ["three", "thousand", "two", "hundred", "phaethon"]
    assert _norm("21st 100") == ["twenty", "first", "one", "hundred"]


def test_match_ratio_ignores_number_spelling():
    words = [Word(0, 0, t) for t in "the peak is december 13th to 14th".split()]
    assert script_match_ratio("The peak is December thirteenth to fourteenth.", words) == 1.0


def test_glossary_never_contains_script_sentences():
    script = "Tonight's stars. Most showers come from comets. The Geminids come from 3200 Phaethon."
    g = glossary_prompt(script)
    assert g == "Glossary: Geminids, Phaethon."
    assert "showers" not in g and glossary_prompt("all lower case text here") is None
