"""Conservative filename parser for movie/series indexing."""
import re
QUALITY=re.compile(r"(?i)(2160p|4k|1080p|720p|540p|480p)")
S_PATTERNS=[re.compile(r"(?i)S(\d{1,2})\s*E(\d{1,3})(?:\s*[-–]\s*E?(\d{1,3}))?"),re.compile(r"(?i)(\d{1,2})x(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?"),re.compile(r"(?i)season[ ._-]*(\d{1,2})[ ._-]*episode[ ._-]*(\d{1,3})"),re.compile(r"(?i)episode[ ._-]*(\d{1,3})")]
def parse_filename(filename):
    name=filename.rsplit('/',1)[-1]
    ext=name.rsplit('.',1)[-1].lower() if '.' in name else None
    q=QUALITY.search(name)
    out={"original_filename":filename,"format":ext,"quality":q.group(1).lower() if q else None,"language":None,"classification":"pending","series_name":None,"season":None,"episode":None,"episode_end":None}
    for idx,pat in enumerate(S_PATTERNS):
        m=pat.search(name)
        if not m: continue
        groups=m.groups()
        if idx==3:
            out.update(classification="series",episode=int(groups[0]))
            title=name[:m.start()]
        else:
            out.update(classification="series",season=int(groups[0]),episode=int(groups[1]),episode_end=int(groups[2]) if len(groups)>2 and groups[2] else int(groups[1]))
            title=name[:m.start()]
        out["series_name"]=re.sub(r"[._-]+"," ",title).strip()
        break
    if out["classification"]=="pending":
        clean=QUALITY.sub("",name)
        clean=re.sub(r"(?i)\b(480p|540p|720p|1080p|2160p|4k)\b", "", clean)
        clean=re.sub(r"[._-]+"," ",clean.rsplit('.',1)[0]).strip()
        if clean: out.update(classification="movie",movie_title=clean)
    return out
