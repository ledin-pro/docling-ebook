from __future__ import annotations

from typing import Any, Literal

from docling.datamodel.backend_options import DeclarativeBackendOptions
from pydantic import ConfigDict, Field


class EbookBackendOptions(DeclarativeBackendOptions):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    source_image_mode: Literal["import", "skip"] = "import"
    mobi_backend: Literal["auto", "mobitool", "calibre"] = "auto"
    include_cover: bool = True
    include_metadata: bool = True
    footnote_mode: Literal["native", "inline"] = "native"
    max_stream_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    parsed_book: Any | None = Field(default=None, exclude=True, repr=False)
    warning_sink: Any | None = Field(default=None, exclude=True, repr=False)
