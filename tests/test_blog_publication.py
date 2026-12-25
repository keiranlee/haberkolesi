"""Offline coverage for both editorial providers, the queue and blog API versions."""
import asyncio
from email import message_from_bytes
from email.policy import default
import json
from pathlib import Path

import httpx
from PIL import Image
import pytest

from domain import Category
from gemini_service import EditorialBatchResult, UnsafeDraftError
from openai_service import _strict_schema
from platform_copy import BlogMeta, content_pack
from publication_clients import BlogClient
from publication_service import article_fields
from social_card import _headline, PADDING, SIZE
from tests.test_app import login, make_panel
from tests.test_gemini_service import FakeTransport, batch_payload, make_record, make_service
from tests.test_publication_service import setup


def metadata():
    return {
        "tags": ["FlashMap", "Qwen"],
        "highlights": ["FlashMap blok üretiyor.", "Qwen ile çalışıyor.", "Tek veri kümesinde denendi."],
        "highlights_en": ["FlashMap produces blocks.", "It works with Qwen.", "It used one dataset."],
        "metrics": [{"value": "6,14×", "label": "Hızlanma", "context": "Qwen üzerinde"}],
        "metrics_en": [{"value": "6.14×", "label": "Speedup", "context": "On Qwen"}],
    }


@pytest.mark.asyncio
async def test_generation_and_regeneration_keep_bilingual_cards():
    article = make_record(2, title="FlashMap Qwen 6.14×", published_minute=2)
    payload = batch_payload()
    payload["evaluations"] = [payload["evaluations"][1]]
    payload["blog_meta"] = metadata()
    article.key_facts = payload["used_facts"]
    transport = FakeTransport(payload, {**payload, "content_type": "news"})
    service = make_service(transport)
    for result in (await service.evaluate_candidates([article]), await service.regenerate_content(article)):
        assert content_pack(result)["blog_meta"] == metadata()
    for request in transport.requests:
        assert "Markdown tablosu" in request["prompt"]
        assert "metrics_en" in request["prompt"]
    schema = _strict_schema(EditorialBatchResult)
    assert "blog_meta" in schema["required"]
    assert schema["$defs"]["Metric"]["additionalProperties"] is False


@pytest.mark.asyncio
async def test_extra_numbers_are_subject_to_the_same_source_check():
    article = make_record(2, title="Yeni model", published_minute=2)
    payload = batch_payload()
    payload["evaluations"] = [payload["evaluations"][1]]
    payload["blog_meta"] = metadata()
    with pytest.raises(UnsafeDraftError, match="Blog contains a number"):
        await make_service(FakeTransport(payload)).evaluate_candidates([article])


@pytest.mark.parametrize("field,value", [
    ("highlights_en", ["Only one."]),
    ("metrics_en", [{"value": "3×", "label": "Speedup", "context": "Qwen"}]),
    ("metrics", [{"value": "6,14×", "label": "Hızlanma", "context": " "}]),
    ("tags", ["<b>AI</b>"]),
    ("tags", ["AI", "ai"]),
])
def test_incomplete_or_invalid_cards_fail_validation(field, value):
    with pytest.raises(ValueError):
        BlogMeta.model_validate({**metadata(), field: value})


def test_approval_preserves_the_structured_fields():
    client, repository, news_id = make_panel()
    copies = {"x": "Özet", "threads": "Threads", "instagram": "Instagram", "blog_meta": metadata()}
    asyncio.run(repository.save_draft(news_id, copies["x"], [], platform_texts=copies))
    with client:
        csrf = login(client)
        assert "6,14×" in client.get(f"/news/{news_id}").text
        response = client.post(f"/news/{news_id}/approve", data={
            "csrf_token": csrf, "edited_text": "Yeni özet", "threads_text": "Threads",
            "instagram_text": "Instagram",
        })
        assert response.status_code == 200
    assert asyncio.run(repository.get_news(news_id)).platform_texts["blog_meta"] == metadata()


