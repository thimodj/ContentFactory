from factory.media.captions import CaptionStyle, Word, _ts, build_ass, chunk_words
from factory.media.transcribe import script_match_ratio


def words(*items):
    return [Word(s, e, t) for s, e, t in items]


def test_timestamp_format():
    assert _ts(0) == "0:00:00.00"
    assert _ts(61.234) == "0:01:01.23"
    assert _ts(3600.5) == "1:00:00.50"


def test_chunking_respects_max_words_sentence_end_and_pauses():
    ws = words((0, .2, "one"), (.2, .4, "two"), (.4, .6, "three"), (.6, .8, "four."),
               (.8, 1.0, "five"), (2.0, 2.2, "six"))
    chunks = chunk_words(ws, max_words=3, max_chars=30)
    texts = [[w.text for w in c] for c in chunks]
    assert texts == [["one", "two", "three"], ["four."], ["five"], ["six"]]


def test_ass_highlights_active_word_and_escapes_braces():
    ws = words((0, .5, "hello"), (.5, 1.0, "{world}"))
    ass = build_ass(ws, style=CaptionStyle())
    dialogue = [line for line in ass.splitlines() if line.startswith("Dialogue")]
    assert len(dialogue) == 2
    assert "PlayResY: 1920" in ass
    assert "{\\c&H0000E5FF}HELLO{\\c&H00FFFFFF} (WORLD)" in dialogue[0]
    assert "{" not in dialogue[1].split(",,", 1)[1].replace("{\\c&H0000E5FF}", "").replace("{\\c&H00FFFFFF}", "")


def test_last_word_holds_during_pause_but_not_into_next_chunk():
    ws = words((0, .5, "Hi."), (0.9, 1.2, "Next."), (5.0, 5.3, "Later."))
    d = [line for line in build_ass(ws).splitlines() if line.startswith("Dialogue")]
    assert d[0].startswith("Dialogue: 0,0:00:00.00,0:00:00.90")  # tot start volgende (0,9 < 0,5+0,8)
    assert d[1].startswith("Dialogue: 0,0:00:00.90,0:00:02.00")  # 1,2 + 0,8 hold
    assert d[2].startswith("Dialogue: 0,0:00:05.00,0:00:06.10")  # laatste: + hold


def test_script_match_ratio():
    script = "Did you know octopuses have three hearts?"
    good = words((0, 1, "Did"), (1, 2, "you"), (2, 3, "know"), (3, 4, "octopuses"),
                 (4, 5, "have"), (5, 6, "three"), (6, 7, "hearts?"))
    bad = words((0, 1, "completely"), (1, 2, "different"), (2, 3, "words"))
    assert script_match_ratio(script, good) == 1.0
    assert script_match_ratio(script, bad) < 0.3
