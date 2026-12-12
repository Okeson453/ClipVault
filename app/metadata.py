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


def _fallback(title: str, source_description: str) -> dict:
    clean_title = re.sub(r"\s+", " ", (title or "New video").strip())[:100]
    description = YOUTUBE_DESCRIPTION_TEMPLATE.format(
        title=clean_title, source_description=(source_description or "")[:2500]
    )
    tags = list(dict.fromkeys(YOUTUBE_DEFAULT_TAGS + [
        word[:30] for word in re.findall(r"[A-Za-z0-9]{4,}", clean_title)
    ]))[:30]
    return {"title": clean_title, "description": description[:4500], "tags": tags,
            "hashtags": [f"#{re.sub(r'[^A-Za-z0-9]', '', tag)}" for tag in tags[:5] if re.sub(r'[^A-Za-z0-9]', '', tag)]}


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
            "Return 3-5 relevant hashtags without spaces.",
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
        hashtags = []
        for item in generated.get("hashtags", []):
            value = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(item).lstrip("#"))
            if value != "#" and value.lower() not in {x.lower() for x in hashtags}:
                hashtags.append(value)
        hashtags = hashtags[:5] or fallback["hashtags"]
        if hashtags:
            description = (description + "\n\n" + " ".join(hashtags))[:4900]
        return {"title": clean_title, "description": description, "tags": tags, "hashtags": hashtags}
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        logger.warning("DeepSeek metadata generation failed; using local fallback: %s", exc)
        return fallback
