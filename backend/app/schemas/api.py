from pydantic import BaseModel, Field
from typing import Any

from app.core.config import settings

#: Hard ceiling for any client-supplied id list. The *effective* batch limit is
#: ``settings.max_recognition_files`` and is re-checked in the route, so lowering
#: the configured value takes effect without editing this schema.
_ID_LIST_CEILING = max(settings.max_recognition_files, 100)


class RecognitionJobCreate(BaseModel):
    file_ids: list[str] = Field(min_length=1, max_length=_ID_LIST_CEILING)
    options: dict[str, Any] = Field(default_factory=lambda: {"detect_doc_type": True, "ocr_mode": "auto", "retain_evidence": True})
    customer_id: str | None = None

class ExtractedFieldPatch(BaseModel):
    value: str | None = None
    field_code: str | None = None
    review_status: str | None = None
    normalized_value: str | None = None

class TemplateFieldCreate(BaseModel):
    display_name: str = Field(min_length=1, max_length=160)
    field_code: str | None = None
    anchor_type: str = "xlsx_cell"
    anchor_payload: dict[str, Any]
    required: bool = False

class TemplateFieldBinding(BaseModel):
    anchor_type: str
    anchor_payload: dict[str, Any]
    required: bool = False
    overwrite_policy: str = "never_by_default"

class FieldMatchesRequest(BaseModel):
    recognition_ids: list[str] = Field(min_length=1)
    template_version_id: str
    options: dict[str, Any] = Field(default_factory=dict)

class SelectedValue(BaseModel):
    template_field_id: str
    # Exactly one of a recognised source field OR a manually typed literal is
    # required. Manual fill lets the reviewer put text the documents never
    # contained; it is validated in the fill route/preview, never by extraction.
    source_field_id: str | None = None
    manual_value: str | None = None
    confirm_overwrite: bool = False

class FillJobCreate(BaseModel):
    template_version_id: str
    source_ids: list[str] = Field(default_factory=list)
    selected_values: list[SelectedValue] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)

class FillPreviewRequest(BaseModel):
    selected_values: list[SelectedValue] | None = None

class ExportCreate(BaseModel):
    format: str | None = None
    confirm: bool = False
    confirmed_overrides: list[str] = Field(default_factory=list)

class DocumentCompareRequest(BaseModel):
    recognition_ids: list[str] = Field(min_length=2, max_length=20)


class TemplateAnchorBinding(BaseModel):
    """One confirmed anchor to create from a discovery suggestion."""

    sheet_name: str
    target_cell: str
    field_code: str | None = None
    display_name: str | None = Field(default=None, max_length=160)
    label: str | None = Field(default=None, max_length=255)
    required: bool = False


class TemplateAnchorAutoBindRequest(BaseModel):
    """Apply discovery results to a template version.

    ``bindings`` is normally an explicit list: the client sends back exactly what
    the user confirmed, so automatic discovery can never write to a template on
    its own. When ``bindings`` is omitted the server falls back to every
    auto-bindable candidate from a fresh analysis of the requested sheets, which
    is convenient for scripts but still requires this explicit call.
    """

    bindings: list[TemplateAnchorBinding] | None = None
    sheet_names: list[str] | None = None
    only_auto_bindable: bool = True
    replace_existing: bool = False
