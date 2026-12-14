"""DeepSeek-assisted YouTube metadata with deterministic offline fallback."""
import json
import logging
import re
import urllib.error
import urllib.request

from .config import (
    DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL,
    DEEPSEEK_TIMEOUT_SECONDS, YOUTUBE_DEFAULT_TAGS,
    YOUTUBE_DESCRIPTION_TEMPLATE, YOUTUBE_TITLE_PREFIX,
)

logger = logging.getLogger("clipvault.metadata")


_HASHTAG_PATTERN = re.compile(r"(?<![\w#])#([\w]{2,50})", re.UNICODE)
_HASHTAG_STOPWORDS = {"the", "and", "for", "with", "from", "this", "that", "into", "your", "you", "are", "was", "were", "has", "have", "how", "why", "what", "when", "where", "about", "video", "tiktok", "clip", "started", "start", "made", "make", "gets", "got", "over", "under", "after", "before", "their", "they", "them", "then", "than", "its", "it's", "our", "out", "all", "can", "one", "more", "new", "very", "just", "like"}


def extract_hashtags(text: str | None, limit: int = 20) -> list[str]:
    """Return unique, source-ordered hashtags from a TikTok caption/description."""
    found = []
    seen = set()
    for match in _HASHTAG_PATTERN.finditer(text or ""):
        hashtag = "#" + match.group(1)
        key = hashtag.casefold()
        if key not in seen:
            seen.add(key)
            found.append(hashtag)
            if len(found) >= limit:
                break
    return found


def merge_hashtags(*groups, limit: int = 25) -> list[str]:
    combined = []
    seen = set()
    for group in groups:
        for item in group or []:
            value = "#" + re.sub(r"[^\w]", "", str(item).lstrip("#"), flags=re.UNICODE)
            key = value.casefold()
            if value != "#" and key not in seen:
                seen.add(key)
                combined.append(value)
                if len(combined) >= limit:
                    return combined
    return combined


def _related_fallback_hashtags(title: str, description: str, source_hashtags: list[str], limit: int = 5) -> list[str]:
    """Build conservative topic hashtags from salient title phrases when AI is unavailable."""
    title_without_hashes = _HASHTAG_PATTERN.sub(" ", title or "")
    words = [word for word in re.findall(r"[\w]+", title_without_hashes, flags=re.UNICODE) if len(word) >= 3 and word.casefold() not in _HASHTAG_STOPWORDS]
    candidates = []
    for left, right in zip(words, words[1:]):
        phrase = left + right[:1].upper() + right[1:]
        candidates.append("#" + phrase)
    candidates.extend("#" + word for word in words)
    existing = {item.casefold() for item in source_hashtags}
    return merge_hashtags([item for item in candidates if item.casefold() not in existing], limit=limit)


def append_hashtags(description: str, hashtags: list[str], limit: int = 4900) -> str:
    """Append only missing hashtags, preserving order within YouTube's description budget."""
    text = (description or "").strip()
    present = {item.casefold() for item in extract_hashtags(text, limit=100)}
    missing = [item for item in merge_hashtags(hashtags, limit=25) if item.casefold() not in present]
    if not missing:
        return text[:limit]
    for count in range(len(missing), 0, -1):
        suffix = " ".join(missing[:count])
        separator = "\n\n" if text else ""
        if len(text) + len(separator) + len(suffix) <= limit:
            return text + separator + suffix
    return text[:limit]


def _fallback(title: str, source_description: str) -> dict:
    clean_title = re.sub(r"\s+", " ", (title or "New video").strip())[:100]
    description = YOUTUBE_DESCRIPTION_TEMPLATE.format(
        title=clean_title, source_description=(source_description or "")[:2500]
    )
    original_hashtags = extract_hashtags(source_description)
    hashtags = merge_hashtags(original_hashtags, _related_fallback_hashtags(clean_title, source_description, original_hashtags))
    tags = list(dict.fromkeys(YOUTUBE_DEFAULT_TAGS + [
        word[:30] for word in re.findall(r"[A-Za-z0-9]{4,}", clean_title)
    ]))[:30]
    description = append_hashtags(description[:4500], hashtags)
    return {"title": clean_title, "description": description, "tags": tags, "hashtags": hashtags}


def generate_metadata(title: str, source_description: str = "") -> dict:
    """Generate title, SEO description, tags and hashtags using DeepSeek Flash.

    A missing key or transient API failure falls back to local metadata so video
    processing and Drive archival are not blocked by the metadata provider.
    """
    fallback = _fallback(title, source_description)
    if not DEEPSEEK_API_KEY:
        return fallback

    prompt = {
        "source_title": (title or "")[:500],
        "source_description": (source_description or "")[:3500],
        "requirements": [
            "Create accurate YouTube metadata for this video; do not invent facts.",
            "Keep title compelling, natural and under 100 characters.",
            "Write a useful, original description, 2-4 concise paragraphs.",
            "Return 8-15 relevant YouTube tags, each under 30 characters.",
            "Return 3-5 relevant hashtags without spaces, related to the source title/description.",
            "Preserve every source TikTok hashtag verbatim in the hashtags array; include those original tags first, then add similar relevant ones.",
            "Avoid keyword stuffing, misleading claims and unrelated trends.",
            "Return only JSON with keys title, description, tags, hashtags.",
        ],
    }
    payload = {
        "model": DEEPSEEK_MODEL,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": "You are a precise YouTube metadata editor. Output valid JSON only."},
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": 900,
        "temperature": 0.4,
        "stream": False,
    }
    request = urllib.request.Request(
        f"{DEEPSEEK_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=DEEPSEEK_TIMEOUT_SECONDS) as response:
            result = json.loads(response.read().decode("utf-8"))
        content = result["choices"][0]["message"]["content"]
        generated = json.loads(content)
        clean_title = re.sub(r"\s+", " ", str(generated.get("title") or fallback["title"]).strip())[:100]
        description = str(generated.get("description") or fallback["description"]).strip()[:4500]
        tags = []
        for tag in generated.get("tags", []):
            value = re.sub(r"\s+", " ", str(tag)).strip().lstrip("#")[:30]
            if value and value.lower() not in {x.lower() for x in tags}:
                tags.append(value)
        tags = (tags + YOUTUBE_DEFAULT_TAGS)[:30]
        generated_hashtags = []
        for item in generated.get("hashtags", []):
            value = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(item).lstrip("#"))
            if value != "#" and value.casefold() not in {x.casefold() for x in generated_hashtags}:
                generated_hashtags.append(value)
        source_hashtags = extract_hashtags(source_description)
        hashtags = merge_hashtags(source_hashtags, generated_hashtags or fallback["hashtags"])
        description = append_hashtags(description, hashtags)
        return {"title": clean_title, "description": description, "tags": tags, "hashtags": hashtags}
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        logger.warning("DeepSeek metadata generation failed; using local fallback: %s", exc)
        return fallback