@pytest.mark.asyncio
async def test_enriched_queue_publishes_card_and_article_as_separate_files(tmp_path):
    service, news_id, _ = await setup(tmp_path)
    record = service.repository._news[news_id]
    record.platform_texts.update(
        blog_meta=metadata(), blog_description="Açıklama", blog_description_en="Description",
        blog_text="## Sonuçlar\n\n| Model | Hız |\n| --- | --- |\n| Qwen | 6,14× |",
    )
    await service.enqueue(news_id, automatic=True)
    job = await service.store.get(news_id)
    article = job["payload"]["blog"]
    assert article["category"] == "AI" and article["tags"] == ["FlashMap", "Qwen"]
    assert article["descTr"] == "Açıklama" and article["descEn"] == "Description"
    assert article["highlightsTr"] == metadata()["highlights"]
    assert article["metricsEn"] == metadata()["metrics_en"]
    assert article["sourceName"] == "Source" and article["sourceUrl"] == "https://source.test/news"
    assert "<table>" in article["contentTr"]

    card = job["payload"]["social_image_path"]
    with Image.open(card) as social, Image.open(job["payload"]["image_path"]) as original:
        assert social.size == SIZE and social.format == "JPEG"
        assert original.size == (12, 12)
        assert social.getpixel((68, 70))[0] > 170  # brand's orange mark
    async def publish(payload):
        return {"url": "https://devosuit.com/blog/example", "image_url": "https://cdn.test/cover",
                "social_image_url": "https://cdn.test/card"}
    service.blog.publish = publish
    await service.tick()
    assert service.x_client.posts[0][1] == card
    assert service.threads.posts[0][1] == "https://cdn.test/card"


@pytest.mark.asyncio
async def test_frozen_legacy_job_can_resume_without_card(tmp_path):
    service, news_id, _ = await setup(tmp_path)
    await service.enqueue(news_id, automatic=True)
    job = service.store.jobs[news_id]
    del job["payload"]["social_image_path"]
    await service.tick()
    assert service.x_client.posts[0][1] == job["payload"]["image_path"]
    assert service.threads.posts[0][1] == "https://cdn.devosuit.com/news.jpg"


@pytest.mark.parametrize("version", ["1", "2"])
@pytest.mark.asyncio
async def test_blog_negotiates_upload_before_writing_and_checks_its_assets(tmp_path, version):
    service, news_id, _ = await setup(tmp_path)
    await service.enqueue(news_id, automatic=True)
    payload = (await service.store.get(news_id))["payload"]
    cover_url, card_url = "https://cdn.test/cover", "https://cdn.test/card"
    checked = []
    def respond(request):
        if request.url.host == "backend.test":
            if request.method == "GET":
                return httpx.Response(404, headers={"X-Devosuit-News-Version": "2"} if version == "2" else {})
            msg = message_from_bytes(b"Content-Type: " + request.headers["Content-Type"].encode()
                                     + b"\r\n\r\n" + request.content, policy=default)
            parts = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                     for p in msg.iter_parts()}
            body = json.loads(parts["payload"])
            result = {"url": "https://devosuit.com/blog/example", "id": "1", "slug": "example",
                      "imageUrl": cover_url, "isPublished": True}
            if version == "2":
                assert parts["socialImage"] == Path(payload["social_image_path"]).read_bytes()
                assert body["sourceName"] == "Source"
                result["socialImageUrl"] = card_url
            else:
                assert set(parts) == {"image", "payload"}
                assert set(body) == {"slug", "titleTr", "titleEn", "contentTr", "contentEn"}
            return httpx.Response(201, json=result)
        assert "Authorization" not in request.headers
        if request.url.host == "devosuit.com":
            return httpx.Response(200, text='<meta property="og:title"><meta property="og:image">')
        checked.append(str(request.url))
        return httpx.Response(206, headers={"Content-Type": "image/jpeg"})

    client = BlogClient("https://backend.test", "fake", "https://devosuit.com",
                        transport=httpx.MockTransport(respond))
    try:
        result = await client.publish(payload)
        await client.verify(result)
        assert checked == ([cover_url, card_url] if version == "2" else [cover_url])
    finally:
        await client.close()


@pytest.mark.parametrize("url", ["https://user:password@invalid.test/", "https://test.org:xyz/",
                                 "https://test.org/news?access_token=internal"])
def test_only_public_source_links_are_exposed_and_category_falls_back(url):
    record = make_record(2, title="Haber", published_minute=2)
    record.normalized_url = url
    assert article_fields(record, {}) == {"category": Category.AI.value}


@pytest.mark.parametrize("title", ["Yapay zekâ için yeni ölçümler", "W" * 160, "Çığır açan ürün " * 10])
def test_card_headlines_fit_even_with_long_unbroken_names(title):
    lines, font = _headline(title)
    assert 1 <= len(lines) <= 4
    assert all(font.getlength(line) <= SIZE[0] - 2 * PADDING for line in lines)
