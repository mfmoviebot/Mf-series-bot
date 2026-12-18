from helpers.search import rank
def test_rank_partial():
    got=rank("breaking bad",{"a":{"title":"Breaking Bad"},"b":{"title":"Some Film"}})
    assert got and got[0]["id"]=="a"
