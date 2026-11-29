from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional, Tuple, List
from collections.abc import Sequence

from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator


ArticleStatus = Literal["draft", "generated", "final"]
ArticleType = Literal["釋經", "神學觀點", "短文", "講稿素材"]


class ArticleMetadata(BaseModel):
    id: str
    name: str
    slug: str
    subtitle: Optional[str] = None
    script_filename: str
    article_filename: str
    created_at: datetime
    updated_at: datetime
    status: ArticleStatus = "draft"
    model: Optional[str] = None
    last_generated_at: Optional[datetime] = None
    summary_markdown: Optional[str] = None
    article_type: Optional[ArticleType] = None
    core_bible_verses: List[str] = Field(default_factory=list)
    source_sermon_ids: List[str] = Field(default_factory=list)
    source_full_article_ids: List[str] = Field(default_factory=list)


class ArticleSummary(BaseModel):
    id: str
    name: str
    slug: str
    subtitle: Optional[str] = None
    status: ArticleStatus
    updated_at: datetime
    created_at: datetime
    model: Optional[str] = None
    summary_markdown: Optional[str] = Field(None, alias="summaryMarkdown")
    article_type: Optional[ArticleType] = Field(None, alias="articleType")
    core_bible_verses: List[str] = Field(default_factory=list, alias="coreBibleVerses")
    source_sermon_ids: List[str] = Field(default_factory=list, alias="sourceSermonIds")
    source_full_article_ids: List[str] = Field(default_factory=list, alias="sourceFullArticleIds")

    model_config = ConfigDict(populate_by_name=True)


class ArticleDetail(ArticleSummary):
    script_markdown: str = Field(..., alias="scriptMarkdown")
    article_markdown: str = Field(..., alias="articleMarkdown")
    prompt_markdown: str = Field(..., alias="promptMarkdown")

    model_config = ConfigDict(populate_by_name=True)


class SaveArticleRequest(BaseModel):
    id: Optional[str] = None
    name: str
    subtitle: Optional[str] = None
    script_markdown: str = Field(..., alias="scriptMarkdown")
    article_markdown: str = Field(..., alias="articleMarkdown")
    status: ArticleStatus = "draft"
    prompt_markdown: Optional[str] = Field(None, alias="promptMarkdown")
    summary_markdown: Optional[str] = Field(None, alias="summaryMarkdown")
    article_type: Optional[ArticleType] = Field(None, alias="articleType")
    core_bible_verses: List[str] = Field(default_factory=list, alias="coreBibleVerses")
    source_sermon_ids: List[str] = Field(default_factory=list, alias="sourceSermonIds")
    source_full_article_ids: List[str] = Field(default_factory=list, alias="sourceFullArticleIds")

    model_config = ConfigDict(populate_by_name=True)


class SaveArticleResponse(ArticleDetail):
    pass


class GenerateArticleRequest(BaseModel):
    script_markdown: Optional[str] = Field(None, alias="scriptMarkdown")
    prompt_markdown: Optional[str] = Field(None, alias="promptMarkdown")

    model_config = ConfigDict(populate_by_name=True)


class GenerateArticleResponse(BaseModel):
    article_markdown: str = Field(..., alias="articleMarkdown")
    status: ArticleStatus
    model: Optional[str] = None
    generated_at: datetime = Field(..., alias="generatedAt")

    model_config = ConfigDict(populate_by_name=True)


class GenerateSummaryResponse(BaseModel):
    summary_markdown: str = Field(..., alias="summaryMarkdown")
    model: Optional[str] = None
    generated_at: datetime = Field(..., alias="generatedAt")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipSourceLink(BaseModel):
    label: str = ""
    url: str = ""


