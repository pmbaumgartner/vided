from __future__ import annotations

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from vided.project import write_json


@pytest.mark.parametrize(
    "method,content_type,origin,host,status",
    [
        ("POST", "text/plain", None, None, 415),
        ("POST", "application/json", "http://127.0.0.1:1", None, 403),
        ("PUT", "application/json", "http://127.0.0.1:1", None, 403),
        ("POST", "application/json", "null", None, 403),
        ("POST", "application/json", "http://unrelated.invalid", "unrelated.invalid", 403),
    ],
)
def test_untrusted_mutation_preserves_saved_redactions(
    basic_project, served_ui, method, content_type, origin, host, status
):
    path = basic_project.paths.redactions_json
    write_json(
        path,
        {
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
        request = Request(f"{url}/api/redactions", body, headers, method=method)
        with pytest.raises(HTTPError) as error:
            urlopen(request)
        assert error.value.code == status
    assert path.read_bytes() == saved
