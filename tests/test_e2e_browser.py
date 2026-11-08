from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import (
    BrowserType,
    Page,
    expect,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)

from helpers import write_trim_timeline
from vided.config import FrameSettings
from vided.documents import read_document, write_json
from vided.ffmpeg import probe_media
from vided.frames import generate_frames
from vided.project import Project
from vided.render import render_project
from vided.trim_timeline import TrimSegment


def _use_patterned_trimmed(prepared) -> None:
    info = prepared.trimmed_info
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"nullsrc=s={info.width}x{info.height}:r=25:d={info.duration},"
            "geq=lum='40+180*mod(floor(X/4)+floor(Y/4),2)':cb=128:cr=128",
            "-c:v",
            "libx264",
            "-qp",
            "0",
            str(prepared.trimmed),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )


def _region_pixels(path: Path, seconds: float, rect: dict) -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            str(seconds),
            "-i",
            str(path),
            "-vf",
            f"crop={rect['w']}:{rect['h']}:{rect['x']}:{rect['y']}",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout


def _assert_protected(
    source: Path, output: Path, seconds: float, rect: dict, *, solid: bool = False
) -> None:
    before = _region_pixels(source, seconds, rect)
    after = _region_pixels(output, seconds, rect)
    assert before and len(after) == len(before)
    # Compare the selected video region, not thumbnails or filter serialization.
    assert sum(abs(a - b) for a, b in zip(before, after, strict=True)) / len(before) > 2
    if solid:
        assert sum(after) / len(after) < 10
    else:

        def edges(pixels):
            stride = rect["w"] * 3
            return sum(
                abs(pixels[i] - pixels[i - 3]) for i in range(3, len(pixels)) if i % stride >= 3
            ) / len(pixels)

        assert edges(after) < edges(before) * 0.5


def _assert_unprotected(source: Path, output: Path, seconds: float, rect: dict) -> None:
    before = _region_pixels(source, seconds, rect)
    after = _region_pixels(output, seconds, rect)
    assert before and len(before) == len(after)
    assert sum(abs(a - b) for a, b in zip(before, after, strict=True)) / len(before) < 3


@pytest.fixture
def browser_page(browser_type: BrowserType) -> Iterator[Page]:
    try:
        browser = browser_type.launch()
    except PlaywrightError as exc:
        message = str(exc)
        if "Executable doesn't exist" in message or "playwright install" in message:
            pytest.skip(
                "Playwright browser is not installed; run `uv run playwright install chromium`"
            )
        raise

    try:
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        try:
            yield context.new_page()
        finally:
            context.close()
    finally:
        browser.close()


@contextmanager
def expect_redactions_saved(page: Page) -> Iterator[None]:
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/redactions")
            and response.request.method == "PUT"
            and response.status == 200
        )
    ):
        yield
    expect(page.locator("#saveState")).to_have_text("Saved")


