"""Application copy budgets and validation shared by generation and editing."""

import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Metric(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=40)
    context: str = Field(min_length=1, max_length=320)


Highlight = Annotated[str, Field(min_length=1, max_length=320)]
Tag = Annotated[str, Field(min_length=1, max_length=40)]


class BlogMeta(BaseModel):
    """Structured additions to the existing bilingual platform_texts JSON."""
    model_config = ConfigDict(str_strip_whitespace=True)
    tags: list[Tag] = Field(default_factory=list, max_length=8)
    highlights: list[Highlight] = Field(default_factory=list, max_length=3)
    highlights_en: list[Highlight] = Field(default_factory=list, max_length=3)
    metrics: list[Metric] = Field(default_factory=list, max_length=3)
    metrics_en: list[Metric] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def check_translations(self):
        if len(self.highlights) != len(self.highlights_en) or len(self.highlights) not in (0, 3):
            raise ValueError("Öne çıkan bilgiler iki dilde de üç madde olmalı veya boş bırakılmalı")
        if len(self.metrics) != len(self.metrics_en):
            raise ValueError("Ölçümler iki dilde de aynı sayıda olmalı")
        for tr, en in zip(self.metrics, self.metrics_en):
            values = [re.findall(r"\d+(?:\.\d+)*", v.replace(",", ".")) for v in (tr.value, en.value)]
            if not values[0] or values[0] != values[1]:
                raise ValueError("Ölçüm değerleri iki dilde aynı sayıları içermeli")
        for items in (self.highlights, self.highlights_en, self.tags):
            if len(set(item.casefold() for item in items)) != len(items):
                raise ValueError("Yinelenen madde veya etiket")
        if any(re.search(r"https?://|[<>]", value, re.I) for value in self.texts()):
            raise ValueError("Öne çıkan bilgiler, ölçümler ve etiketler düz metin olmalı")
        return self

    def texts(self):
        yield from self.tags
        yield from self.highlights
        yield from self.highlights_en
        for metric in self.metrics + self.metrics_en:
            yield from (metric.label, metric.value, metric.context)


LIMITS = {"x": 280, "threads": 500, "instagram": 1800}
BLOG_LIMITS = {"blog_title": 160, "blog_description": 170, "blog_text": 14000}
BLOG_EN_LIMITS = {"blog_title_en": 160, "blog_description_en": 170, "blog_text_en": 14000}
FOLLOWUP_LIMITS = {"x_followups": (280, 3), "threads_followups": (500, 2)}


def validate_platform_texts(texts):
    texts = dict(texts)
    meta = texts.pop("blog_meta", None)
    if not set(LIMITS).issubset(texts) or set(texts) - set(LIMITS) - set(BLOG_LIMITS) - set(BLOG_EN_LIMITS) - set(FOLLOWUP_LIMITS):
        raise ValueError("X, Threads ve Instagram metinlerinin üçü de gerekli")
    for platform, limit in LIMITS.items():
        if not isinstance(texts[platform], str) or not texts[platform].strip():
            raise ValueError(f"{platform} metni boş olamaz")
        if len(texts[platform]) > limit:
            raise ValueError(f"{platform} metni {limit} karakteri aşamaz")
    for group in (BLOG_LIMITS, BLOG_EN_LIMITS):
        present_blog = set(group).intersection(texts)
        if present_blog and present_blog != set(group):
            raise ValueError("Her dilde blog başlığı, açıklaması ve metni birlikte gerekli")
        for field in present_blog:
            if not isinstance(texts[field], str) or not texts[field].strip():
                raise ValueError(f"{field} boş olamaz")
            if len(texts[field]) > group[field]:
                raise ValueError(f"{field} en fazla {group[field]} karakter olabilir")
    for field, (limit, max_posts) in FOLLOWUP_LIMITS.items():
        if field not in texts:
            continue
        if not isinstance(texts[field], str) or not texts[field].strip():
            raise ValueError(f"{field} boş olamaz")
        posts = split_followups(texts[field])
        if len(posts) > max_posts or any(len(post) > limit for post in posts):
            raise ValueError(f"{field}: en fazla {max_posts} devam gönderisi, her biri en fazla {limit} karakter olabilir")
    cleaned = {key: value.strip() for key, value in texts.items()}
    if meta is not None:
        cleaned["blog_meta"] = BlogMeta.model_validate(meta).model_dump()
    return cleaned


def content_pack(result):
    """Keep legacy outputs readable while persisting new blog fields together."""
    fields = {"x": result.text, "threads": getattr(result, "threads_text", None), "instagram": getattr(result, "instagram_text", None)}
    for group in (BLOG_LIMITS, BLOG_EN_LIMITS):
        blog = {name: getattr(result, name, None) for name in group}
        if all(blog.values()):
            fields.update(blog)
    for name in FOLLOWUP_LIMITS:
        if getattr(result, name, None):
            fields[name] = getattr(result, name)
    if getattr(result, "blog_meta", None) is not None:
        fields["blog_meta"] = result.blog_meta.model_dump()
    return fields


def split_followups(text):
    return [part.strip() for part in re.split(r"\n\s*\n", text.strip()) if part.strip()]
