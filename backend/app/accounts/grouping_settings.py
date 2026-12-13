"""Student grouping settings that administrators can change from the web."""

import json
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Account, SystemSetting
from app.db.utc import utc_now

GroupingMode = Literal["auto", "manual"]
MODE_KEY = "student_grouping_mode"
SIZE_KEY = "student_subgroup_max_size"
COURSE_SIZES_KEY = "student_subgroup_course_sizes"
TRANSFERS_KEY = "student_transfers_enabled"
APPROVAL_KEY = "student_transfers_need_approval"
KEYS = (MODE_KEY, SIZE_KEY, COURSE_SIZES_KEY, TRANSFERS_KEY, APPROVAL_KEY)
ROSTER_KEY = "student_roster_enabled"
MAX_SUBGROUP_SIZE = 500


def roster_setting(value: str | None, settings) -> bool:
    """The stored switch (JSON text); unset or unreadable uses STRICT_STUDENT_GROUPS."""
    if value is not None:
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, bool):
            return parsed
    return settings.strict_student_groups


def roster_enabled(db: Session, settings) -> bool:
    """Whether student rosters are on: the admin's choice, else STRICT_STUDENT_GROUPS.

    Always re-read, so a caller holding the write lock sees a switch committed after
    its session first loaded the row.
    """
    row = db.get(SystemSetting, ROSTER_KEY, populate_existing=True)
    return roster_setting(row.value if row else None, settings)


def save_roster_enabled(db: Session, actor: Account, enabled: bool) -> None:
    row = db.get(SystemSetting, ROSTER_KEY)
    if row is None:
        row = SystemSetting(key=ROSTER_KEY)
        db.add(row)
    row.value = json.dumps(enabled)
    row.updated_by = actor.id
    row.updated_at = utc_now()


def _valid_size(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= MAX_SUBGROUP_SIZE
    )


@dataclass(frozen=True)
class GroupingConfig:
    grouping_mode: GroupingMode
    subgroup_max_size: int
    course_sizes: dict[int, int] = field(default_factory=dict)
    transfers_enabled: bool = True
    transfers_need_approval: bool = True
    customized: bool = False

    def size_for(self, course_id: int) -> int:
        return self.course_sizes.get(course_id, self.subgroup_max_size)

    def data(self) -> dict:
        return {
            "grouping_mode": self.grouping_mode,
            "subgroup_max_size": self.subgroup_max_size,
            # JSON object keys are strings; the client sends them back the same way.
            "course_sizes": {
                str(course): size for course, size in sorted(self.course_sizes.items())
            },
            "transfers_enabled": self.transfers_enabled,
            "transfers_need_approval": self.transfers_need_approval,
            "customized": self.customized,
        }

    def audit_values(self) -> dict:
        values = self.data()
        values.pop("customized")
        return values


def _stored(db: Session) -> dict[str, object]:
    values = {}
    for row in db.scalars(select(SystemSetting).where(SystemSetting.key.in_(KEYS))):
        try:
            values[row.key] = json.loads(row.value)
        except ValueError:
            continue
    return values


def _course_sizes(value: object) -> dict[int, int] | None:
    if not isinstance(value, dict):
        return None
    sizes = {}
    for key, size in value.items():
        if not (isinstance(key, str) and key.isdecimal() and _valid_size(size)):
            return None
        sizes[int(key)] = size
    return sizes


def grouping_config(db: Session, settings) -> GroupingConfig:
    """Database values win; anything missing or invalid uses the environment."""
    stored = _stored(db)
    mode = stored.get(MODE_KEY)
    size = stored.get(SIZE_KEY)
    sizes = _course_sizes(stored.get(COURSE_SIZES_KEY))
    transfers = stored.get(TRANSFERS_KEY)
    approval = stored.get(APPROVAL_KEY)
    valid_mode = mode in ("auto", "manual")
    valid_size = _valid_size(size)
    return GroupingConfig(
        grouping_mode=mode if valid_mode else "auto",
        subgroup_max_size=size if valid_size else settings.student_subgroup_max_size,
        course_sizes=sizes or {},
        transfers_enabled=transfers if isinstance(transfers, bool) else True,
        transfers_need_approval=approval if isinstance(approval, bool) else True,
        customized=valid_mode
        or valid_size
        or bool(sizes)
        or isinstance(transfers, bool)
        or isinstance(approval, bool),
    )


def save_grouping_config(
    db: Session,
    actor: Account,
    *,
    grouping_mode: GroupingMode,
    subgroup_max_size: int,
    course_sizes: dict[int, int],
    transfers_enabled: bool,
    transfers_need_approval: bool,
) -> None:
    now = utc_now()
    for key, value in (
        (MODE_KEY, grouping_mode),
        (SIZE_KEY, subgroup_max_size),
        (
            COURSE_SIZES_KEY,
            {str(course): size for course, size in course_sizes.items()},
        ),
        (TRANSFERS_KEY, transfers_enabled),
        (APPROVAL_KEY, transfers_need_approval),
    ):
        row = db.get(SystemSetting, key)
        if row is None:
            row = SystemSetting(key=key)
            db.add(row)
        row.value = json.dumps(value, sort_keys=True)
        row.updated_by = actor.id
        row.updated_at = now