@pytest.mark.browser
def test_cross_origin_post_cannot_erase_redactions(browser_page, basic_project, served_ui):
    path = basic_project.paths.redactions_json
    write_json(
        path,
        {
            "schema_version": 1,
            "times": "source",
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
    page = browser_page
    with served_ui(basic_project.root) as target, served_ui(basic_project.root) as foreign:
        page.goto(foreign)
        with page.expect_response(
            lambda response: (
                response.url == f"{target}/api/redactions" and response.request.method == "POST"
            )
        ) as attack:
            page.evaluate(
                """target => fetch(target + '/api/redactions', {
                    method: 'POST', mode: 'no-cors',
                    headers: {'Content-Type': 'text/plain'},
                    body: JSON.stringify({times: 'output', redactions: []})
                }).then(response => response.type)""",
                target,
            )
        assert attack.value.status >= 400
        assert path.read_bytes() == saved

        page.goto(target)
        status = page.evaluate(
            """async () => {
                const {document} = await (await fetch('/api/project')).json();
                document.redactions[0].rect.x = 1;
                return (await fetch('/api/redactions', {
                    method: 'PUT', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(document)
                })).status;
            }"""
        )
        assert status == 200
        assert read_document(path)["redactions"][0]["rect"]["x"] == 1


@pytest.mark.e2e
@pytest.mark.browser
def test_short_fixture_browser_workflow_renders_final_output(
    browser_page: Page,
    prepared_e2e_project,
    served_ui,
) -> None:
    project = prepared_e2e_project.root
    _use_patterned_trimmed(prepared_e2e_project)
    # A known source offset makes expected saved times independent of the
    # same projection helper used by the API under test.
    write_trim_timeline(project, [TrimSegment(2, 2 + prepared_e2e_project.trimmed_info.duration)])
    generate_frames(Project.load(project), frames=FrameSettings(interval=5), overwrite=True)

    with served_ui(project) as base_url:
        page = browser_page

        page.goto(base_url)
        expect(page.locator("#projectMeta")).to_contain_text("thumbnails")
        page.wait_for_function(
            """
            () => {
              const canvas = document.querySelector("#frameCanvas");
              return canvas && canvas.width > 0 && canvas.height > 0;
            }
            """
        )

        page.locator("#setStartButton").click()
        canvas = page.locator("#frameCanvas")
        box = canvas.bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.25)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.65, box["y"] + box["height"] * 0.65)
        page.mouse.up()

        page.locator("#filmstrip .thumb").nth(1).click()
        expect(page.locator("#currentFrameLabel")).to_have_text("Frame 2")
        add_button = page.locator("#saveDraftButton")
        expect(add_button).to_be_enabled()
        with expect_redactions_saved(page):
            add_button.click()
        expect(page.locator(".redaction-row")).to_have_count(1)

    redactions = json.loads((project / "redactions.json").read_text(encoding="utf-8"))
    assert len(redactions["redactions"]) == 1
    rect = redactions["redactions"][0]["rect"]
    video = read_document(project / "project.json")["media_info"]
    for field, expected in {
        "x": video["width"] * 0.25,
        "y": video["height"] * 0.25,
        "w": video["width"] * 0.4,
        "h": video["height"] * 0.4,
    }.items():
        assert rect[field] == pytest.approx(expected, abs=2)
    saved = redactions["redactions"][0]
    assert saved["source_start"] == pytest.approx(2)
    assert saved["source_end"] == pytest.approx(7)

    final_output = render_project(Project.load(project), overwrite=True).path
    final_info = probe_media(final_output)

    assert final_output.exists()
    assert final_info.duration > 0
    assert abs(final_info.duration - prepared_e2e_project.trimmed_info.duration) < 0.75
    _assert_protected(prepared_e2e_project.trimmed, final_output, 2, rect)
    _assert_unprotected(prepared_e2e_project.trimmed, final_output, 7, rect)


