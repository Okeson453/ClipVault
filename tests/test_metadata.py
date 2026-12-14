from app import metadata


def test_metadata_falls_back_without_deepseek_key(monkeypatch):
    monkeypatch.setattr(metadata, "DEEPSEEK_API_KEY", "")
    result = metadata.generate_metadata("A practical video title", "Useful source context #TikTokOriginal #FYP")
    assert result["title"] == "A practical video title"
    assert result["description"]
    assert result["tags"]
    assert all(tag.startswith("#") for tag in result["hashtags"])
    assert result["hashtags"][:2] == ["#TikTokOriginal", "#FYP"]
    assert "#TikTokOriginal" in result["description"]
    assert "#FYP" in result["description"]
    assert len(result["hashtags"]) > 2


def test_metadata_uses_deepseek_json(monkeypatch):
    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            import json
            return json.dumps({"choices": [{"message": {"content": json.dumps({
                "title": "Generated title", "description": "Generated description",
                "tags": ["engineering", "automation"], "hashtags": ["#Engineering", "#BuildLog"]
            })}}]}).encode()
    monkeypatch.setattr(metadata, "DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(metadata.urllib.request, "urlopen", lambda *a, **k: FakeResponse())
    result = metadata.generate_metadata("Original", "Context #SourceOriginal #FYP")
    assert result["title"] == "Generated title"
    assert "#Engineering" in result["description"]
    assert result["hashtags"][:2] == ["#SourceOriginal", "#FYP"]
    assert "#SourceOriginal" in result["description"]
    assert "#FYP" in result["description"]
    assert "automation" in result["tags"]
