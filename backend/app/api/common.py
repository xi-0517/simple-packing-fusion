from datetime import datetime, timezone
from fastapi import Request


def envelope(request: Request, data=None, error=None):
    return {
        "data": data,
        "meta": {
            "request_id": getattr(request.state, "request_id", None),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        "error": error,
    }


def file_payload(record):
    return {
        "file_id": record.id, "file_name": record.original_name, "file_type": record.detected_type,
        "extension": record.extension, "size_bytes": record.size_bytes, "sha256": record.sha256,
        "status": record.status, "purpose": record.purpose,
        "customer_id": getattr(record, "customer_id", None),
        "business_category": getattr(record, "business_category", None),
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "expires_at": record.expires_at.isoformat() if record.expires_at else None,
    }


def field_payload(field):
    import json
    value = field.corrected_value if field.corrected_value is not None else (field.normalized_value if field.normalized_value is not None else field.raw_value)
    return {
        "field_id": field.id, "recognition_id": field.recognition_id, "field_code": field.field_code,
        "display_name": field.display_name, "original_label": field.original_label,
        "raw_value": field.raw_value, "normalized_value": field.normalized_value,
        "corrected_value": field.corrected_value, "value": value, "data_type": field.data_type,
        "confidence": {"extraction_score": field.extraction_score, "mapping_score": field.mapping_score,
                       "validation_flags": json.loads(field.validation_flags_json or "[]")},
        "mapping_candidates": json.loads(field.mapping_candidates_json or "[]"),
        "source_location": json.loads(field.source_location_json or "{}"),
        "review_status": field.review_status, "value_origin": field.value_origin,
        "updated_at": field.updated_at.isoformat() if field.updated_at else None,
    }


def template_field_payload(field):
    import json
    return {
        "field_id": field.id, "field_code": field.field_code, "display_name": field.display_name,
        "anchor_type": field.anchor_type, "anchor_payload": json.loads(field.anchor_payload_json or "{}"),
        "required": field.required, "overwrite_policy": field.overwrite_policy,
        "format_policy": field.format_policy, "binding_status": field.binding_status, "current_value": field.current_value,
    }