@pytest.mark.e2e
@pytest.mark.browser
@pytest.mark.parametrize("explicit", [False, True])
def test_buffered_redactions_display_save_reload_and_render_consistently(
    browser_page: Page, prepared_e2e_project, served_ui, explicit: bool
) -> None:
    project = prepared_e2e_project.root
    _use_patterned_trimmed(prepared_e2e_project)
    path = project / "redactions.json"
    document = read_document(path)
    document["defaults"]["buffer_pre"] = 0.5
    document["defaults"]["buffer_post"] = 0.5
    item: dict[str, Any] = {
        "id": "face",
        "output_start": 2,
        "output_end": 3,
        "rect": {"x": 20, "y": 20, "w": 100, "h": 80},
        "style": {"type": "solid", "color": "black"} if explicit else {"type": "blur"},
    }
    timeline = Project.load(project).timeline
    item["source_start"] = timeline.to_source(2) if timeline is not None else 2
    item["source_end"] = timeline.to_source(3, boundary="end") if timeline is not None else 3
    del item["output_start"], item["output_end"]
    document["redactions"] = [item]
    write_json(path, document)
    generate_frames(Project.load(project), frames=FrameSettings(interval=0.5), overwrite=True)
    initial_output = render_project(Project.load(project), overwrite=True).path
    assert probe_media(initial_output).duration > 0
    _assert_protected(
        prepared_e2e_project.trimmed, initial_output, 1.75, item["rect"], solid=explicit
    )

    _assert_unprotected(prepared_e2e_project.trimmed, initial_output, 1.25, item["rect"])
    _assert_unprotected(prepared_e2e_project.trimmed, initial_output, 4, item["rect"])

    with served_ui(project) as base_url:
        page = browser_page
        page.goto(base_url)
        time = page.locator(".redaction-time")
        expect(time).to_have_text("0:01.50 → 0:03.50")
        thumbs = page.locator("#filmstrip .thumb")
        expect(thumbs.nth(3).locator(".thumb-rect-saved")).to_have_count(1)
        expect(thumbs.nth(0).locator(".thumb-rect-saved")).to_have_count(0)
        page.reload()
        expect(time).to_have_text("0:01.50 → 0:03.50")
        page.locator(".redaction-row").click()
        expect(page.locator("#bufferPreInput")).to_have_value("0.5")
        with expect_redactions_saved(page):
            page.locator("#bufferPreInput").fill("1")
            page.locator("#bufferPreInput").press("Tab")
        expect(time).to_have_text("0:01.00 → 0:03.50")
        page.reload()
        expect(time).to_have_text("0:01.00 → 0:03.50")
        saved = read_document(path)["redactions"][0]
        assert saved["source_start"] == item["source_start"]
        assert saved["source_end"] == item["source_end"]
        assert saved["buffer_pre"] == 1

    result = render_project(Project.load(project), overwrite=True)
    assert probe_media(result.path).duration > 0
    _assert_protected(prepared_e2e_project.trimmed, result.path, 1.25, item["rect"], solid=explicit)
    _assert_unprotected(prepared_e2e_project.trimmed, result.path, 0.5, item["rect"])
    _assert_unprotected(prepared_e2e_project.trimmed, result.path, 4, item["rect"])


