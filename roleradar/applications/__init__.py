"""M07B application workspace - shared contracts and ports (task 01, ADR 0010).

This package FREEZES the seam that tasks 04-12 implement and consume. It
contains only typed contracts (Pydantic wire models) and typed ports
(Protocol interfaces) - no routes, no service bodies, no component
implementations. Task 04 implements `IdentityPort`, task 05 implements
`ApplicationServicePort`, task 06 builds the router factory declared in
`ports.py`, and tasks 07-12 consume the TypeScript mirror in
`frontend/src/applications/contracts.ts`.

Durable-state rules (ADR 0010, migration 0009):

- An application is keyed by its own stable private ID, never by a catalog
  identity. `target_handle` is a polymorphic retained-vacancy handle (no FK);
  `anchor_occurrence_id` is the captured occurrence anchor (indexed nullable
  FK, ON DELETE SET NULL). No provider payload, title, URL, generated copy of
  a listing, or inferred skill is ever stored in durable state.
- The draft's evidence snapshot copies ONLY user-authored profile facts
  (stable fact IDs + content). Catalog fields are never copied into
  snapshots. When the anchor is erased the record survives as a private
  unlinked entry: notes, reminder date, status history and the draft
  snapshot remain; no catalog content or link is retained or shown.
- preparing -> applied happens only on explicit owner confirmation; submitted
  statuses accept explicit correction among themselves, never a regression
  into an editable draft. History is append-only, UTC, atomic, and an
  idempotent retry appends no duplicate event.

Error contract: every failure is a typed, sanitized `ApplicationError` whose
`code` and `message` never echo user input, provider content, documents,
notes, tokens or SQL details.
"""

from roleradar.applications.contracts import (
    ApplicationDetail,
    ApplicationListItem,
    ApplicationListOut,
    ApplicationListQuery,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DeleteResult,
    DraftOut,
    DraftPut,
    EducationFact,
    EducationFactInput,
    ExperienceFact,
    ExperienceFactInput,
    FactOverride,
    ProfileFactSnapshot,
    SnapshotOut,
    StatusTransitionRequest,
    TargetIdentityOut,
    UpdateApplicationRequest,
)
from roleradar.applications.ports import (
    ApplicationServicePort,
    IdentityPort,
    ResolvedTarget,
    RoleContext,
    create_applications_router,
)

__all__ = [
    "ApplicationDetail",
    "ApplicationListItem",
    "ApplicationListOut",
    "ApplicationListQuery",
    "ApplicationServicePort",
    "CareerProfileOut",
    "CareerProfilePut",
    "CreateApplicationRequest",
    "DeleteApplicationRequest",
    "DeleteResult",
    "DraftOut",
    "DraftPut",
    "EducationFact",
    "EducationFactInput",
    "ExperienceFact",
    "ExperienceFactInput",
    "FactOverride",
    "IdentityPort",
    "ProfileFactSnapshot",
    "ResolvedTarget",
    "RoleContext",
    "SnapshotOut",
    "StatusTransitionRequest",
    "TargetIdentityOut",
    "UpdateApplicationRequest",
    "create_applications_router",
]
