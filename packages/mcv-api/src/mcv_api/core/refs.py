from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator, model_validator

from .errors import InvalidReferenceError

_MEDIA_ENTRY_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")
_COURSE_COLLECTION_TYPES = frozenset({"playlist", "media-gallery"})


class ResourceType(StrEnum):
    MATERIAL = "material"
    ASSIGNMENT = "assignment"
    ANNOUNCEMENT = "announcement"
    MEETING = "meeting"
    PLAYLIST = "playlist"
    MEDIA_GALLERY = "media-gallery"
    MEDIA = "media"


class ResourceRef(BaseModel):
    """Canonical address for a dereferenceable MyCourseVille resource."""

    resource_type: ResourceType
    cv_cid: int = Field(gt=0)
    item_id: int | str | None = Field(default=None)

    @field_validator("item_id", mode="before")
    @classmethod
    def reject_bool_item_id(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Item id cannot be a boolean.")
        return value

    @model_validator(mode="after")
    def validate_item_id(self) -> ResourceRef:
        if self.resource_type in (ResourceType.PLAYLIST, ResourceType.MEDIA_GALLERY):
            if self.item_id is not None:
                raise ValueError(f"{self.resource_type.value} references do not accept an item id.")
        elif self.resource_type is ResourceType.MEDIA:
            if not isinstance(self.item_id, str) or not _MEDIA_ENTRY_ID_RE.fullmatch(self.item_id):
                raise ValueError("media references require a valid non-empty string entry id.")
        elif (
            self.item_id is None
            or isinstance(self.item_id, bool)
            or not isinstance(self.item_id, int)
            or self.item_id <= 0
        ):
            raise ValueError(
                f"{self.resource_type.value} references require a positive integer item id."
            )
        return self

    @classmethod
    def parse(cls, value: str) -> ResourceRef:
        raw = value.strip()
        if raw.startswith(("http://", "https://")):
            from .urls import parse_mcv_url

            try:
                return parse_mcv_url(raw)
            except (TypeError, ValueError) as exc:
                raise InvalidReferenceError(str(exc), reference=value) from exc
        parts = raw.split(":")
        is_course_collection = (
            len(parts) == 3 and parts[0] == "mcv" and parts[1] in _COURSE_COLLECTION_TYPES
        )
        if not is_course_collection and (len(parts) != 4 or parts[0] != "mcv"):
            raise InvalidReferenceError(
                _invalid_reference_message(value),
                reference=value,
            )
        if not (parts[2].isascii() and parts[2].isdigit()):
            raise InvalidReferenceError(
                _invalid_reference_message(value),
                reference=value,
            )
        try:
            resource_type = ResourceType(parts[1])
            item_id: int | str | None
            if is_course_collection:
                item_id = None
            elif resource_type is ResourceType.MEDIA:
                item_id = parts[3]
            else:
                if not (parts[3].isascii() and parts[3].isdigit()):
                    raise ValueError("Item id must be digits.")
                item_id = int(parts[3])
            return cls(
                resource_type=resource_type,
                cv_cid=int(parts[2]),
                item_id=item_id,
            )
        except (TypeError, ValueError) as exc:
            raise InvalidReferenceError(_invalid_reference_message(value), reference=value) from exc

    def __str__(self) -> str:
        if self.item_id is None:
            return f"mcv:{self.resource_type.value}:{self.cv_cid}"
        return f"mcv:{self.resource_type.value}:{self.cv_cid}:{self.item_id}"


def ref_for_resource(resource: object) -> ResourceRef:
    """Create a canonical ref without importing resource modules at import time."""

    from .resource import AddressableResource

    if not isinstance(resource, AddressableResource):
        raise TypeError(f"Unsupported resource model: {type(resource).__name__}")
    return resource.ref


def _invalid_reference_message(value: str) -> str:
    return (
        f'Invalid resource reference "{value}". Expected '
        "mcv:<resource-type>:<cv_cid>:<item_id>, "
        "mcv:media:<cv_cid>:<entry_id>, "
        "mcv:playlist:<cv_cid>, or "
        "mcv:media-gallery:<cv_cid>."
    )
