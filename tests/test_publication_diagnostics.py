import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from domain import AiJobState, AiJobType, Category, ContentRunState
from openai_service import OpenAIRequestError, _payload
from repositories import MemoryRepository
from schedule import PublishingSlot
from scheduled_content import ScheduledContentRunner
from tests.test_app import login, make_panel
from tests.test_pipeline import FakeGemini, make_news as worker_news
from tests.test_scheduled_content import NOW, RecordingGemini, make_news, make_runner
from worker import AiWorker


def quota_error():
    response = httpx.Response(429, json={
        "error": {"type": "insufficient_quota", "message": "private upstream message"}
    })
    with pytest.raises(OpenAIRequestError) as caught:
        _payload(response)
    return caught.value


@pytest.mark.asyncio
async def test_exhausted_quota_preserves_count_and_stops_before_image(tmp_path):
    gemini = RecordingGemini()
    gemini.failures = [quota_error()]

    async def no_retry(seconds):
        pytest.fail("Quota errors must not be retried")

    runner, repo, _, _, images = make_runner(
        tmp_path, [make_news(1)], gemini=gemini, sleeper=no_retry
    )
    run = await runner.run_slot(PublishingSlot(12, Category.AI), NOW)
    assert run.state is ContentRunState.FAILED
    assert run.error.startswith("Haber seçimi ve metin üretimi · OpenAI HTTP 429")
    assert "insufficient_quota" in run.error
    assert "private upstream message" not in run.error
    assert gemini.calls == 1 and not images.calls
    assert (await repo.latest_batch())["found_count"] == 1


@pytest.mark.parametrize("response", [
    httpx.Response(429, json={"error": {"code": "rate_limit_exceeded", "message": "private"}}),
    httpx.Response(429, text="private"),
])
def test_temporary_or_unknown_limits_remain_retryable(response):
    error = OpenAIRequestError.from_response(response)
    assert ScheduledContentRunner._is_retryable(error)
    assert "private" not in str(error)
    assert ("rate_limit_exceeded" in str(error)) == ("rate_limit_exceeded" in response.text)


@pytest.mark.asyncio
async def test_worker_does_not_requeue_exhausted_quota():
    repo = MemoryRepository()
    record = await repo.insert_news(1, worker_news(Category.AI, 1))
    job = await repo.enqueue_job(record.id, AiJobType.SCORE)
    gemini = FakeGemini()
    gemini.fail_with = quota_error()
    await AiWorker(repo, gemini, worker_id="test", now=lambda: NOW).run_once()
    assert (await repo.get_job(job.id)).state is AiJobState.FAILED


def test_dashboard_separates_scheduled_and_manual_failures_without_raw_errors():
    client, repo, _ = make_panel()
    now = datetime.now(ZoneInfo("Europe/Istanbul"))
    for key, message in [
        ("planned", "OpenAI HTTP 429: private upstream message"),
        ("test:manual", f"Görsel üretimi · {quota_error()}"),
    ]:
        run = asyncio.run(repo.claim_content_run(key, now, Category.AI))
        asyncio.run(repo.fail_content_run(run.id, message))

    with client:
        login(client)
        html = client.get("/").text
    assert html.count('class="run-alert status-failed"') == 2
    assert "Planlı yayın · İçerik hazırlanamadı" in html
    assert "Manuel test · İçerik hazırlanamadı" in html
    assert "Eski kayıtta ayrıntı yok" in html
    assert "Görsel üretimi · OpenAI HTTP 429" in html
    assert "insufficient_quota" in html
    assert "private upstream message" not in html
