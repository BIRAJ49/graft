from services.api.app import create_app
from services.api.contracts import contract


def test_every_public_operation_is_routed():
    verbs = {"get", "put", "post", "delete", "patch"}
    declared = {(path, verb) for path, item in contract()["paths"].items() for verb in verbs & item.keys()}
    live = {(path, verb) for path, item in create_app().openapi()["paths"].items() for verb in verbs & item.keys()}
    assert declared <= live, sorted(declared - live)