class FellowshipEntry(BaseModel):
    date: str
    host: Optional[str] = None
    title: Optional[str] = None
    series: Optional[str] = None
    sequence: Optional[int] = None
    source_links: List[FellowshipSourceLink] = Field(default_factory=list, alias="sourceLinks")
    summary: Optional[str] = None
    key_learnings: List[str] = Field(default_factory=list, alias="keyLearnings")
    audience_questions: List[str] = Field(default_factory=list, alias="audienceQuestions")
    audience_sharings: List[str] = Field(default_factory=list, alias="audienceSharings")
    leader_responses: List[str] = Field(default_factory=list, alias="leaderResponses")
    key_learnings_generated_at: Optional[datetime] = Field(None, alias="keyLearningsGeneratedAt")
    email_subject: Optional[str] = Field(None, alias="emailSubject")
    email_body_html: Optional[str] = Field(None, alias="emailBodyHtml")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipPublicEntry(BaseModel):
    date: str
    iso_date: str = Field(..., alias="isoDate")
    host: Optional[str] = None
    title: Optional[str] = None
    series: Optional[str] = None
    sequence: Optional[int] = None
    source_links: List[FellowshipSourceLink] = Field(default_factory=list, alias="sourceLinks")
    summary: Optional[str] = None
    key_learnings: List[str] = Field(default_factory=list, alias="keyLearnings")
    audience_questions: List[str] = Field(default_factory=list, alias="audienceQuestions")
    audience_sharings: List[str] = Field(default_factory=list, alias="audienceSharings")
    leader_responses: List[str] = Field(default_factory=list, alias="leaderResponses")
    has_documents: bool = Field(False, alias="hasDocuments")
    document_count: int = Field(0, alias="documentCount")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipLearningContent(BaseModel):
    summary: str = ""
    key_learnings: List[str] = Field(default_factory=list, alias="keyLearnings")
    audience_questions: List[str] = Field(default_factory=list, alias="audienceQuestions")
    audience_sharings: List[str] = Field(default_factory=list, alias="audienceSharings")
    leader_responses: List[str] = Field(default_factory=list, alias="leaderResponses")
    generated_at: Optional[datetime] = Field(None, alias="generatedAt")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipEmailResult(BaseModel):
    date: str
    recipients: List[str]
    subject: str
    dry_run: bool = Field(False, alias="dryRun")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipEmailContent(BaseModel):
    subject: str = ""
    html: str = ""


class FellowshipDocument(BaseModel):
    name: str
    url: str
    size: int
    modified_at: datetime = Field(..., alias="modifiedAt")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipAnalysisAsset(BaseModel):
    name: str
    source: str = "local"
    kind: str = "document"
    url: Optional[str] = None
    size: Optional[int] = None
    modified_at: Optional[datetime] = Field(None, alias="modifiedAt")
    drive_file_id: Optional[str] = Field(None, alias="driveFileId")
    mime_type: Optional[str] = Field(None, alias="mimeType")
    usable: bool = True
    reason: Optional[str] = None
    # Stable id for choosing this file: "local:<relative path>" or "drive:<file id>".
    key: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class FellowshipAnalysisSources(BaseModel):
    """The owner's choice per slot: None = automatic, "none" = do not use, else an asset key."""

    pptx: Optional[str] = None
    transcript: Optional[str] = None
    recording: Optional[str] = None


class FellowshipAnalysisAssets(BaseModel):
    date: str
    pptx: Optional[FellowshipAnalysisAsset] = None
    transcript: Optional[FellowshipAnalysisAsset] = None
    recording: Optional[FellowshipAnalysisAsset] = None
    empty_chat: Optional[FellowshipAnalysisAsset] = Field(None, alias="emptyChat")
    candidates: List[FellowshipAnalysisAsset] = Field(default_factory=list)
    messages: List[str] = Field(default_factory=list)
    sources: FellowshipAnalysisSources = Field(default_factory=FellowshipAnalysisSources)

    model_config = ConfigDict(populate_by_name=True)


class FellowshipInteraction(BaseModel):
    kind: str
    speaker: str = ""
    timestamp_start: Optional[str] = Field(None, alias="timestampStart")
    timestamp_end: Optional[str] = Field(None, alias="timestampEnd")
    text: str = ""
    summary: str = ""

    model_config = ConfigDict(populate_by_name=True)


