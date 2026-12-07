"""Worker calculation for the static pressure reconstruction and line scoring."""
from core.errors import DomainError
from domain import line_switch
from domain.pressure_review import estimate


def run(conn, kind, payload):
    if kind == "reconstruct_seat_pressure":
        return estimate(conn, payload["code"])
    if kind == line_switch.JOB_KIND:
        return line_switch.run_score_job(conn, payload)
    raise DomainError(422, "Unknown seat pad fitting task")
