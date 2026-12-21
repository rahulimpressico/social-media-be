from pydantic import BaseModel, Field


class BrandProfileData(BaseModel):
    """Fields of the Brand Knowledge Profile. Empty means 'not stated on the website', never a guess."""
    business_description: str = ""
    industry: str = ""
    products_services: list[str] = Field(default_factory=list)
    target_audience: list[str] = Field(default_factory=list)
    brand_positioning: str = ""
    value_propositions: list[str] = Field(default_factory=list)
    key_messaging: list[str] = Field(default_factory=list)
    tone_of_voice: str = ""
    content_themes: list[str] = Field(default_factory=list)
    blog_topics: list[str] = Field(default_factory=list)
    landing_page_notes: list[str] = Field(default_factory=list)
