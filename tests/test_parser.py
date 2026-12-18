from helpers.parser import parse_filename


def test_s01e_episode():
    x = parse_filename("Merry.Berry.Love.S01E10.1080p.mkv")
    assert (x["classification"], x["series_name"], x["season"], x["episode"], x["quality"], x["format"]) == ("series", "Merry Berry Love", 1, 10, "1080p", "mkv")


def test_episode_ranges_and_nxm():
    ranged = parse_filename("Show.S02E01-E05.mkv")
    assert (ranged["season"], ranged["episode"], ranged["episode_end"]) == (2, 1, 5)
    nxm = parse_filename("Other Show.1x05-07.720p.mp4")
    assert (nxm["classification"], nxm["series_name"], nxm["season"], nxm["episode"], nxm["episode_end"]) == ("series", "Other Show", 1, 5, 7)


def test_season_episode_words():
    x = parse_filename("The.Show.Season.2.Episode.3-5.WEB.mkv")
    assert (x["classification"], x["season"], x["episode"], x["episode_end"]) == ("series", 2, 3, 5)


def test_standalone_season_or_episode_is_pending():
    for filename in ("Show Season 2.mkv", "Show Episode 4.mkv", "Season 2.mkv", "Episode 4.mkv"):
        x = parse_filename(filename)
        assert x["classification"] == "pending"
        assert x["season"] is None and x["episode"] is None


def test_explicit_quality_language_and_format():
    x = parse_filename("A.Movie.1080p.English.mkv")
    assert (x["classification"], x["movie_title"], x["quality"], x["language"], x["format"]) == ("movie", "A Movie", "1080p", "english", "mkv")


def test_title_without_episode_is_not_assumed_series():
    x = parse_filename("Series Name S01E02.mkv")
    assert x["classification"] == "series" and x["series_name"] == "Series Name"
