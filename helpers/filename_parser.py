import re
from pathlib import Path

QUALITY_RE = re.compile(r'(?<!\d)(2160p|1080p|720p|540p|480p)(?!\d)', re.I)
EPISODE_PATTERNS = [
    re.compile(r'(?i)^(.*?)\.?S(\d{1,2})E(\d{1,3})(?:[-.]?E?(\d{1,3}))?'),
    re.compile(r'(?i)^(.*?)\.?(\d{1,2})x(\d{1,3})'),
    re.compile(r'(?i)^(.*?)\.?Season[ ._-]*(\d{1,2})[ ._-]*Episode[ ._-]*(\d{1,3})'),
]

def parse_filename(filename):
    original = filename or "unknown"
    stem = Path(original).stem
    quality_match = QUALITY_RE.search(stem)
    quality = quality_match.group(1).lower() if quality_match else None
    ext = Path(original).suffix.lower().lstrip(".") or None
    cleaned = re.sub(r'(?i)[ ._-]*(2160p|1080p|720p|540p|480p).*$', '', stem)
    result = {
        "file_name": original,
        "title": re.sub(r'[._-]+', ' ', cleaned).strip(),
        "category": "unknown",
        "series": None,
        "season": None,
        "episode": None,
        "episode_end": None,
        "quality": quality,
        "format": ext.upper() if ext else None,
    }
    for pattern in EPISODE_PATTERNS:
        match = pattern.search(stem)
        if match:
            series = re.sub(r'[._-]+', ' ', match.group(1)).strip(" -._")
            result.update({
                "title": series or result["title"],
                "series": series or None,
                "season": int(match.group(2)),
                "episode": int(match.group(3)),
                "category": "series",
            })
            if match.lastindex and match.lastindex >= 4 and match.group(4):
                result["episode_end"] = int(match.group(4))
            return result
    season_only = re.search(r'(?i)^(.*?)\.?S(\d{1,2})(?:[ ._-]|$)', stem)
    if season_only:
        result.update({
            "title": re.sub(r'[._-]+', ' ', season_only.group(1)).strip(),
            "series": re.sub(r'[._-]+', ' ', season_only.group(1)).strip(),
            "season": int(season_only.group(2)),
            "category": "series",
        })
    return result
