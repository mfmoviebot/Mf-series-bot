"""Bounded in-memory fuzzy ranking helper; query only Firebase's normalized lookup paths."""
import re
from difflib import SequenceMatcher
from database.files import find_title_candidates

def normalize(s): return re.sub(r"[^a-z0-9]+"," ",(s or "").lower()).strip()
def rank(query, records, limit=10):
    q=normalize(query)
    if not q:return []
    scored=[]
    for key,item in records.items():
        title=normalize(item.get("search_title") or item.get("title") or item.get("movie_title") or item.get("series_name"))
        if not title: continue
        score=1.0 if q in title else SequenceMatcher(None,q,title).ratio()
        if score>=.48: scored.append((score,key,item))
    return [{"id":k,**v,"score":round(s,3)} for s,k,v in sorted(scored,key=lambda x:(-x[0],normalize(x[2].get("title", ""))))[:limit]]

async def search(query, limit=10, candidate_limit=50):
    """Search the bounded Firebase title lookup, then fuzzy-rank its candidates."""
    records = await find_title_candidates(query, limit=candidate_limit)
    return rank(query, records, limit=limit)
