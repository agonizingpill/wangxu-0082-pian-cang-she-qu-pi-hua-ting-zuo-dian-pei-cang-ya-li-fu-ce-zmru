"""HTTP interface for blind line validation and the atomic line switch."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from core.access import allow
from core.db import transaction
from domain import line_switch, synthetic

router = APIRouter(tags=["Line switch / blind scoring lines"])


class ValidateInput(BaseModel):
    profile: str = Field(default=synthetic.HULL_PROFILE, min_length=2, max_length=40)
    batch: str = Field(default=synthetic.BATCH_CODE, min_length=2, max_length=60)
    versions: list[str] | None = Field(default=None, max_length=20)


class SwitchInput(BaseModel):
    version: str | None = Field(default=None, max_length=40)
    auto: bool = False
    profile: str = Field(default=synthetic.HULL_PROFILE, min_length=2, max_length=40)
    batch: str = Field(default=synthetic.BATCH_CODE, min_length=2, max_length=60)


@router.get("/line-versions")
def line_versions(profile: str | None = None, _user=Depends(allow())):
    with transaction() as conn:
        return {"versions": line_switch.list_versions(conn, profile)}


@router.get("/blind-batch")
def blind_batch(batch: str = synthetic.BATCH_CODE, _user=Depends(allow())):
    with transaction() as conn:
        return {"batch": batch, "pads": line_switch.list_blind_batch(conn, batch)}


@router.post("/line-switch/blind-validate")
def blind_validate(data: ValidateInput, _user=Depends(allow("operator", "admin"))):
    """Blind-validate candidate empty/loaded lines on the master-labeled batch.

    Blind maps are scored against models fit on calibration references only.
    """
    with transaction() as conn:
        return line_switch.validate(
            conn, profile=data.profile, batch=data.batch, versions=data.versions
        )


@router.post("/line-switch", status_code=201)
def switch_line(data: SwitchInput, user=Depends(allow("admin"))):
    """Submit the line change and the two-state scoring job atomically.

    The job payload pins the chosen version's per-state cutoffs at enqueue time;
    retries reuse that snapshot instead of the currently active line.
    """
    with transaction() as conn:
        return line_switch.submit_switch(
            conn,
            actor=user["username"],
            version=data.version,
            auto=data.auto,
            profile=data.profile,
            batch=data.batch,
        )


@router.get("/line-switch/orders/{order_id}")
def switch_order(order_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return line_switch.order_detail(conn, order_id)


@router.post("/line-switch/orders/{order_id}/retry")
def retry_switch_order(order_id: int, _user=Depends(allow("admin", "operator"))):
    """Re-queue the scoring job; the enqueued line snapshot is unchanged."""
    with transaction() as conn:
        return line_switch.retry_order(conn, order_id)