class FellowshipAnalysisContent(BaseModel):
    theme: str = ""
    central_message: str = Field("", alias="centralMessage")
    bible_passage: str = Field("", alias="biblePassage")
    outline: List[str] = Field(default_factory=list)
    key_points: List[str] = Field(default_factory=list, alias="keyPoints")
    interactions: List[FellowshipInteraction] = Field(default_factory=list)
    applications: List[str] = Field(default_factory=list)
    discussion_questions: List[str] = Field(default_factory=list, alias="discussionQuestions")
    markdown: str = ""
    generated_at: Optional[datetime] = Field(None, alias="generatedAt")

    model_config = ConfigDict(populate_by_name=True)


class FellowshipAnalysisJob(BaseModel):
    job_id: str = Field(..., alias="jobId")
    date: str
    status: str
    message: str = ""
    result_document_name: Optional[str] = Field(None, alias="resultDocumentName")
    error: Optional[str] = None
    content: Optional[FellowshipAnalysisContent] = None

    model_config = ConfigDict(populate_by_name=True)


SongSource = Literal["custom", "hymnal"]
SundayWorkerRole = Literal["司會", "領詩", "證道講員", "讀經經文", "司琴", "後台"]


class SundaySong(BaseModel):
    id: str
    title: str
    source: SongSource = "custom"
    lyrics_markdown: Optional[str] = Field(None, alias="lyricsMarkdown")
    hymn_link: Optional[str] = Field(None, alias="hymnLink")
    hymnal_index: Optional[int] = Field(None, alias="hymnalIndex")

    model_config = ConfigDict(populate_by_name=True)


class SundaySongCreate(BaseModel):
    title: str
    source: SongSource = "custom"
    lyrics_markdown: Optional[str] = Field(None, alias="lyricsMarkdown")
    hymn_link: Optional[str] = Field(None, alias="hymnLink")
    hymnal_index: Optional[int] = Field(None, alias="hymnalIndex")

    model_config = ConfigDict(populate_by_name=True)


class UnavailableDateRange(BaseModel):
    start_date: str = Field(..., alias="startDate")
    end_date: str = Field(..., alias="endDate")

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _normalize_date(cls, value):
        if value is None:
            raise ValueError("Unavailable date is required")
        text = str(value).strip()
        if not text:
            raise ValueError("Unavailable date is required")
        return text

    @field_validator("start_date", "end_date")
    @classmethod
    def _validate_format(cls, value: str) -> str:
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("Unavailable dates must use YYYY-MM-DD format") from exc
        return value

    @model_validator(mode="after")
    def _validate_order(self):
        start = datetime.strptime(self.start_date, "%Y-%m-%d")
        end = datetime.strptime(self.end_date, "%Y-%m-%d")
        if end < start:
            raise ValueError("Unavailable date range end must be after start date")
        return self

    def contains(self, date: str) -> bool:
        try:
            target = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            return False
        start = datetime.strptime(self.start_date, "%Y-%m-%d")
        end = datetime.strptime(self.end_date, "%Y-%m-%d")
        return start <= target <= end


