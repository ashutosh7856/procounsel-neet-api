"""Study-abroad university models (contract: docs/api-reference.md -> "Abroad universities")."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Country = Literal["usa", "uk", "australia", "ireland"]
Level = Literal[
    "Undergraduate", "Postgraduate", "PhD", "Undergraduate pathway", "Postgraduate pathway",
    "Diploma / certificate", "All study levels",
]
RouteType = Literal["direct", "pathway", "online", "india"]
ImageKind = Literal["cover", "gallery", "logo"]
ImageSource = Literal["wikimedia", "upload", "other"]

COUNTRY_NAMES: dict[str, str] = {"usa": "USA", "uk": "UK", "australia": "Australia", "ireland": "Ireland"}
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SLUG_MAX = 120
GALLERY_MAX = 8

# Fields an admin may set with PUT. Everything else is managed by the service.
EDITABLE_FIELDS = (
    "name", "country", "campuses", "levels", "routes", "city", "description", "descriptionSource", "website",
    "founded", "ranking", "tuitionUsdApprox", "coverImage", "gallery", "logo", "active", "dataSources",
)


def _https(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not re.match(r"^https://[^\s/]+\.[^\s]+$", value):
        raise ValueError(f"{field} must be an https:// URL")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Route(_Strict):
    type: RouteType
    via: str | None = Field(default=None, max_length=160)
    levels: list[Level] = Field(default_factory=list, max_length=7)


class Ranking(_Strict):
    source: str = Field(min_length=1, max_length=80, description='e.g. "QS World University Rankings"')
    rank: int = Field(ge=1, le=5000)
    year: int = Field(ge=1990, le=2100)


class Image(_Strict):
    """A displayed image. Images from Wikimedia Commons or any other third party MUST carry ``credit`` and
    ``license`` (and ``sourceUrl``) - the website shows them as attribution. Our own uploads (``source:
    "upload"``) may leave them empty."""

    url: str = Field(max_length=600)
    thumbUrl: str | None = Field(default=None, max_length=600, description="smaller copy (≈640px) for cards")
    source: ImageSource = "upload"
    credit: str | None = Field(default=None, max_length=200, description='author, e.g. "Chris Light"')
    license: str | None = Field(default=None, max_length=80, description='e.g. "CC BY-SA 4.0"')
    licenseUrl: str | None = Field(default=None, max_length=300)
    sourceUrl: str | None = Field(default=None, max_length=600, description="Commons file page / original page")
    caption: str | None = Field(default=None, max_length=200)
    width: int | None = Field(default=None, ge=1, le=20000)
    height: int | None = Field(default=None, ge=1, le=20000)

    @field_validator("url", "thumbUrl", "licenseUrl", "sourceUrl")
    @classmethod
    def _urls(cls, value: str | None, info: Any) -> str | None:
        return _https(value, info.field_name)

    @model_validator(mode="after")
    def _attribution(self) -> "Image":
        if self.source != "upload" and not (self.credit and self.license and self.sourceUrl):
            raise ValueError("third-party images need credit, license and sourceUrl")
        return self


class TextSource(_Strict):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(max_length=600)
    license: str | None = Field(default=None, max_length=80)
    licenseUrl: str | None = Field(default=None, max_length=300)

    @field_validator("url", "licenseUrl")
    @classmethod
    def _urls(cls, value: str | None, info: Any) -> str | None:
        return _https(value, info.field_name)


class DataSource(_Strict):
    kind: str = Field(min_length=1, max_length=40, description='e.g. "seed", "wikidata", "wikipedia", "manual"')
    name: str = Field(min_length=1, max_length=120)
    url: str | None = Field(default=None, max_length=600)
    license: str | None = Field(default=None, max_length=80)
    retrievedAt: str | None = Field(default=None, max_length=40)


class UniversityWrite(_Strict):
    """``PUT /admin/universities/{slug}`` body: only the fields sent are changed (``null`` clears an optional
    field). Creating a new university needs at least ``name`` and ``country``."""

    name: str | None = Field(default=None, min_length=2, max_length=200)
    country: Country | None = None
    campuses: list[str] | None = Field(default=None, max_length=20)
    levels: list[Level] | None = Field(default=None, max_length=7)
    routes: list[Route] | None = Field(default=None, max_length=20)
    city: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=5000)
    descriptionSource: TextSource | None = None
    website: str | None = Field(default=None, max_length=300)
    founded: int | None = Field(default=None, ge=1000, le=2100)
    ranking: Ranking | None = None
    tuitionUsdApprox: int | None = Field(default=None, ge=0, le=500000, description="per year, approximate, USD")
    coverImage: Image | None = None
    gallery: list[Image] | None = Field(default=None, max_length=GALLERY_MAX)
    logo: Image | None = None
    active: bool | None = None
    dataSources: list[DataSource] | None = Field(default=None, max_length=20)

    @field_validator("campuses")
    @classmethod
    def _campuses(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        out = [c.strip() for c in value if isinstance(c, str) and c.strip()]
        if any(len(c) > 120 for c in out):
            raise ValueError("campus names are at most 120 characters")
        return out

    @field_validator("website")
    @classmethod
    def _website(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.match(r"^https?://[^\s/]+\.[^\s]+$", value.strip()):
            raise ValueError("website must be an http(s):// URL")
        return value.strip()


# ---------------------------------------------------------------- responses
class ImageOut(BaseModel):
    url: str
    thumbUrl: str | None = None
    source: str | None = None
    credit: str | None = None
    license: str | None = None
    licenseUrl: str | None = None
    sourceUrl: str | None = None
    caption: str | None = None
    width: int | None = None
    height: int | None = None


class UniversitySummary(BaseModel):
    slug: str
    seedSlug: str
    name: str
    country: str
    countryName: str
    city: str | None = None
    campuses: list[str] = []
    levels: list[str] = []
    routeTypes: list[str] = []
    ranking: Ranking | None = None
    coverImage: ImageOut | None = None
    logoUrl: str | None = None


class UniversityList(BaseModel):
    items: list[UniversitySummary]
    total: int
    nextCursor: str | None = None


class UniversityAdminSummary(UniversitySummary):
    active: bool = True


class UniversityAdminList(BaseModel):
    items: list[UniversityAdminSummary]
    total: int
    nextCursor: str | None = None


class UniversityDetail(UniversitySummary):
    routes: list[Route] = []
    description: str | None = None
    descriptionSource: TextSource | None = None
    website: str | None = None
    founded: int | None = None
    tuitionUsdApprox: int | None = None
    gallery: list[ImageOut] = []
    logo: ImageOut | None = None
    dataSources: list[DataSource] = []
    updatedAt: str | None = None


class UniversityAdmin(UniversityDetail):
    active: bool = True
    wikidataId: str | None = None
    adminEdited: list[str] = []
    createdAt: str | None = None
    updatedBy: str | None = None


class CountryCount(BaseModel):
    id: str
    name: str
    count: int


class CountryList(BaseModel):
    countries: list[CountryCount]
    total: int


class ImageUploadOut(BaseModel):
    kind: ImageKind
    url: str
    path: str
    contentType: str
    size: int
    attached: bool
    image: ImageOut


class DeleteOut(BaseModel):
    slug: str
    deleted: Literal["soft", "hard"]