@pytest.mark.e2e
@pytest.mark.browser
def test_selection_and_geometry_edits_refresh_without_spurious_autosaves(
    browser_page: Page,
    prepared_e2e_project,
    served_ui,
) -> None:
    project = prepared_e2e_project.root
    document_path = project / "redactions.json"

    def document():
        return json.loads(document_path.read_text(encoding="utf-8"))

    with served_ui(project) as base_url:
        page = browser_page
        puts = []
        page.on(
            "request",
            lambda request: (
                puts.append(request)
                if request.method == "PUT" and request.url.endswith("/api/redactions")
                else None
            ),
        )
        page.goto(base_url)
        canvas = page.locator("#frameCanvas")
        expect(page.locator("#projectMeta")).to_contain_text("thumbnails")
        page.wait_for_function("document.querySelector('#frameCanvas').width > 0")
        panel = page.locator("#selectionPanel")
        status = page.locator("#draftStatus")
        row = page.locator(".redaction-row")
        first_thumb = page.locator("#filmstrip .thumb").first

        def point(x, y):
            box = canvas.bounding_box()
            assert box is not None
            return box["x"] + box["width"] * x, box["y"] + box["height"] * y

        def drag(start, end):
            page.mouse.move(*point(*start))
            page.mouse.down()
            page.mouse.move(*point(*end), steps=5)
            page.mouse.up()

        def saved_action(action):
            with expect_redactions_saved(page):
                action()

        page.locator("#setStartButton").click()
        drag((0.25, 0.25), (0.55, 0.55))
        page.locator("#filmstrip .thumb").nth(1).click()
        saved_action(page.locator("#saveDraftButton").click)
        baseline = document()["redactions"][0]["rect"]
        expect(row).to_have_count(1)
        page.locator("#filmstrip .thumb").first.click()
        expect(first_thumb.locator(".thumb-rect-saved")).to_have_count(1)
        before_selection = document()

        row.click()
        expect(panel).to_contain_text("Selected redaction 1")
        expect(first_thumb.locator(".thumb-rect-selected")).to_have_count(1)
        assert document() == before_selection
        page.mouse.click(*point(0.85, 0.85))
        expect(panel).to_have_text("No active selection.")
        expect(status).to_have_text("Ready")
        expect(first_thumb.locator(".thumb-rect-selected")).to_have_count(0)
        expect(first_thumb.locator(".thumb-rect-saved")).to_have_count(1)
        page.keyboard.press("Escape")  # Clear the tiny, unsaved canvas draft.

        # A start-only draft survives selecting, editing, and finishing an edit.
        page.locator("#setStartButton").click()
        row.click()
        expect(panel).to_contain_text("Draft redaction")
        expect(first_thumb.locator(".thumb-rect-selected")).to_have_count(1)
        row.get_by_role("button", name="Edit redaction", exact=True).click()
        expect(panel).to_contain_text("Editing redaction 1")
        expect(status).to_contain_text("Editing 1")
        expect(first_thumb.locator(".thumb-rect-editing")).to_have_count(1)
        expect(page.locator("#setStartButton")).to_have_attribute("hidden", "")
        canvas.scroll_into_view_if_needed()
        page.mouse.move(*point(0.39, 0.39))
        page.mouse.move(*point(0.4, 0.4))
        page.get_by_role("button", name="Done editing redaction").click()
        expect(panel).to_contain_text("Draft redaction")
        expect(status).to_contain_text("Draw rectangle")
        expect(first_thumb.locator(".thumb-rect-selected")).to_have_count(1)
        page.keyboard.press("Escape")
        expect(panel).to_contain_text("Selected redaction 1")
        expect(status).to_have_text("Ready")
        assert len(puts) == 1

        row.get_by_role("button", name="Edit redaction", exact=True).click()
        saved_action(lambda: drag((0.4, 0.4), (0.5, 0.5)))
        moved = document()["redactions"][0]["rect"]
        video = read_document(project / "project.json")["media_info"]
        assert moved["x"] - baseline["x"] == pytest.approx(video["width"] * 0.1, abs=2)
        assert moved["y"] - baseline["y"] == pytest.approx(video["height"] * 0.1, abs=2)
        assert moved["w"] == baseline["w"] and moved["h"] == baseline["h"]
        corner = (
            (moved["x"] + moved["w"]) / video["width"],
            (moved["y"] + moved["h"]) / video["height"],
        )
        page.mouse.move(*point(*corner))
        saved_action(lambda: drag(corner, (corner[0] + 0.1, corner[1] + 0.1)))
        resized = document()["redactions"][0]["rect"]
        assert resized["x"] == moved["x"] and resized["y"] == moved["y"]
        assert resized["w"] - moved["w"] == pytest.approx(video["width"] * 0.1, abs=2)
        assert resized["h"] - moved["h"] == pytest.approx(video["height"] * 0.1, abs=2)
        for key in ("source_start", "source_end"):
            assert document()["redactions"][0][key] == before_selection["redactions"][0][key]
        expect(panel).to_contain_text(f"{resized['w']}x{resized['h']}")
        page.keyboard.press("Escape")
        expect(panel).to_contain_text("Selected redaction 1")
        expect(status).to_have_text("Ready")
        expect(first_thumb.locator(".thumb-rect-selected")).to_have_count(1)
        assert len(puts) == 3

        page.reload()
        expect(row).to_have_count(1)
        expect(panel).to_have_text("No active selection.")
        assert document()["redactions"][0]["rect"] == resized
        expect(row).to_contain_text("1")
        label = row.get_attribute("aria-label")
        assert label is not None
        assert f"{resized['w']}×{resized['h']}" in label
        row.get_by_role("button", name="Edit redaction", exact=True).click()
        expect(panel).to_contain_text(f"{resized['w']}x{resized['h']}")
        saved_action(row.get_by_role("button", name="Delete redaction", exact=True).click)
        expect(row).to_have_count(0)
        expect(panel).to_have_text("No active selection.")
        expect(status).to_have_text("Ready")
        expect(page.locator(".thumb-rect")).to_have_count(0)
        expect(page.locator("#setStartButton")).to_be_visible()
        page.mouse.move(*point(0.5, 0.5))
        page.reload()
        expect(page.locator("#redactionList")).to_have_text("No redactions yet.")
        assert document()["redactions"] == []
        assert len(puts) == 4