class SundayWorker(BaseModel):
    name: str
    email: Optional[str] = None
    unavailable_ranges: List[UnavailableDateRange] = Field(
        default_factory=list, alias="unavailableRanges"
    )
    preferred_roles: List[SundayWorkerRole] = Field(default_factory=list, alias="preferredRoles")

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _upgrade_legacy(cls, data):
        if isinstance(data, dict):
            if "unavailableRanges" not in data:
                legacy = data.get("unavailable_dates") or data.get("unavailableDates")
                if legacy:
                    ranges = []
                    for value in legacy:
                        text = str(value).strip()
                        if not text:
                            continue
                        ranges.append({"startDate": text, "endDate": text})
                    if ranges:
                        data = dict(data)
                        data["unavailableRanges"] = ranges
            if "preferredRoles" not in data:
                legacy_roles = (
                    data.get("preferred_roles")
                    or data.get("preferredRole")
                    or data.get("preferred_role")
                )
                if legacy_roles:
                    data = dict(data)
                    data["preferredRoles"] = legacy_roles
        return data

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("Worker name is required")
        return name

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value):
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("preferred_roles", mode="before")
    @classmethod
    def _normalize_preferred_roles(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            items = [value]
        elif isinstance(value, Sequence):
            items = list(value)
        else:
            raise ValueError("Preferred roles must be a list")

        normalized: list[str] = []
        seen: set[str] = set()
        for item in items:
            text = str(item).strip()
            if not text or text in seen:
                continue
            normalized.append(text)
            seen.add(text)
        return normalized

    def is_available_on(self, date: Optional[str]) -> bool:
        if not date:
            return True
        target = date.strip()
        if not target:
            return True
        return all(not range_.contains(target) for range_ in self.unavailable_ranges)


class SundayServiceEmailResult(BaseModel):
    date: str
    recipients: List[str]
    ppt_filename: str = Field(..., alias="pptFilename")
    subject: str
    dry_run: bool = Field(False, alias="dryRun")

    model_config = ConfigDict(populate_by_name=True)


class SundayServiceEntry(BaseModel):
    date: str
    presider: Optional[str] = None
    worship_leader: Optional[str] = Field(None, alias="worshipLeader")
    pianist: Optional[str] = None
    technical_support: Optional[str] = Field(None, alias="technicalSupport")
    scripture: List[str] = Field(default_factory=list)
    sermon_speaker: Optional[str] = Field(None, alias="sermonSpeaker")
    sermon_title: Optional[str] = Field(None, alias="sermonTitle")
    hymn: Optional[str] = None
    hymn_index: Optional[int] = Field(None, alias="hymnIndex")
    hymn_youtube_url: Optional[str] = Field(None, alias="hymnYoutubeUrl")
    response_hymn_youtube_url: Optional[str] = Field(None, alias="responseHymnYoutubeUrl")
    hymn_notes: Optional[str] = Field(None, alias="hymnNotes")
    response_hymn_notes: Optional[str] = Field(None, alias="responseHymnNotes")
    response_hymn: Optional[str] = Field(None, alias="responseHymn")
    response_hymn_index: Optional[int] = Field(None, alias="responseHymnIndex")
    announcements_markdown: Optional[str] = Field("", alias="announcementsMarkdown")
    health_prayer_markdown: Optional[str] = Field("", alias="health_prayer_markdown")
    donation_amount: Optional[float] = Field(None, alias="donationAmount")
    scripture_readers: List[str] = Field(default_factory=list, alias="scriptureReaders")
    hold_holy_communion: bool = Field(False, alias="holdHolyCommunion")
    final_ppt_filename: Optional[str] = Field(None, alias="finalPptFilename")
    email_body_html: Optional[str] = Field(None, alias="emailBodyHtml")

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("hymn_youtube_url", "response_hymn_youtube_url", mode="before")
    @classmethod
    def _youtube_url(cls, value):
        from backend.sunday_video import youtube_url
        return youtube_url(value)

    @field_validator("scripture", mode="before")
    @classmethod
    def _normalize_scripture(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            parts = [part.strip() for part in value.split(",")]
        elif isinstance(value, Sequence):
            parts = []
            for item in value:
                if item is None:
                    continue
                parts.append(str(item).strip())
        else:
            return value

        normalized: list[str] = []
        seen: set[str] = set()
        for part in parts:
            if not part:
                continue
            if part in seen:
                continue
            normalized.append(part)
            seen.add(part)
        return normalized


class SundayServiceUpdate(SundayServiceEntry):
    original_scripture: Optional[List[str]] = Field(None, alias="originalScripture")


class SundayServiceResources(BaseModel):
    displayLabels: dict[str, str] = Field(default_factory=dict)
    workers: List[SundayWorker] = Field(default_factory=list)
    songs: List[SundaySong] = Field(default_factory=list)
    technicalSupportOrder: list[str] = Field(default_factory=list)


class SundayServiceEmailBody(BaseModel):
    html: str = ""


class HymnMetadata(BaseModel):
    index: int
    title: str
    link: Optional[str] = None
    lyrics_url: Optional[str] = Field(None, alias="lyricsUrl")

    model_config = ConfigDict(populate_by_name=True)


class GenerateHymnLyricsRequest(BaseModel):
    title: str


class GenerateHymnLyricsResponse(BaseModel):
    lyrics_markdown: str = Field(..., alias="lyricsMarkdown")

    model_config = ConfigDict(populate_by_name=True)


class DepthOfFaithEpisode(BaseModel):
    id: str
    title: str
    description: str
    audio_filename: Optional[str] = Field(None, alias="audioFilename")
    scripture: Optional[str] = None
    duration: Optional[str] = None
    published_at: Optional[str] = Field(None, alias="publishedAt")

    model_config = ConfigDict(populate_by_name=True)


class DepthOfFaithEpisodeCreate(BaseModel):
    id: Optional[str] = None
    title: str
    description: str
    audio_filename: Optional[str] = Field(None, alias="audioFilename")
    scripture: Optional[str] = None
    duration: Optional[str] = None
    published_at: Optional[str] = Field(None, alias="publishedAt")

    model_config = ConfigDict(populate_by_name=True)


class DepthOfFaithEpisodeUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    audio_filename: Optional[str] = Field(None, alias="audioFilename")
    scripture: Optional[str] = None
    duration: Optional[str] = None
    published_at: Optional[str] = Field(None, alias="publishedAt")

    model_config = ConfigDict(populate_by_name=True)


class DepthOfFaithAudioUploadResponse(BaseModel):
    filename: str


class SermonSeries(BaseModel):
    id: str
    title: Optional[str] = None
    summary: Optional[str] = None
    topics: Optional[str] = None
    keypoints: Optional[str] = None
    sermons: list[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class PromptResponse(BaseModel):
    prompt_markdown: str = Field(..., alias="promptMarkdown")

    model_config = ConfigDict(populate_by_name=True)


class UpdatePromptRequest(BaseModel):
    prompt_markdown: str = Field(..., alias="promptMarkdown")

    model_config = ConfigDict(populate_by_name=True)


class SurmonSlideAsset(BaseModel):
    id: str
    image: str
    image_url: str
    timestamp_seconds: Optional[float] = None
    average_rgb: Optional[Tuple[int, int, int]] = None
    extracted_text: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class SubtitleInsertion(BaseModel):
    after_index: str = Field(..., alias="afterIndex")
    text: str
    level: int

    model_config = ConfigDict(populate_by_name=True)


class GenerateSubtitlesRequest(BaseModel):
    paragraphs: List[dict]
    user_id: Optional[str] = None
    #: Which sermon these paragraphs belong to, so the model call this triggers
    #: files a `pipeline_runs` row under the same key the pipeline uses for it.
    #: Optional because the response contract is what callers depend on; a
    #: request without it still works and is recorded as unnamed.
    item: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class MicroSermon(BaseModel):
    id: str
    title: str
    series: Optional[str] = None
    series_number: Optional[int] = Field(None, alias="seriesNumber")
    youtube_url: str = Field("", alias="youtubeUrl")
    intro: Optional[str] = None
    description: str = ""
    tag: Optional[str] = None
    is_featured: bool = Field(False, alias="isFeatured")
    published_at: Optional[str] = Field(None, alias="publishedAt")

    model_config = ConfigDict(populate_by_name=True)


class MicroSermonCreate(BaseModel):
    id: Optional[str] = None
    title: str
    series: Optional[str] = None
    series_number: Optional[int] = Field(None, alias="seriesNumber")
    youtube_url: str = Field("", alias="youtubeUrl")
    intro: Optional[str] = None
    description: str = ""
    tag: Optional[str] = None
    is_featured: bool = Field(False, alias="isFeatured")
    published_at: Optional[str] = Field(None, alias="publishedAt")

    model_config = ConfigDict(populate_by_name=True)


class MicroSermonUpdate(BaseModel):
    title: Optional[str] = None
    series: Optional[str] = None
    series_number: Optional[int] = Field(None, alias="seriesNumber")
    youtube_url: Optional[str] = Field(None, alias="youtubeUrl")
    intro: Optional[str] = None
    description: Optional[str] = None
    tag: Optional[str] = None
    is_featured: Optional[bool] = Field(None, alias="isFeatured")
    published_at: Optional[str] = Field(None, alias="publishedAt")

    model_config = ConfigDict(populate_by_name=True)
