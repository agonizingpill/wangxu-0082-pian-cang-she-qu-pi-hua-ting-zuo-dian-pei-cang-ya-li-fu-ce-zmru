"""Synthetic bench pressure fields; no vessel safety certification data."""
from domain.synthetic import HULL_PROFILE, calibration_points


def seed(conn):
    conn.execute(
        "INSERT INTO rental_hulls(code,profile,cavity_width_mm,bracket_pitch_mm) "
        "VALUES ('KAYAK-BR7','SEAT-DECK',380,154),('KAYAK-BR8','SEAT-DECK',382,155) ON CONFLICT DO NOTHING"
    )
    conn.execute(
        "INSERT INTO seat_pads(code,width_mm,bracket_pitch_mm) VALUES ('PAD-L12',365,154),"
        "('PAD-BIG',428,154),('PAD-SECOND',371,156) ON CONFLICT DO NOTHING"
    )
    for state, i in ((state, i) for state in ("empty", "loaded") for i in range(24)):
        points = calibration_points(state, i)
        conn.execute(
            "INSERT INTO pressure_references(ref,profile,load_state,meter_points) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (f"PAD-{state.upper()}-{i + 1:02d}", HULL_PROFILE, state, points),
        )