@pytest.mark.e2e
@pytest.mark.browser
@pytest.mark.parametrize(
    "completion", ["mouseup", "Escape", "Enter", "stop-edit", "done", "select-other"]
)
def test_drag_preview_is_only_persisted_on_completion(
    browser_page: Page, prepared_e2e_project, served_ui, completion: str
) -> None:
    project = prepared_e2e_project.root
    path = project / "redactions.json"

    def saved_rect():
        return read_document(path)["redactions"][0]["rect"]

    with served_ui(project) as base_url:
        page = browser_page
        page.goto(base_url)
        expect(page.locator("#projectMeta")).to_contain_text("thumbnails")
        page.wait_for_function("document.querySelector('#frameCanvas').width > 0")
        canvas = page.locator("#frameCanvas")

        def move(x, y):
            box = canvas.bounding_box()
            assert box is not None
            page.mouse.move(box["x"] + box["width"] * x, box["y"] + box["height"] * y)

        page.locator("#setStartButton").click()
        move(0.25, 0.25)
        page.mouse.down()
        move(0.55, 0.55)
        page.mouse.up()
        page.locator("#filmstrip .thumb").nth(1).click()
        with expect_redactions_saved(page):
            page.locator("#saveDraftButton").click()
        baseline = saved_rect()
        if completion == "select-other":
            document = read_document(path)
            document["redactions"].append({**document["redactions"][0], "id": "other"})
            write_json(path, document)
            page.reload()
            expect(page.locator(".redaction-row")).to_have_count(2)
        puts = []
        page.on(
            "request",
            lambda request: (
                puts.append(request)
                if request.method == "PUT" and request.url.endswith("/api/redactions")
                else None
            ),
        )
        page.get_by_role("button", name="Edit redaction", exact=True).first.click()
        canvas.scroll_into_view_if_needed()
        before = canvas.screenshot()
        move(0.4, 0.4)
        page.mouse.down()
        move(0.5, 0.5)
        assert canvas.screenshot() != before
        expect(page.locator("#saveState")).to_have_text("Saved")
        assert saved_rect() == baseline
        assert len(puts) == 0

        def save_buffer_change():
            with expect_redactions_saved(page):
                page.evaluate(
                    """() => {
                      const input = document.querySelector('#bufferPostInput');
                      input.value = Number(input.value) + 0.1;
                      input.dispatchEvent(new Event('change'));
                    }"""
                )

        # Even an explicit unrelated save during the gesture must not serialize preview geometry.
        save_buffer_change()
        assert saved_rect() == baseline
        assert len(puts) == 1

        if completion == "mouseup":
            with expect_redactions_saved(page):
                page.mouse.up()
        elif completion == "Enter":
            with expect_redactions_saved(page):
                page.keyboard.press("Enter")
            expect(page.locator("#draftStatus")).to_have_text("Ready")
            page.mouse.up()
        else:
            if completion == "Escape":
                page.keyboard.press("Escape")
            elif completion == "stop-edit":
                page.evaluate("document.querySelector('.redaction-edit-button').click()")
            elif completion == "done":
                page.evaluate("document.querySelector('#clearDraftButton').click()")
            else:
                page.locator(".redaction-row").nth(1).evaluate("row => row.click()")
                expect(page.locator("#selectionPanel")).to_contain_text("Selected redaction 2")
            page.mouse.up()
            expect(page.locator("#draftStatus")).to_have_text("Ready")

        expect(page.locator("#saveState")).to_have_text("Saved")
        commits_geometry = completion in {"mouseup", "Enter"}
        expected_saves = 2 if commits_geometry else 1
        assert len(puts) == expected_saves
        expected = saved_rect()
        if commits_geometry:
            assert expected["x"] > baseline["x"]
            assert expected["y"] > baseline["y"]
            assert expected["w"] == baseline["w"]
        else:
            assert expected == baseline
        save_buffer_change()
        assert len(puts) == expected_saves + 1
        assert saved_rect() == expected
        page.reload()
        expect(page.locator(".redaction-row")).to_have_count(
            2 if completion == "select-other" else 1
        )
        expect(page.locator("#saveState")).to_have_text("Saved")
        assert saved_rect() == expected
        page.get_by_role("button", name="Edit redaction", exact=True).first.click()
        expect(page.locator("#selectionPanel")).to_contain_text(
            f"x {expected['x']}, y {expected['y']}"
        )
