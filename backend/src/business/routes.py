from fastapi import APIRouter, HTTPException

from src.business.handoff import bench_assignments
from src.config.settings import Session
from src.constants.workflow import Stage
from src.services.runs import require

router = APIRouter(tags=["对讲接头业务"])


@router.get("/domain/bench-routing/{run_id}")
def route_retests(run_id: str):
    with Session() as db:
        run = require(db, run_id)
        if run.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "计算完成后才能分配返检台架。")
        return {"run_id": run.id, **bench_assignments(run.result)}
