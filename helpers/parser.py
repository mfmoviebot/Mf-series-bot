"""Conservative filename parser for movie/series indexing."""
import re

QUALITY = re.compile(r"(?i)\b(2160p|4k|1080p|720p|540p|480p)\b")
EPISODE_PATTERNS = (
    re.compile(r"(?i)\bS(\d{1,2})\s*E(\d{1,3})(?:\s*[-–]\s*E?(\d{1,3}))?\b"),
    re.compile(r"(?i)\b(\d{1,2})x(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?\b"),
    re.compile(r"(?i)\bSeason[ ._-]*(\d{1,2})[ ._-]*Episode[ ._-]*(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?\b"),
)
SEASON_ONLY = re.compile(r"(?i)\bSeason[ ._-]*(\d{1,2})\b")
EPISODE_ONLY = re.compile(r"(?i)\bEpisode[ ._-]*(\d{1,3})\b")
FORMAT_EXTS = {"mkv", "mp4", "avi", "mov", "wmv", "webm", "m4v", "mpg", "mpeg", "ts", "m2ts", "flv", "mp3", "m4a", "aac", "flac", "wav", "ogg"}
LANGUAGES = ("english", "hindi", "tamil", "telugu", "malayalam", "kannada", "bengali", "spanish", "french", "german", "japanese", "korean", "chinese", "arabic", "russian")
LANGUAGE_TAG = re.compile(r"(?i)(?:^|[ ._\[\](){}-])(?:" + "|".join(LANGUAGES) + r")(?:$|[ ._\[\](){}-])")


def _title(value):
    return re.sub(r"[._-]+", " ", value).strip(" ._-[](){}").strip()


def parse_filename(filename):
    """Extract only explicit metadata; unresolved season/episode forms stay pending."""
    name = str(filename).replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, suffix = name.rpartition(".")
    ext = suffix.lower() if dot and suffix.lower() in FORMAT_EXTS else None
    q = QUALITY.search(name)
    language = LANGUAGE_TAG.search(name)
    out = {
        "original_filename": filename,
        "format": ext,
        "quality": q.group(1).lower() if q else None,
        "language": language.group(0).strip(" ._[](){}-").lower() if language else None,
        "classification": "pending",
        "series_name": None,
        "season": None,
        "episode": None,
        "episode_end": None,
    }
    for pattern in EPISODE_PATTERNS:
        match = pattern.search(stem)
        if match:
            season, episode, end = match.groups()
            title = _title(stem[:match.start()])
            if title:
                out.update(classification="series", series_name=title, season=int(season), episode=int(episode), episode_end=int(end or episode))
            return out
    # A season or episode without the other component cannot be safely assigned to a series.
    if SEASON_ONLY.search(stem) or EPISODE_ONLY.search(stem):
        return out

    clean = QUALITY.sub(" ", stem)
    clean = LANGUAGE_TAG.sub(" ", clean)
    clean = re.sub(r"(?i)\b(?:multi|dual)[ ._-]*(?:audio|audio)\b", " ", clean)
    title = _title(clean)
    if title:
        out.update(classification="movie", movie_title=title)
    return out
