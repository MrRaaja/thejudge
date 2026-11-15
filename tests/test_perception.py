"""Perception helpers that don't need watch-skill installed."""
from thejudge.perception.base import FrameText, Perception, Segment, guess_language
from thejudge.perception.watchskill import keep_extra_ocr


def test_guess_language():
    assert guess_language("מדריך התקנה לקלוד קוד") == "he"
    assert guess_language("npx skills add obra/superpowers") == "en"
    assert guess_language("123 456") is None


def test_extra_ocr_kept_only_for_hebrew():
    assert keep_extra_ocr("מדריך התקנה לקלוד קוד")
    # Real tesseract output on an English frame (Phase 0): stray Hebrew glyph, mostly Latin.
    assert not keep_extra_ocr("Starting balance / $500G== / Orders need my yes / 500 REAL DOLLARS / י -")
    assert not keep_extra_ocr("")


def test_perception_roundtrip(tmp_path):
    p = Perception(backend="watchskill", transcript_source="whisper-local (small)", language="en",
                   segments=[Segment(0.0, 1.5, "Claude just might have hacked the stock market")],
                   frames=[FrameText(4.1, "f.jpg", ocr="keschincariol / day-trader-skill")])
    path = tmp_path / "p.json"
    p.save(path)
    q = Perception.load(path)
    assert q == p
    assert q.transcript_text() == "[00:00] Claude just might have hacked the stock market"
    assert "day-trader-skill" in q.ocr_text()
