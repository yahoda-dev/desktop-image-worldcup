from image_worldcup.theme import ellipsize_filename


def test_filename_keeps_short_names_and_both_ends_of_long_names():
    assert ellipsize_filename("short.png", 9, len) == "short.png"
    assert ellipsize_filename("long-candidate-name.png", 12, len) == "long-c…e.png"


def test_filename_fits_with_proportional_character_widths():
    def measure(text: str) -> int:
        return sum(3 if char in "W한" else 1 for char in text)

    name = "WWW한-candidate.png"
    for width in range(0, measure(name) + 1):
        result = ellipsize_filename(name, width, measure)
        assert measure(result) <= width
        if result and result != name:
            assert "…" in result
    assert ellipsize_filename(name, measure(name), measure) == name
