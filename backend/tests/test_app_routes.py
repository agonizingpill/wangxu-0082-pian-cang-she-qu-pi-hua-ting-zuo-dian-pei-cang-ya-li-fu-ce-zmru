"""The new line-switch interface must be wired into the FastAPI app."""


def test_line_switch_routes_registered():
    from main import app

    paths = {(route.path, tuple(sorted(getattr(route, "methods", []) or [])))
              for route in app.routes}
    expected = {
        "/line-versions": ("GET",),
        "/blind-batch": ("GET",),
        "/line-switch/blind-validate": ("POST",),
        "/line-switch": ("POST",),
        "/line-switch/orders/{order_id}": ("GET",),
        "/line-switch/orders/{order_id}/retry": ("POST",),
    }
    route_index = {path: methods for path, methods in paths}
    for path, methods in expected.items():
        assert path in route_index, f"missing route {path}"
        for method in methods:
            assert method in route_index[path], f"{method} {path} not registered"


def test_worker_dispatches_line_scoring_kind():
    from domain import tasks, line_switch

    assert line_switch.JOB_KIND == "score_line_switch"
    assert callable(tasks.run)
