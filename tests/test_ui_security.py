from __future__ import annotations

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from vided.documents import write_json


@pytest.mark.parametrize(
    "content_type,origin,host,status",
    [
        ("text/plain", None, None, 415),
        ("application/json", "http://127.0.0.1:1", None, 403),
        ("application/json", "null", None, 403),
        ("application/json", "http://unrelated.invalid", "unrelated.invalid", 403),
    ],
)
def test_untrusted_mutation_preserves_saved_redactions(
    basic_project, served_ui, content_type, origin, host, status
):
    path = basic_project.paths.redactions_json
    write_json(
        path,
        {
            "schema_version": 1,
            "timeline": "source",
            "redactions": [
                {
                    "id": "private",
                    "source_start": 0,
                    "source_end": 1,
                    "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
                }
            ],
        },
    )
    saved = path.read_bytes()
    body = json.dumps({"timeline": "output", "redactions": []}).encode()
    headers = {"Content-Type": content_type}
    if origin is not None:
        headers["Origin"] = origin
    if host is not None:
        headers["Host"] = host
    with served_ui(basic_project.root) as url:
        request = Request(f"{url}/api/redactions", body, headers, method="PUT")
        with pytest.raises(HTTPError) as error:
            urlopen(request)
        assert error.value.code == status
    assert path.read_bytes() == saved
