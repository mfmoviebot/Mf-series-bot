from helpers.parser import parse_filename

def test_s01e_episode():
    x=parse_filename("Merry.Berry.Love.S01E10.1080p.mkv")
    assert (x["classification"],x["season"],x["episode"],x["quality"],x["format"]) == ("series",1,10,"1080p","mkv")
def test_episode_range():
    x=parse_filename("Show.S02E01-E05.mkv")
    assert x["episode"]==1 and x["episode_end"]==5
def test_x_style():
    x=parse_filename("Show.1x05.720p.mp4")
    assert x["season"]==1 and x["episode"]==5
